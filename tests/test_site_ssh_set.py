"""An ssh root in the mirror set, end to end through the fake ssh (the
"remote" runs here, so its folder can be checked directly)."""
import os
from pathlib import Path

import pytest

from site_points import nth, pinned
from mmw.site import ops, recents
from mmw.site.apply import apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import read_root
from mmw.site.mset import open_set

from test_dry_run_totals import two_mirrors  # noqa: F401 — the shared pool fixture
from test_site_apply import _bundle
from test_site_set_apply import HOST_A, HOST_B, hosts  # noqa: F401

FAKE = Path(__file__).parent / "fake_ssh"
quiet = lambda *a: None  # noqa: E731


@pytest.fixture(autouse=True)
def fake_ssh(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", f"{FAKE}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)


def _split(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)),
                 place={HOST_A: str(r1), HOST_B: f"farhost:{r2}"}, say=quiet)
    return cfg, net, md, r1, r2


def _labels(root):
    with SiteDB(read_root(str(root)).home) as db:
        return sorted(s.label for s in db.repo_states() if s.serving)


def test_split_across_local_and_ssh_root(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    assert (_labels(r1), _labels(r2)) == (["a"], ["b"])
    assert f"farhost:{r2}" in recents.known()
    m = open_set()
    assert sorted(r.info.name for r in m.roots) == ["r1", "r2"]
    assert sorted((root, st.label) for root, st in ops.set_status(m)) == [("r1", "a"), ("r2", "b")]
    assert "farhost" in (tmp_path / "ssh.log").read_text()          # it really went over ssh


def test_status_and_serve_through_ssh(hosts, tmp_path):  # noqa: F811
    from test_bundle_mmw import _change_b
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    _change_b(md)
    apply_to_set(open_set(), str(_bundle(cfg, net, md, tmp_path / "2")), say=quiet)
    root, key = ops.on_repo(open_set(), "b")
    assert root.info.location == f"farhost:{r2}"
    home = read_root(str(r2)).home
    root.serve(key, nth(home, key, 1))
    assert pinned(home, key)
    ((_t, rows),) = root.history(key)                           # history over ssh, by suite
    assert [mark for *_x, mark in rows] == ["previous", "serving"]


def test_unreachable_ssh_root_is_missing(hosts, tmp_path, monkeypatch):  # noqa: F811
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    m = open_set()
    assert m.missing == ["r2"] and "can't reach farhost" in m.missing_reason["r2"]
    recents.forget(str(r1))
    with pytest.raises(LookupError) as error:
        open_set()
    assert f"mmw site open farhost:{r2}" in str(error.value) and "can't reach farhost" in str(error.value)


def test_move_between_local_and_ssh_root(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    ops.move_repo(open_set(), "b", "r1")
    assert _labels(r1) == ["a", "b"]
    assert sorted((root, st.label) for root, st in ops.set_status(open_set())) == [("r1", "a"), ("r1", "b")]
    assert ops.tidy_set(open_set()) == ["b"]


def test_certs_over_ssh_never_move_a_key(hosts, tmp_path):  # noqa: F811
    from mmw.site import certs as C
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    crt, key = C.make_ca(tmp_path / "ca", "Lab CA", None)
    C.load_ca(crt, key, None)
    log = tmp_path / "ssh.log"
    log.write_bytes(b"")
    signed = C.sign_set(open_set(), password=None)
    assert sorted((x.root, x.action) for x in signed) == [("r1", "signed"), ("r2", "signed")]
    assert (r2 / ".mmw" / "tls" / "mirror.crt").exists() and (r2 / ".mmw" / "tls" / "mirror.key").exists()
    crossed = log.read_bytes()
    assert b"CERTIFICATE REQUEST" in crossed and b"BEGIN CERTIFICATE" in crossed
    assert b"PRIVATE KEY" not in crossed                       # neither the CA's nor the root's


# ── review findings ──────────────────────────────────────────────────────────

def test_an_ssh_first_root_applies(hosts, tmp_path):  # noqa: F811
    """The set's first root over ssh: network files reach every root."""
    cfg, net, md = hosts
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)),
                 place={HOST_A: f"farhost:{r1}", HOST_B: str(r2)}, say=quiet)
    assert (_labels(r1), _labels(r2)) == (["a"], ["b"])
    for r in (r1, r2):
        assert (r / "nginx").is_dir()


def test_a_remote_asking_for_more_hostnames_is_refused(hosts, tmp_path):  # noqa: F811
    """A compromised remote's request names a hostname it doesn't serve: refused, unsigned."""
    from types import SimpleNamespace

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from mmw.site import certs as C
    crt, key = C.make_ca(tmp_path / "ca", "Lab CA", None)
    C.load_ca(crt, key, None)
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    req = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST_B)]))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST_B), x509.DNSName("bank.example")]),
                          critical=False).sign(k, hashes.SHA256()))
    pem = req.public_bytes(serialization.Encoding.PEM).decode()
    sent = []
    fake = SimpleNamespace(info=SimpleNamespace(name="r2"), hostnames=lambda: {HOST_B},
                           _call=lambda verb, *a, input=None: sent.append(verb) or (
                               {"hosts": [HOST_B], "notes": [], "csr": pem, "action": "needs"}))
    with pytest.raises(ValueError, match="bank.example"):
        C.sign_remote(fake, password=None, days=30, force=False, allowed={HOST_B})
    assert sent == ["csr"]                                            # no certificate ever went back


def test_roots_says_why_an_ssh_root_is_missing(hosts, tmp_path, monkeypatch):  # noqa: F811
    from typer.testing import CliRunner

    from mmw import cli
    _split(hosts, tmp_path)
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    out = CliRunner().invoke(cli.app, ["site", "roots"]).output
    assert "MISSING" in out and "can't reach farhost" in out


@pytest.mark.skipif(__import__("shutil").which("gpg") is None, reason="needs gpg")
def test_a_bundle_carrying_keys_applies_to_a_set_with_an_ssh_root(hosts, tmp_path):  # noqa: F811
    from mmw.core.signing import Keyring
    cfg, net, md = hosts
    Keyring(md).generate("tools")
    net = net.model_copy(update={"carry_keys": ["tools"]})
    cfg = cfg.model_copy(update={"networks": [net]})
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)),
                 place={HOST_A: str(r1), HOST_B: f"farhost:{r2}"}, say=quiet)
    assert "tools" in {k.name for k in Keyring(read_root(str(r1)).home).list()}
    Keyring(md).stop_agent()
    Keyring(read_root(str(r1)).home).stop_agent()


def test_retention_keep_and_notes_work_over_ssh(hosts, tmp_path):  # noqa: F811
    """An ssh root plans and runs Clean up, takes a suite's own keep, prices
    the settings and says its points' slices — as a local root does."""
    from mmw.site.sshroot import SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    far = next(r for r in open_set().roots if isinstance(r, SshRoot))
    (st,) = far.status()
    assert far.clean_plan() == [] and far.clean(set()) >= 0
    assert set(far.keep_costs()) >= {1, 3, 10, "all"}
    with pytest.raises(ValueError, match="has no suite"):          # the far side's own answer, relayed
        far.set_track_keep(st.repo, "bookworm", "all")
    far.set_options(auto_clean=True)
    from mmw.site.home import load_site
    assert load_site(read_root(str(r2)).home).auto_clean
    assert isinstance(far.point_notes(st.repo), dict)
    assert "farhost" in (tmp_path / "ssh.log").read_text()


def test_lag_over_ssh(hosts, tmp_path):  # noqa: F811
    """An ssh root takes the site's lag and a suite's own, and says its lag."""
    from mmw.site.home import load_site
    from mmw.site.sshroot import SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    far = next(r for r in open_set().roots if isinstance(r, SshRoot))
    (st,) = far.status()
    assert far.lag_setting() is None
    far.set_options(lag="7d")
    assert far.lag_setting() == "7d" and load_site(read_root(str(r2)).home).lag == "7d"
    with pytest.raises(ValueError, match="has no suite"):          # the far side's own answer, relayed
        far.set_track_lag(st.repo, "bookworm", "none")


# ── a move's follow-up lines and incomplete points, over ssh ─────────────────

def _held_point(root, key, *, wrong_release=False):
    """A held point in `key`'s new `sid` track at `root`: its InRelease blob is
    not in the store (a pending Release), or — `wrong_release` — its Release
    is a blob that isn't the one its ident names."""
    from mmw.site.tracks import PointDraft
    with SiteDB(read_root(str(root)).home) as db:
        base = db.repo_state(key).bases[0]
        track = f"{base}/dists/sid"
        tid = db.ensure_track(key, track, {"Suite": "sid"})
        if wrong_release:
            release = next(iter(db.network_files().values()))      # any blob already stored
            files, ident = {f"{track}/Release": release}, "release:" + "ab" * 32
        else:
            files, ident = {f"{track}/InRelease": "e" * 64}, "release:" + "cd" * 32
        pid, _ = db.import_point(tid, PointDraft(track, ident, "20261101T000000Z", {"Suite": "sid"}, files),
                                 db.blob_sizes(files.values()) or {c: 1 for c in files.values()},
                                 "20261101T000000Z", None)
        db.set_meta(f"release-unchecked:{tid}:{ident}", "1")
        return ident


def test_an_incomplete_point_moves_off_an_ssh_root(hosts, tmp_path):  # noqa: F811
    from mmw.site.timeline import UNCHECKED
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    _root, key = ops.on_repo(open_set(), "b")
    ident = _held_point(r2, key)
    result = ops.move_repo(open_set(), "b", "r1")
    (note,) = [n for n in result.notes if "moved incomplete" in n]
    assert note.endswith("2026-11-01: moved incomplete — 1 file(s) not in r2's store") and "sid" in note
    with SiteDB(read_root(str(r1)).home) as db:
        (p,) = [p for t in db.tracks(key) for p in db.points(t.id, stubs=True) if p.ident == ident]
        assert p.held and list(db.metas(UNCHECKED)) == [f"{UNCHECKED}{p.track}:{p.ident}"]


def test_a_move_into_an_ssh_root_brings_back_the_follow_ups_lines(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    _root, key = ops.on_repo(open_set(), "a")
    _held_point(r1, key, wrong_release=True)
    result = ops.move_repo(open_set(), "a", "r2")
    assert any("its Release isn't the one it was recorded with" in n for n in result.notes), result.notes
    assert "farhost" in (tmp_path / "ssh.log").read_text()


def test_an_older_far_side_move_in_reply_has_no_lines(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import sshroot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    root = next(r for r in open_set().roots if r.info.name == "r2")
    monkeypatch.setattr(sshroot.SshRoot, "_call", lambda self, *a, **k: {"changed": True})
    assert root.move_in("k", {}) == (True, [], False)


def test_an_ssh_root_knows_straight_away_which_repositories_it_deployed(hosts, tmp_path, monkeypatch):  # noqa: F811
    """A foreign bundle deploys a repository, every root recording it. The ssh root's own cached
    `info` is refreshed by the apply, so the same open set (and a fresh one) reads it back from
    `foreign_repos()` itself — not only from a local root that happened to record it too — and a
    second bundle keeps updating its keys/. Its keys can't be checked here, and the line says so."""
    from mmw.site.apply import _deployed_before
    from test_site_apply_timeline import _add_c
    from test_site_foreign_keys import _key_bytes
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    elm = net.model_copy(update={"name": "elm", "root": tmp_path / "pub-elm"})
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [net, elm]})
    mset = open_set()
    ssh_root = next(r for r in mset.roots if not r.is_local)
    assert ssh_root.foreign_repos() == set()
    _key_bytes(md, b"old key")
    first = apply_to_set(mset, str(_bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None)),
                         place={"*": f"farhost:{r2}"}, deploy={"c"}, say=quiet)
    assert first.foreign and (r2 / "example.net/c/c.deb").read_bytes() == b"c" * 120
    assert (r2 / "keys/c/key.gpg").read_bytes() == b"old key"
    c = "https://example.net/c"
    assert ssh_root.foreign_repos() == {c}                           # the same object, no new probe
    assert _deployed_before(roots=[ssh_root]) == {c}
    fresh = next(r for r in open_set().roots if not r.is_local)
    assert fresh.foreign_repos() == {c}                              # and a freshly opened set
    _key_bytes(md, b"rotated key")
    second = apply_to_set(mset, str(_bundle(cfg2, elm, md, tmp_path / "y2", from_ref=None)), say=quiet)
    assert (r2 / "keys/c/key.gpg").read_bytes() == b"rotated key"
    assert any("over ssh) can't be checked" in line and "keys/c/" in line for line in second.lines)


@pytest.mark.parametrize("failure", [ValueError("boom"), None, {"foreign": "oops", "hostnames": []},
                                     {"foreign": [], "hostnames": [1]}])
def test_a_failed_info_refresh_never_fails_a_finished_apply(hosts, tmp_path, monkeypatch, failure):  # noqa: F811
    from mmw.site.sshroot import RemoteApply, SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    from test_bundle_mmw import _change_b
    _change_b(md)
    mset = open_set()
    ssh_root = next(r for r in mset.roots if not r.is_local)
    before = dict(ssh_root._info)
    real, real_commit, committed = SshRoot._call, RemoteApply.commit, []

    def commit(self, **kw):
        committed.append(True)                            # from here the remote has applied
        return real_commit(self, **kw)

    def call(self, verb, *args, **kw):
        if verb == "info" and committed:
            if isinstance(failure, Exception):
                raise failure
            return failure                                 # an odd (None) or malformed reply
        return real(self, verb, *args, **kw)
    monkeypatch.setattr(SshRoot, "_call", call)
    monkeypatch.setattr(RemoteApply, "commit", commit)
    result = apply_to_set(mset, str(_bundle(cfg, net, md, tmp_path / "2")), say=quiet)
    assert committed and result.created and ssh_root._info == before
    assert any(line == "  r2: couldn't re-read what it serves after this apply — it is re-read next time "
               "mmw opens it" for line in result.lines)           # applied, said so, cache as it was


def test_an_older_far_sides_reply_without_foreign_refreshes_cleanly(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.sshroot import RemoteApply, SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    from test_bundle_mmw import _change_b
    _change_b(md)
    mset = open_set()
    ssh_root = next(r for r in mset.roots if not r.is_local)
    ssh_root._info["foreign"] = ["stale"]
    real, real_commit, committed = SshRoot._call, RemoteApply.commit, []

    def commit(self, **kw):
        committed.append(True)
        return real_commit(self, **kw)

    def call(self, verb, *args, **kw):
        out = real(self, verb, *args, **kw)
        if verb == "info" and committed:                  # an older mmw: no "foreign", hostnames as they are
            out = {k: v for k, v in out.items() if k != "foreign"}
            out["hostnames"] = [*out["hostnames"], "new.example"]
        return out
    monkeypatch.setattr(SshRoot, "_call", call)
    monkeypatch.setattr(RemoteApply, "commit", commit)
    result = apply_to_set(mset, str(_bundle(cfg, net, md, tmp_path / "2")), say=quiet)
    assert committed and ssh_root.foreign_repos() == set()
    assert "new.example" in ssh_root.hostnames()
    assert not any("couldn't re-read" in line for line in result.lines)


def _deployed_on_ssh_root(hosts, tmp_path, monkeypatch):  # noqa: F811
    from test_site_apply_timeline import _add_c
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    elm = net.model_copy(update={"name": "elm", "root": tmp_path / "pub-elm"})
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [net, elm]})
    apply_to_set(open_set(), str(_bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None)),
                 place={"*": f"farhost:{r2}"}, deploy={"c"}, say=quiet)
    return r1, r2, "https://example.net/c"


def test_a_deployed_repository_moves_off_an_ssh_root_with_its_mirror_entry(hosts, tmp_path, monkeypatch):  # noqa: F811
    r1, r2, c = _deployed_on_ssh_root(hosts, tmp_path, monkeypatch)
    ops.move_repo(open_set(), "c", "r1")
    m = open_set()
    local, far = (next(r for r in m.roots if r.is_local), next(r for r in m.roots if not r.is_local))
    assert local.foreign_repos() == {c} and far.foreign_repos() == set()
    assert "example.net" in "".join(p.read_text() for p in sorted((r1 / "nginx").rglob("*.conf")))


def test_an_older_far_sides_move_info_without_mirror_entries_still_moves(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.sshroot import SshRoot
    r1, r2, c = _deployed_on_ssh_root(hosts, tmp_path, monkeypatch)
    real = SshRoot._call

    def call(self, verb, *args, **kw):
        out = real(self, verb, *args, **kw)
        if verb == "move-out-info":
            out.pop("foreign_mirrors", None)                    # an older mmw doesn't say
        return out
    monkeypatch.setattr(SshRoot, "_call", call)
    result = ops.move_repo(open_set(), "c", "r1")
    assert any("r2's mmw cannot report mirror entries" in n and "--deploy 'c'" in n for n in result.notes)
    assert _labels(r1) == ["a", "c"]


def test_an_ssh_root_knows_what_it_serves_after_a_move_in_the_same_set(hosts, tmp_path):  # noqa: F811
    """Both ways: the open set's ssh root re-reads its hostnames once a
    move ends, so the set routes each hostname to its new root at once."""
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    mset = open_set()
    ssh_root = next(r for r in mset.roots if not r.is_local)
    assert ssh_root.hostnames() == {HOST_B}
    ops.move_repo(mset, "b", "r1")
    assert ssh_root.hostnames() == set() and mset.owner(HOST_B).info.name == "r1"
    ops.move_repo(mset, "a", "r2")
    assert ssh_root.hostnames() == {HOST_A} and mset.owner(HOST_A) is ssh_root


def test_an_ssh_roots_identity_change_re_reads_what_it_serves(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    mset = open_set()
    ssh_root = next(r for r in mset.roots if not r.is_local)
    ops.move_repo(open_set(), "b", "r1")                     # another set did it: this one's cache is old
    assert ssh_root.hostnames() == {HOST_B}
    assert ssh_root.set_identity(members=list(ssh_root.info.members)) is True
    assert ssh_root.hostnames() == set()


def test_a_move_says_when_an_ssh_root_cant_re_read_what_it_serves(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.sshroot import SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    real, switched = SshRoot._call, []

    def call(self, verb, *args, **kw):
        if verb == "set-identity":
            switched.append(True)
        if verb == "info" and switched:
            raise ValueError("connection reset")
        return real(self, verb, *args, **kw)
    monkeypatch.setattr(SshRoot, "_call", call)
    result = ops.move_repo(open_set(), "b", "r1")
    assert "r2: couldn't re-read what it serves after this move — it is re-read next time mmw opens it" \
        in result.notes
    assert _labels(r1) == ["a", "b"]


def test_an_older_destination_that_does_not_take_the_mirror_entry_leaves_it_with_the_old_root(hosts, tmp_path, monkeypatch):  # noqa: F811
    """A newer mmw moving a deployed repository into a root whose mmw is
    older (its move-in reply never says it took the entry): the old root
    keeps the entry, and the move says so and what to do."""
    from mmw.site.sshroot import SshRoot
    from test_site_apply_timeline import _add_c
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    elm = net.model_copy(update={"name": "elm", "root": tmp_path / "pub-elm"})
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [net, elm]})
    apply_to_set(open_set(), str(_bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None)),
                 place={"*": str(r1)}, deploy={"c"}, say=quiet)
    c = "https://example.net/c"
    real = SshRoot._call

    def call(self, verb, *args, **kw):
        out = real(self, verb, *args, **kw)
        if verb == "move-in":
            out.pop("foreign", None)                           # an older mmw's reply
        return out
    monkeypatch.setattr(SshRoot, "_call", call)
    result = ops.move_repo(open_set(), "c", "r2")
    assert any(n.startswith("c: r2's mmw is older and didn't take its mirror entry") and
               "r1 keeps it" in n for n in result.notes), result.notes
    local = next(r for r in open_set().roots if r.is_local)
    assert c in local.foreign_repos()


def test_old_driver_gets_upgrade_advice_before_moving_a_deployed_repository(hosts, tmp_path, monkeypatch):  # noqa: F811
    r1, r2, c = _deployed_on_ssh_root(hosts, tmp_path, monkeypatch)
    far = next(r for r in open_set().roots if not r.is_local)
    with pytest.raises(ValueError, match="Update mmw on the machine starting the move"):
        far._call("move-out-info", c)                      # the request made by v1.5.11
    assert c in far.foreign_repos() and _labels(r1) == ["a"]
    info = far.move_out_info(c)
    far.move_out_finish(c, "r1", info)                     # an unacknowledged finish still preserves the entry
    assert c in far.foreign_repos()


def test_every_open_root_knows_a_root_added_to_the_mirror(hosts, tmp_path):  # noqa: F811
    """Adding a root rewrites each root's members: the open set's roots —
    ssh and local — say so at once, not only once reopened."""
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    mset = open_set()
    ops.add_root(mset, str(tmp_path / "r3"))
    for root in mset.roots:
        assert set(root.info.members) == {"r1", "r2", "r3"}, root
    ssh_root = next(r for r in mset.roots if not r.is_local)
    assert ssh_root.info.name == "r2" and ssh_root.info.location == f"farhost:{r2}"


def _merge_record(home, older, newer, **extra):
    import json
    with SiteDB(home) as db:
        db.set_meta("merge-in-progress", json.dumps({
            "plan": {"older": older, "newer": newer, "points": 0, "tracks": {}, "proof": "identity"},
            "old_label": "gone-old", "moved": 0, "same": 1, **extra}))


def test_an_unfinished_merge_is_abandoned_and_its_notes_said_over_ssh(hosts, tmp_path):  # noqa: F811
    from typer.testing import CliRunner

    from mmw import cli
    from mmw.site.lock import MergePending, SiteLock
    from mmw.site.sshroot import SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    home = read_root(str(r2)).home
    far = next(r for r in open_set().roots if isinstance(r, SshRoot))
    (st,) = far.status()
    _merge_record(home, "http://gone.example/debian", st.repo)
    with pytest.raises(MergePending):
        with SiteLock(home):
            pass
    (st,) = far.status()
    assert (st.merge_from, st.merge_label) == ("http://gone.example/debian", "gone-old")
    r = CliRunner().invoke(cli.app, ["site", "status"])               # an ssh root's, as a local one's
    assert "unfinished merge of gone-old — mmw site merge gone-old b (or --abandon)" in r.output, r.output
    lines = far.abandon_merge("gone-old", st.repo)
    assert lines and lines[0].startswith("abandoned the merge of gone-old into b")
    with SiteLock(home):
        pass
    with SiteDB(home) as db:                                      # what an unfinishable record leaves
        db.set_meta("merge-in-progress", "not json")
    r = CliRunner().invoke(cli.app, ["site", "status"])
    assert r.exit_code == 0, r.output
    assert r.output.count("an unfinished merge's record could not be read") == 1, r.output
    assert far.merge_notes() == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_database_failure_on_an_ssh_root_is_relayed_in_words(hosts, tmp_path):  # noqa: F811
    """The far side's SQLite error crosses ssh in the same words a local
    root's gets — never "the remote mmw failed"."""
    from mmw.site.sshroot import SshRoot
    cfg, net, md, r1, r2 = _split(hosts, tmp_path)
    far = next(r for r in open_set().roots if isinstance(r, SshRoot))
    (st,) = far.status()
    db = read_root(str(r2)).home / "site.db"
    db.chmod(0o444)
    try:
        with pytest.raises(Exception) as e:
            far.hold(st.repo)
    finally:
        db.chmod(0o644)
    assert "remote mmw failed" not in str(e.value)
    assert str(e.value).startswith("the site database failed (attempt to write a readonly database) — check its "
                                   "disk and permissions"), str(e.value)


def test_a_first_bundle_over_ssh_never_replaces_an_unadopted_mirror(hosts, tmp_path):  # noqa: F811
    from mmw.site.apply import UnadoptedMirror
    cfg, net, md = hosts
    b, r1, r2 = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), tmp_path / "r1", tmp_path / "r2"
    at = r2 / HOST_B / "b/Release"                       # `b` is a flat repository
    at.parent.mkdir(parents=True)
    at.write_text("someone else's")
    place = {HOST_A: str(r1), HOST_B: f"farhost:{r2}"}
    with pytest.raises(UnadoptedMirror) as e:
        apply_to_set(None, b, place=place, say=quiet)
    assert f"mmw site adopt farhost:{r2}" in str(e.value)
    assert at.read_text() == "someone else's" and not (r2 / ".mmw").exists() and not (r1 / ".mmw").exists()
    apply_to_set(None, b, place=place, say=quiet, apply_anyway=set(e.value.locations))      # asked, and told to
    assert _labels(r2) == ["b"]


@pytest.mark.parametrize("far", ["", "farhost:"])
def test_a_move_killed_at_its_last_step_is_finished_by_the_next_command(hosts, tmp_path, monkeypatch, far):  # noqa: F811
    cfg, net, md = hosts
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)),
                 place={HOST_A: str(r1), HOST_B: f"{far}{r2}"}, say=quiet)
    m = open_set()
    dst = type(m.root_named("r2"))
    real = dst.set_moving_in

    def killed(self, key, src):
        if not src:
            raise KeyboardInterrupt
        return real(self, key, src)
    monkeypatch.setattr(dst, "set_moving_in", killed)
    with pytest.raises(KeyboardInterrupt):
        ops.move_repo(m, "a", "r2")
    monkeypatch.setattr(dst, "set_moving_in", real)
    m = open_set()
    with pytest.raises(KeyError, match="part-way through a move"):
        ops.on_repo(m, "a")
    assert ("r2", "a") in [(n, st.label) for n, st in ops.set_status(m)]        # any command looks first
    root, _key = ops.on_repo(open_set(), "a")
    assert root.info.name == "r2" and all(r.hosts_map()[HOST_A] == "r2" for r in open_set().roots)
    with pytest.raises(ValueError, match="already in r2"):
        ops.move_repo(open_set(), "a", "r2")


def test_far_space_matches_local_shape(hosts, tmp_path):  # noqa: F811
    from mmw.site.mset import root_at
    _, _, _, _, r2 = _split(hosts, tmp_path)
    far, here = root_at(f"farhost:{r2}"), root_at(str(r2))
    assert far.status() == here.status()
    got, want = far.space(), here.space()
    assert isinstance(got, type(want))
    assert got.repos == want.repos and got.labels == want.labels
    assert got.roots.keys() == want.roots.keys() and got.roots
    assert all(isinstance(pair, tuple) for pair in got.roots.values())
    assert far.served_dates(list(got.repos)) == here.served_dates(list(got.repos))
    key = next(iter(got.repos))
    assert far.serve_preview(key, nth(here.home, key, 1)) == here.serve_preview(key, nth(here.home, key, 1))
    assert far.history(key) == here.history(key)
    assert far.move_out_info(key) == here.move_out_info(key)
    assert far.merge_finishing() == here.merge_finishing()
    assert far.dated_urls() == here.dated_urls()
    assert far.dated_expired() == here.dated_expired()
    victim = next((r2 / "example.org/b").glob("@*/*.deb"))
    victim.unlink()
    assert far.verify() == here.verify() != []
    assert far.verify(repair=True) == 1 and victim.exists()


def test_a_newer_remotes_extra_answers_are_left_out():
    from mmw.site.ops import PointSpace
    from mmw.site.sshroot import _made
    from dataclasses import fields
    got = {f.name: None for f in fields(PointSpace)} | {"from_the_future": 1}
    assert isinstance(_made(PointSpace, got), PointSpace)
