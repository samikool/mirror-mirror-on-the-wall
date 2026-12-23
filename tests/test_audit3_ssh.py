"""Audit round 3, group G: roots over ssh. Many files over one connection,
a lock held there, a greeting, a dropped or silent link, and what a command
says of a root it can't reach."""
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.site import blobs, certs, ops, recents, remote, ssh
from mmw.site.apply import ApplyError, RootApply, apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import init_root, load_site, root_home
from mmw.site.lock import LockHeld, SiteLock
from mmw.site.mset import MirrorGone, NoMirror, open_set, root_at
from mmw.site.store import Store
from test_audit3_networks import U, V, _bundle

FAKE = Path(__file__).parent / "fake_ssh"
HOSTS = ("u.test", "v.test")
quiet = lambda *a: None  # noqa: E731
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


@pytest.fixture(autouse=True)
def far_host(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PATH", f"{FAKE}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    (tmp_path / "remote-home").mkdir()
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    for name in ("FAKE_SSH_MODE", "FAKE_SSH_GREETING", "FAKE_SSH_DROP_AT"):
        monkeypatch.delenv(name, raising=False)
    ssh.forget_checked()


def site(*args):
    r = CliRunner().invoke(cli.app, ["site", *map(str, args)])
    assert r.exception is None or isinstance(r.exception, SystemExit), r.exception      # never a traceback
    return r


def _pair(tmp_path, *, u_far=False, suites=("bookworm",)):
    """U in one root and V in the other, one of the two over ssh: (U's folder, V's folder)."""
    a, b = tmp_path / "ru", tmp_path / "rv"
    at = {"u.test": f"farhost:{a}" if u_far else str(a), "v.test": str(b) if u_far else f"farhost:{b}"}
    apply_to_set(None, _bundle(tmp_path, "oak", 1, {U: list(suites), V: ["trixie"]}), place=at, say=quiet)
    return a, b


def _only(tmp_path, n=1):
    root = tmp_path / "ru"
    apply_to_set(None, _bundle(tmp_path, "oak", n, {U: ["bookworm"]}), place={"*": f"farhost:{root}"}, say=quiet)
    return root


def _verbs(tmp_path) -> list[str]:
    """The remote verb of each connection so far."""
    log = (tmp_path / "ssh.log").read_bytes().decode("utf-8", "replace").splitlines()
    return [ln.split(" _root ", 1)[1].split(" ", 1)[0] for ln in log if ln.startswith("['") and " _root " in ln]


def _served(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for h in HOSTS for p in (root / h).rglob("*") if p.is_file()}


# ── row 48: many files, one connection ───────────────────────────────────────

@pytest.mark.parametrize("u_far", [False, True])
def test_a_move_carries_every_file_over_one_connection(tmp_path, u_far):
    suites = [f"s{n}" for n in range(6)]
    a, b = _pair(tmp_path, u_far=u_far, suites=suites)
    before = _served(a)
    (tmp_path / "ssh.log").write_text("")
    r = ops.move_repo(open_set(), "U", "rv")
    verbs = _verbs(tmp_path)
    assert r.files >= 18 and before <= _served(b)
    assert verbs.count("export-many" if u_far else "import-many") == 1
    assert not {"export", "import"} & set(verbs) and len(verbs) < r.files + 12
    assert not any(ops.set_verify(open_set()).values())


def test_a_bundle_takes_every_file_over_one_connection(tmp_path):
    _pair(tmp_path, u_far=True, suites=[f"s{n}" for n in range(6)])
    (tmp_path / "ssh.log").write_text("")
    r = site("bundle", "--to", "elm", "--out", tmp_path / "elm.tar")
    assert r.exit_code == 0, r.output
    assert _verbs(tmp_path).count("export-many") == 1 and "export" not in _verbs(tmp_path)
    with tarfile.open(tmp_path / "elm.tar") as t:
        names = [m.name for m in t.getmembers()]
        for m in t.getmembers()[1:]:
            assert sha(t.extractfile(m).read()) == m.name.rsplit("/", 1)[-1]
    assert names[0] == ".mmw/manifest.jsonl" and names[1:] == sorted(names[1:]) and len(names) > 19


def _store(root: Path, n: int, size: int = 300_000) -> list[str]:
    out = []
    for i in range(n):
        data = bytes([i]) * (size + i)
        out.append(Store(root).add_stream(io.BytesIO(data))[0])
    return sorted(out)


def test_files_come_batch_by_batch_and_one_may_be_left_half_read(tmp_path):
    """More than any pipe holds, in several batches: neither side waits on the other."""
    root = _only(tmp_path)
    cs = _store(root, 12)
    far = root_at(f"farhost:{root}")
    with far.blob_reader() as reader:
        for batch in blobs.batches(cs, 5):
            reader.ask(batch)
            for c in batch:
                with reader.open(c) as (fh, size):
                    if c == batch[1]:
                        fh.read(10)                       # the rest is passed over
                    else:
                        data = fh.read()
                        assert len(data) == size and sha(data) == c


def test_a_file_damaged_on_the_way_is_refused_there(tmp_path):
    root = _only(tmp_path)
    far, good = root_at(f"farhost:{root}"), b"good" * 100
    with pytest.raises(ValueError, match="content hashes to"):
        with far.blob_writer() as writer:
            writer.add(io.BytesIO(good), sha(good), len(good))
            writer.add(io.BytesIO(b"bad"), "ab" * 32, 3)
    assert Store(root).has(sha(good)) and not Store(root).has("ab" * 32)       # what arrived stays


def test_a_file_shorter_than_recorded_is_named(tmp_path):
    root = _only(tmp_path)
    with pytest.raises(ValueError, match="shorter than it should be.*verify --repair"):
        with root_at(f"farhost:{root}").blob_writer() as writer:
            writer.add(io.BytesIO(b"half"), sha(b"half"), 8)


def test_a_root_with_nothing_to_carry_opens_no_connection(tmp_path):
    root = _only(tmp_path)
    far = root_at(f"farhost:{root}")
    (tmp_path / "ssh.log").write_text("")
    with far.blob_reader(), far.blob_writer():
        pass
    assert _verbs(tmp_path) == []


def test_an_older_mmw_there_is_named_with_the_fix(tmp_path, monkeypatch):
    root = _only(tmp_path)
    far, real = root_at(f"farhost:{root}"), ssh.popen
    monkeypatch.setattr(ssh, "popen", lambda host, argv: real(host, ["nothing-like-it" if a.endswith("-many") else a
                                                                     for a in argv]))
    with pytest.raises(ValueError, match=r"mmw is older.*mmw site open farhost:.* --install"):
        with far.blob_reader() as reader:
            reader.ask(["ab" * 32])
            with reader.open("ab" * 32):
                pass
    with pytest.raises(ValueError, match="mmw is older"):
        with far.blob_writer() as writer:
            writer.add(io.BytesIO(b"x"), sha(b"x"), 1)


def test_an_older_machine_still_moves_files_one_by_one(tmp_path):
    """The verbs an older mmw asks of a newer far side."""
    root = _only(tmp_path)
    out = io.BytesIO()
    assert remote.serve_root_command(["import", str(root), sha(b"one")], io.BytesIO(b"one"), out) == 0
    out = io.BytesIO()
    assert remote.serve_root_command(["export", str(root), sha(b"one")], io.BytesIO(), out) == 0
    assert out.getvalue() == b'{"ok": true}\none'


# ── row 46: a lock held there ────────────────────────────────────────────────

def test_a_lock_held_on_an_ssh_root_is_said_by_every_command(tmp_path):
    root = _only(tmp_path)
    (root_home(root) / "lock").write_text("otherhost 4242 2026-12-22T10:00:00\n")
    for args in (("hold", "U"), ("forward", "U"), ("settings", "--keep", "3"), ("tidy",),
                 ("serve", "U", "2026-11-01", "--yes")):
        r = site(*args)
        assert r.exit_code == 5 and "in use by otherhost 4242" in r.output and "--break-lock" in r.output, r.output
    with pytest.raises(LockHeld) as e:
        open_set().roots[0].hold(U)
    assert "4242" in e.value.holder
    assert site("verify", "--break-lock").exit_code == 0 and site("hold", "U").exit_code == 0


# ── row 47: opened before, not reachable now ─────────────────────────────────

def test_a_mirror_out_of_reach_is_never_taken_for_none(tmp_path, monkeypatch):
    root = _only(tmp_path)
    second = _bundle(tmp_path, "oak", 2, {U: ["bookworm"]})
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    ssh.forget_checked()
    with pytest.raises(MirrorGone) as e:
        open_set()
    assert not isinstance(e.value, NoMirror)
    gone = e.value.rootless()
    assert gone.roots == [] and gone.missing == ["ru"] and "can't reach farhost" in gone.missing_reason["ru"]
    r = site("apply", second)
    assert r.exit_code == 1 and "can't reach farhost" in r.output and "to start a new mirror instead" in r.output
    assert "no root yet" not in r.output
    r = site("apply", second, "--root", f"*={tmp_path / 'new'}")          # asked for by name: said, and done
    assert r.exit_code == 0 and f"farhost:{root} isn't here" in r.output


def test_an_update_names_the_root_out_of_reach_first(tmp_path, monkeypatch):
    from mmw.commands import site as S
    _only(tmp_path)
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    ssh.forget_checked()
    from types import SimpleNamespace
    seen = []
    monkeypatch.setattr(S, "far_update_offer", lambda src, mset: seen.append(mset) or SimpleNamespace(
        offer=SimpleNamespace(newest="9.9", current="1.0")))
    r = site("update", tmp_path / "x.tar")
    assert r.exit_code == 1 and "root ru can't be reached" in r.output and "leaves ru on its older mmw" in r.output
    assert seen[0].missing == ["ru"]


def test_adopting_never_starts_a_second_mirror_while_the_first_is_down(tmp_path, monkeypatch):
    from apt_tree import make_tree
    _only(tmp_path)
    make_tree(tmp_path / "www/deb.debian.org/debian")
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    ssh.forget_checked()
    r = site("adopt", tmp_path / "www", "--unverified", "--yes")
    assert r.exit_code == 1 and "can't reach farhost" in r.output and "--root" in r.output
    assert not (tmp_path / "www/.mmw").exists()


# ── row 49: a login shell that prints ────────────────────────────────────────

def test_a_greeting_is_never_taken_for_an_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_GREETING", '*** Welcome ***\n{"event": "error"}\nno newline at the end')
    r = site("open", f"farhost:{tmp_path / 'none'}")
    assert r.exit_code == 1 and "no mirror at" in r.output
    root = _only(tmp_path)
    r = site("serve", "nothere", "2026-11-01", "--yes")
    assert r.exit_code == 1 and "no repository 'nothere'" in r.output
    r = site("serve", "U", "2020-01-01", "--yes")
    assert r.exit_code == 1 and "Expecting value" not in r.output and "2020-01-01" in r.output
    r = site("bundle", "--to", "elm", "--out", tmp_path / "elm.tar")
    assert r.exit_code == 0, r.output
    assert root_at(f"farhost:{root}").arch() == os.uname().machine


# ── row 50: a network that dies without a word ───────────────────────────────

def test_a_side_that_beats_and_falls_silent_is_given_up_on():
    r, w = os.pipe()
    with os.fdopen(r, "rb") as rd, os.fdopen(w, "wb", buffering=0) as wr:
        stdin = remote.patient(rd, 0.4)
        beats = blobs.Beats(lambda: wr.write(remote.BEAT_LINE), 0.1).start()
        began = time.monotonic()
        members = remote.read_members(stdin)
        time.sleep(1)                                      # a slow disk on the other side: longer than its patience
        remote.write_bytes_member(wr, "a", b"abc")
        assert next(members).fh.read() == b"abc"
        beats.stop()
        with pytest.raises(remote.Silence):
            next(members)
        assert 1.2 < time.monotonic() - began < 4


def test_a_silent_apply_lets_go_of_the_lock(tmp_path, monkeypatch):
    root = _only(tmp_path)
    code = ("import sys; from mmw.site import remote; remote.PATIENCE = 1; "
            f"sys.exit(remote.serve_root_command(['apply', {str(root)!r}, '--beats'], sys.stdin.buffer, sys.stdout.buffer))")
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.wait(timeout=20) == 5 and b"nothing heard" in p.stdout.read()
    finally:
        p.stdin.close()
        p.stdout.close()
    assert not (root_home(root) / "lock").exists()


def test_only_the_runs_own_lock_is_removed(tmp_path):
    home = init_root(tmp_path / "r", name="r", set_id="s", network="oak")
    with SiteLock(home) as lock:
        assert lock.ours()
        (home / "lock").write_text("thirdhost 99 2026-12-22T10:00:00\n")       # broken, and taken by another
        assert not lock.ours()
    assert (home / "lock").read_text().startswith("thirdhost")


def test_an_apply_whose_lock_was_taken_switches_nothing(tmp_path):
    from mmw.site.reader import open_source
    root = tmp_path / "r"
    init_root(root, name="r", set_id="s", network="oak")
    with pytest.raises(ApplyError, match="lock was broken"):
        with RootApply(root_home(root), say=quiet) as ra:
            members = open_source(_bundle(tmp_path, "oak", 1, {U: ["bookworm"]}))
            ra.begin(next(members).fh.read())
            for m in members:
                ra.take(m)
            ra.check()
            (root_home(root) / "lock").write_text("thirdhost 99 2026-12-22T10:00:00\n")
            ra.commit()
    assert not _served(root) and (root_home(root) / "lock").exists()


def test_the_lock_says_whether_its_run_still_works(tmp_path):
    import socket
    home = init_root(tmp_path / "r", name="r", set_id="s", network="oak")
    with SiteLock(home), pytest.raises(LockHeld, match="still running"):
        SiteLock(home).__enter__()
    gone = subprocess.Popen(["true"])
    gone.wait()
    (home / "lock").write_text(f"{socket.gethostname()} {gone.pid} 2026-12-22T10:00:00\n")
    with pytest.raises(LockHeld, match="that run is gone"):
        SiteLock(home).__enter__()


# ── row 51: a drop once it had begun ─────────────────────────────────────────

def test_a_drop_while_switching_is_said_as_that(tmp_path, monkeypatch):
    root = _only(tmp_path)
    second = _bundle(tmp_path, "oak", 2, {U: ["bookworm"]})
    monkeypatch.setenv("FAKE_SSH_DROP_AT", '{"event": "result"')
    r = site("apply", second)
    assert r.exit_code == 5 and "dropped while it was switching" in r.output and "apply the bundle again" in r.output
    assert "can't reach" not in r.output and (root / "u.test/debian/pool/bookworm_2.deb").exists()


def test_a_change_whose_answer_is_lost_may_have_been_made(tmp_path, monkeypatch):
    root = _only(tmp_path)
    far = root_at(f"farhost:{root}")
    monkeypatch.setenv("FAKE_SSH_DROP_AT", '{"label"')
    with pytest.raises(ssh.SshError, match="may be done there all the same: check mmw site status"):
        far.hold(U)
    with SiteDB(root_home(root)) as db:
        assert db.repo_state(U).held
    monkeypatch.setenv("FAKE_SSH_DROP_AT", '[{"repo"')              # only asked: nothing can have changed
    with pytest.raises(ssh.SshError, match="^can't reach farhost$"):
        far.status()


def test_a_move_cut_at_its_end_says_what_is_left(tmp_path, monkeypatch):
    _pair(tmp_path)
    monkeypatch.setenv("FAKE_SSH_DROP_AT", '{"changed"')
    r = site("move", "U", "rv", "--yes")
    assert r.exit_code == 1 and "run the same move again" in r.output and "mmw site tidy" in r.output
    monkeypatch.delenv("FAKE_SSH_DROP_AT")
    assert site("move", "U", "rv", "--yes").exit_code == 0
    r = site("move", "U", "rv", "--yes")
    assert r.exit_code == 1 and "already in rv" in r.output and "mmw site tidy" in r.output


# ── row 54: ~ ────────────────────────────────────────────────────────────────

def test_a_home_folder_there_is_that_users(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    r = site("apply", _bundle(tmp_path, "oak", 1, {U: ["bookworm"]}), "--root", "*=farhost:~/m")
    assert r.exit_code == 0, r.output
    assert (tmp_path / "remote-home/m/u.test").is_dir() and not (tmp_path / "~").exists()
    assert site("status").exit_code == 0


# ── row 56: what status and settings say ─────────────────────────────────────

def test_settings_and_local_packages_of_an_ssh_root_are_shown(tmp_path):
    root = _only(tmp_path)
    r = site("settings", "--auto-clean", "--no-dated")
    assert r.exit_code == 0 and "cleans after each apply · dated URLs off" in r.output
    s = load_site(root_home(root))
    assert s.auto_clean and not s.dated
    with SiteDB(root_home(root)) as db:
        db.set_layer(U, signing="resign", key="site")
        db.set_meta(f"hold:{U}", "no key 'site' here")
    r = site("status")
    assert "+ local packages (resign · key site)" in r.output
    assert "held by its local packages: no key 'site' here" in r.output


# ── row 57: one of two roots out of reach ────────────────────────────────────

def test_what_a_command_left_out_is_said(tmp_path, monkeypatch):
    _pair(tmp_path)
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    ssh.forget_checked()
    for args, code in ((("verify",), 1), (("verify", "--points"), 1), (("forward", "--all"), 0), (("clean", "--yes"), 0),
                       (("settings", "--keep", "3"), 0), (("tidy",), 0), (("space",), 0), (("check-signatures",), 1),
                       (("bundle", "--to", "elm", "--out", tmp_path / "elm.tar"), 0)):
        r = site(*args)
        assert "root rv is left out — can't reach farhost" in r.output, (args, r.output)
        assert r.exit_code == code, (args, r.output)
    assert "not checked: rv" in site("verify").output
    r = site("hold", "V")
    assert "root rv, which isn't here (can't reach farhost)" in r.output
    r = site("apply", _bundle(tmp_path, "oak", 2, {U: ["bookworm"], V: ["trixie"]}))
    assert "its root 'rv' isn't here — can't reach farhost" in r.output and "mount" not in r.output


# ── rows 16 and 58 ───────────────────────────────────────────────────────────

def test_the_names_a_certificate_may_have():
    assert certs.dns_names({"127.0.0.1_8080", "a_b.test"}) == {"127.0.0.1", "a_b.test"}
    assert certs.dns_names({"files.pythonhosted.org"}) == {"pypi.org", "files.pythonhosted.org"}
    assert {"marketplace.visualstudio.com", "*.gallery.vsassets.io"} <= certs.dns_names({"p.gallerycdn.vsassets.io"})
    assert "pypi.org" not in certs.dns_names({"u.test"})


def test_certificates_for_a_ported_upstream_beside_a_local_root(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    odd = "http://w.test:8080/apt"
    bundle = _bundle(tmp_path, "oak", 1, {U: ["bookworm"], odd: ["trixie"]}, label=lambda k: "U" if k == U else "Alt")
    # The fixture's base is the URL's host and path; on disk a port is HOST_PORT.
    apply_to_set(None, bundle, place={"u.test": str(a), "*": f"farhost:{b}"}, say=quiet)
    crt, key = certs.make_ca(tmp_path / "ca", "Lab CA", None)
    certs.load_ca(crt, key, None)
    r = site("roots")
    assert "b: no certificate yet for" in r.output
    got = {x.root: x.action for x in certs.sign_set(open_set(), password=None)}
    assert got == {"a": "signed", "b": "signed"}


def test_a_ca_loaded_here_is_missed_on_an_ssh_root(monkeypatch):
    """Its own mmw knows no CA: the certificate it lacks is said from here."""
    from types import SimpleNamespace
    facts = ops.ServingFacts("b", "farhost:/b", ["u.test", "files.pythonhosted.org"], None,
                            "off — no certificate, plain HTTP only")
    root = SimpleNamespace(is_local=False, info=SimpleNamespace(name="b", location="farhost:/b"), serving=lambda: facts,
                           extra_hosts=lambda: ["changelogs.ubuntu.com"])
    assert ops.serving_facts(SimpleNamespace(roots=[root]))[0].notes == []
    monkeypatch.setattr(recents, "ca_paths", lambda: ("ca.crt", "ca.key"))
    assert ops.serving_facts(SimpleNamespace(roots=[root]))[0].notes == [
        "b: no certificate yet for 4 hostname(s) — mmw site certs"]


def _installer(tmp_path, script: str) -> Path:
    inst, data = tmp_path / "mmw-9.9.9-x86_64.tar", script.encode()
    with tarfile.open(inst, "w") as t:
        info = tarfile.TarInfo("mmw-9.9.9/install.sh")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return inst


def test_installing_on_a_new_host_is_no_failure_and_leaves_nothing(tmp_path, monkeypatch):
    tmp = tmp_path / "far-tmp"
    tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp))
    r = site("open", f"farhost:{tmp_path / 'new'}", "--install", _installer(tmp_path, "exit 0\n"))
    assert r.exit_code == 0 and "make one with: mmw site apply BUNDLE" in r.output
    assert list(tmp.iterdir()) == []
    r = site("open", f"farhost:{tmp_path / 'new'}", "--install", _installer(tmp_path, "exit 7\n"))
    assert r.exit_code == 1 and "failed (exit 7)" in r.output and list(tmp.iterdir()) == []


def test_a_signing_problem_there_is_said_in_words(tmp_path, monkeypatch):
    from mmw.core.signing import SigningError
    from mmw.site.mset import LocalRoot
    root = _only(tmp_path)

    def no_key(self, *a, **k):
        raise SigningError("no signing key 'nokey' here")
    monkeypatch.setattr(LocalRoot, "combine", no_key)
    out = io.BytesIO()
    body = b'{"repo": "x", "track": "y", "whens": [], "key": "nokey"}'
    assert remote.serve_root_command(["combine", str(root)], io.BytesIO(body), out) == 1
    assert b"no signing key 'nokey' here" in out.getvalue()
    monkeypatch.setattr(LocalRoot, "combine", lambda self, **k: 1 / 0)
    out = io.BytesIO()
    assert remote.serve_root_command(["combine", str(root)], io.BytesIO(body), out) == 1
    assert b"ZeroDivisionError" in out.getvalue()                        # a bug there: never "failed (1)" alone


def test_a_mirror_made_by_adopting_over_ssh_is_opened_here(tmp_path):
    from apt_tree import make_tree
    make_tree(tmp_path / "www/deb.debian.org/debian")
    r = site("adopt", f"farhost:{tmp_path / 'www'}", "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert f"farhost:{tmp_path / 'www'}" in recents.known()


def test_sshs_own_words_stay_out_of_a_streamed_run():
    assert "LogLevel=QUIET" in ssh.ssh_argv("h", ["true"], quiet=True)
    err = []
    assert ssh.stream("farhost", ["sh", "-c", "echo out; echo err >&2"], out=quiet, err=err.append) == 0
    assert err == ["err"]


# ── the TUI: the same, on its pages ──────────────────────────────────────────

def test_the_tui_sets_an_ssh_roots_clean_up_and_dated_urls(tmp_path):
    from test_site_sections import _run, _to
    from waiting import until
    _only(tmp_path)

    async def check(app, pilot):
        await _to(pilot, app, "s", "settings")
        await until(pilot, lambda: app.screen.query("#set-keep"))
        assert app.screen.query("#set-auto") and app.screen.query("#set-dated")
    _run(open_set(), check)


def test_the_tui_never_calls_a_mirror_right_with_a_root_unchecked():
    from mmw.tui.site.home import _verified
    assert _verified([]) == "every served file is there and right"
    said = _verified([], ["root rv is left out — can't reach farhost"])
    assert "in the roots here" in said and "root rv is left out" in said


def test_manage_opens_a_mirror_on_a_host_that_is_down_as_that(tmp_path, monkeypatch):
    from mmw.commands import site as S
    _only(tmp_path)
    monkeypatch.setenv("FAKE_SSH_MODE", "down")
    ssh.forget_checked()
    got = []
    monkeypatch.setattr("mmw.cli._run_tui", got.append)
    assert S.manage() == 0
    assert got[0].mset.missing == ["ru"] and "can't reach farhost" in got[0].sub_title


# ── group H: the TUI's Break lock, on a host ─────────────────────────────────

def test_a_lock_on_an_ssh_root_is_offered_to_be_broken(tmp_path):
    from test_audit3_tui import _asked, _name, _open, _rows, _site, until
    lock = root_home(_only(tmp_path)) / "lock"

    async def check(app, pilot):
        page = app.screen
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 1 and page.selected_repo() is not None)
        lock.write_text("otherhost 4242 2026-12-22T10:00:00\n")
        page.action_hold()
        await until(pilot, lambda: "otherhost 4242" in _asked(app))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: not lock.exists())
        await until(pilot, lambda: _name(app) == "SiteHomePage" and not page._acting())
        page.action_hold()
        await until(pilot, lambda: any(st.held for st in page._states))
    _site(_open(), check)


def test_an_older_mmw_there_only_cant_say_who_holds_it(tmp_path, monkeypatch):
    from mmw.site.sshroot import SshRoot
    _only(tmp_path)
    root = open_set().roots[0]
    assert root.lock_holder() is None
    assert "lock-holder" in remote._VERBS
    monkeypatch.setattr(SshRoot, "_call", lambda self, verb, *a, **k: (_ for _ in ()).throw(ValueError(f"unknown verb {verb!r}")))
    assert root.lock_holder()[1] == "unknown"
