"""Audit round 3, group F: a far side fed by several networks, bundles that
come late, twice or never, and served files nginx can read."""
import json
import os
import stat
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.core.disk_io import ops as dops
from mmw.site import identity, ops, recents
from mmw.site.apply import ApplyError, apply_to_set, plan_set_apply
from mmw.site.db import SiteDB
from mmw.site.home import init_root, load_site
from mmw.site.mset import open_set, root_at
from mmw.site.tracks import PointDraft, content_ident, split_tracks
from site_apt_rows import Repo, sha
from site_format3 import write_format3

U, V = "https://u.test/debian", "https://v.test/apt"


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _at(n):
    return f"202611{n:02d}T060000Z"


def _repo(key, n, suites, until=None):
    """Day `n` of a repository: each suite with one package of that day."""
    r = Repo(key.split("//")[1].replace(":", "_"))      # on disk a port is HOST_PORT
    for s in suites:
        r.suite(s, f"{n:02d} Nov 2026 00:00:00 UTC" + (f"\nValid-Until: {until}" if until else ""), [
            r.deb(f"pool/{s}_{n}.deb")])
    return r


def _bundle(tmp_path, network, n, repos, *, label=None, keys=True, created=None, left=(), selection=True, lost=(),
            fields=None, name=None, until=None):
    """`network`'s bundle of day `n`. `repos`: key → its suites. Its label
    (what keys/ is named by) is `label(key)`, its name U or V."""
    named = {U: "U", V: "V"}
    label = label or (lambda key: named.get(key, "Alt"))
    created = created or _at(n)
    out, blobs, mirrors, files = {}, {}, [], {"nginx/mirror.conf": f"# {network} {sorted(repos)}\n".encode()}
    for key, suites in repos.items():
        r = _repo(key, n, suites, until)
        pts = [(PointDraft(d.track, d.ident, d.date, {**d.fields, **(fields or {}).get(key, {})}, d.files), created, None)
               for d in split_tracks(r.rows, [r.base], r.read, created)]
        out[key] = (named.get(key, "Alt"), [r.base], pts)
        blobs |= {c: b for c, b in r.blobs.items() if not any(w in p for p, x in r.rows.items() if x == c for w in lost)}
        mirrors.append({"name": named.get(key, "Alt"), "provider": "apt", "source_url": key, "source": key,
                        "label": label(key)})
        if keys:
            files[f"keys/{label(key)}/k.gpg"] = f"key of {key}".encode()
    return write_format3(tmp_path / (name or f"{network}-{created}.tar"), network, out, blobs,
                         network_files=files if selection else {k: v for k, v in files.items() if k.startswith("keys/")},
                         settings=json.dumps({"network": {"name": network}, "mirrors": mirrors,
                                              **({"lists_all": True} if left is not None else {})}),
                         selection=selection or None, created=created, left=None if left is None else list(left))


def _apply(root, path, **kw):
    try:
        mset = open_set([str(root)])
    except LookupError:
        mset = None
    return apply_to_set(mset, path, place={"*": str(root)}, say=lambda *a: None, **kw)


@pytest.fixture
def far(tmp_path):
    root = tmp_path / "srv"
    init_root(root, name="main", set_id="s1", network="oak")
    return root


def _served(root, key=U):
    base = root / key.split("//")[1]
    return sorted(p.name for p in (base / "pool").glob("*.deb"))


def _nginx(root):
    return (root / "nginx/mirror.conf").read_text()


def _cli(*args):
    return CliRunner().invoke(cli.app, ["site", *map(str, args)])


# ── a bundle applied again, or late ──────────────────────────────────────────

@pytest.mark.parametrize("network", ["oak", "elm"])
def test_an_older_bundle_doesnt_decide_which_suites_are_served(far, tmp_path, network):
    first = _bundle(tmp_path, network, 1, {U: ["noble"]})
    kw = {"deploy": {"U"}}
    _apply(far, first, **kw)
    _apply(far, _bundle(tmp_path, network, 2, {U: ["noble", "jammy"]}), **kw)
    r = _apply(far, first, **kw)
    assert _served(far) == ["jammy_2.deb", "noble_2.deb"]                    # was: jammy no longer served
    assert any("this bundle is older than" in line for line in r.lines)
    _apply(far, _bundle(tmp_path, network, 3, {U: ["noble"]}), **kw)
    _apply(far, tmp_path / f"{network}-{_at(2)}.tar", **kw)
    assert _served(far) == ["noble_3.deb"]                                   # was: the dropped suite back


def test_an_older_bundle_takes_no_repository_out_of_nginx(far, tmp_path):
    first = _bundle(tmp_path, "oak", 1, {U: ["noble"]})
    _apply(far, first)
    _apply(far, _bundle(tmp_path, "oak", 2, {U: ["noble"], V: ["stable"]}))
    newest = _nginx(far)
    r = _apply(far, first)
    assert _nginx(far) == newest and (far / "keys/V/k.gpg").exists()
    assert _served(far, V) == ["stable_2.deb"] and not r.per_root["main"].network_changed


def test_a_clock_set_back_doesnt_stop_the_next_bundles(far, tmp_path):
    """Dates say which bundle is newer — unless it names the last one as the one it follows."""
    _apply(far, _bundle(tmp_path, "oak", 20, {U: ["noble"]}))
    path = _bundle(tmp_path, "oak", 3, {U: ["noble", "jammy"]})
    import tarfile
    with tarfile.open(path) as tar:
        members = [(m, tar.extractfile(m).read()) for m in tar]
    import io
    with tarfile.open(path, "w") as tar:
        for m, data in members:
            if m.name == ".mmw/manifest.jsonl":
                head, rest = data.split(b"\n", 1)
                data = json.dumps({**json.loads(head), "previous": _at(20)}).encode() + b"\n" + rest
                m.size = len(data)
            tar.addfile(m, io.BytesIO(data))
    _apply(far, path)
    assert "jammy_3.deb" in _served(far)


def test_a_repository_whose_drop_was_said_in_a_lost_bundle_goes(far, tmp_path):
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["stable"]}))
    r = _apply(far, _bundle(tmp_path, "oak", 3, {U: ["noble"]}))
    assert _served(far, V) == [] and any("V  no longer in oak — stops being served" in x for x in r.lines)
    # One repository's bundle (--repo), or an older mmw's, lists a part: nothing is concluded from it.
    _apply(far, _bundle(tmp_path, "oak", 4, {V: ["stable"]}, left=None))
    assert _served(far) == ["noble_3.deb"] and _served(far, V) == ["stable_4.deb"]


def test_a_refused_first_bundle_claims_nothing(tmp_path):
    root = tmp_path / "new"
    bad = _bundle(tmp_path, "elm", 1, {U: ["noble"]})
    import io
    import tarfile
    with tarfile.open(bad) as tar:                                            # a delta: its key isn't in it
        members = [(m, tar.extractfile(m).read()) for m in tar]
    with tarfile.open(bad, "w") as tar:
        for m, data in members:
            if data != f"key of {U}".encode():
                if m.name == ".mmw/manifest.jsonl":
                    head, rest = data.split(b"\n", 1)
                    head = json.loads(head)
                    data = json.dumps({**head, "file_count": head["file_count"] - 1}).encode() + b"\n" + rest
                    m.size = len(data)
                tar.addfile(m, io.BytesIO(data))
    with pytest.raises(ApplyError, match="bring a full bundle"):
        _apply(root, bad)
    assert load_site(root / ".mmw/site").network is None and recents.known() == []
    _apply(root, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    assert load_site(root / ".mmw/site").network == "oak" and _served(root) == ["noble_1.deb"]


# ── what one network's bundle does to the other's repositories ───────────────

def test_a_repository_its_own_network_drops_stays_whole_for_the_other(far, tmp_path):
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["stable"]}))
    _apply(far, _bundle(tmp_path, "elm", 1, {U: ["noble"]}))
    r = _apply(far, _bundle(tmp_path, "oak", 2, {V: ["stable"]}, left=[U]))
    assert any("U  no longer in oak — still served for elm" in x for x in r.lines)
    for bundle in (None, ("elm", 3, {U: ["noble"]}), ("oak", 4, {V: ["stable"]})):
        if bundle:
            _apply(far, _bundle(tmp_path, *bundle))
        assert "u.test" in _nginx(far) and "v.test" in _nginx(far), bundle
        assert (far / "keys/U/k.gpg").read_bytes() == f"key of {U}".encode(), bundle
        assert ops.verify(far / ".mmw/site") == [], bundle
    # Its own network brings it again: once in nginx, its key the network's own.
    _apply(far, _bundle(tmp_path, "oak", 5, {U: ["noble"], V: ["stable"]}))
    assert (far / "keys/U/k.gpg").exists() and ops.verify(far / ".mmw/site") == []
    with SiteDB(far / ".mmw/site") as db:
        assert all(t.gone for t in db.tracks(U) if t.name == "keys")


def test_one_already_left_without_nginx_gets_it_from_the_others_next_bundle(far, tmp_path):
    _apply(far, _bundle(tmp_path, "oak", 1, {V: ["stable"]}))
    _apply(far, _bundle(tmp_path, "elm", 1, {U: ["noble"]}), deploy={"U"})
    with SiteDB(far / ".mmw/site") as db:                                     # as an older mmw left it
        db.delete_meta("foreign_mirrors")
    _apply(far, _bundle(tmp_path, "elm", 2, {U: ["noble"]}))
    assert "u.test" in _nginx(far) and (far / "keys/U/k.gpg").exists()


def test_a_deployed_repository_brings_its_keys_whatever_its_label(far, tmp_path):
    _apply(far, _bundle(tmp_path, "oak", 1, {V: ["stable"]}))
    _apply(far, _bundle(tmp_path, "elm", 1, {U: ["noble"]}, label=lambda _k: "docker"), deploy={"u"})
    assert (far / "keys/docker/k.gpg").exists() and "u.test" in _nginx(far)
    home = far / ".mmw/site"
    assert ops.verify_points(home) == [] and ops.verify(home) == []
    assert [t.name for t, _rows in ops.history(home, U)] == ["u.test/debian/dists/noble"]
    from mmw.site.dated import days
    with SiteDB(home) as db:
        assert list(days(db, ops._roots(home).store(ops._roots(home).primary), U)) == ["2026-11-01"]


def test_deploy_says_what_the_bundle_lacks_and_what_a_delta_may(far, tmp_path):
    _apply(far, _bundle(tmp_path, "oak", 1, {V: ["stable"]}))
    path = _bundle(tmp_path, "elm", 1, {U: ["noble"]})
    r = _cli("apply", path, "--deploy", "nosuch", "--root", f"*={far}")
    assert r.exit_code == 1 and "--deploy nosuch: this bundle has no such repository — it has: U" in r.output
    assert "mmw bundle -n elm --full, then mmw site apply BUNDLE --deploy 'U'" in r.output
    plan = plan_set_apply(open_set([str(far)]), path)
    assert not plan.full
    from mmw.tui.site.apply_flow import DeployPage
    assert any("mmw bundle -n elm --full" in str(getattr(w, "content", "")) for w in
               DeployPage("elm", plan.not_here, plan.full).compose_body())


def test_an_archive_at_another_address_is_remembered(far, tmp_path):
    alt = "https://mirror.test/debian"
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    _apply(far, _bundle(tmp_path, "elm", 1, {alt: ["noble", "jammy"]}))         # the same Release of noble
    assert _served(far) == ["jammy_1.deb", "noble_1.deb"]
    _apply(far, _bundle(tmp_path, "elm", 2, {alt: ["noble"]}))                  # was: "not mirrored here"
    assert _served(far) == ["noble_2.deb"]
    r = _apply(far, _bundle(tmp_path, "elm", 3, {}, left=[alt]))
    assert any("U  no longer in elm — still served for oak" in x for x in r.lines)


@pytest.mark.parametrize("network", ["oak", "elm"])
def test_a_merged_address_stays_the_one_chosen(far, tmp_path, network):
    """A later bundle under the address merged away, with no Release in common: its day
    was stored at that address, and clients of the chosen one got a 404."""
    alt = "https://mirror.test/debian"
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    _apply(far, _bundle(tmp_path, network, 2, {alt: ["noble"]}, left=None, name="alt.tar"), deploy={alt})
    out = _cli("merge", "U", "Alt", "--yes", "--root", far)
    assert out.exit_code == 0, out.output
    _apply(far, _bundle(tmp_path, network, 3, {alt: ["noble"]}, left=None, name="alt3.tar"))
    _apply(far, _bundle(tmp_path, "oak", 4, {U: ["noble"]}, left=None))
    with SiteDB(far / ".mmw/site") as db:
        (st,) = db.repo_states()
        assert st.bases == ["mirror.test/debian"]
        assert [t.name for t in db.tracks(st.repo) if t.name.endswith("noble")] == ["mirror.test/debian/dists/noble"]
    assert _served(far, alt) == ["noble_4.deb"] and not (far / "u.test/debian/dists").exists()


def test_history_from_the_archive_at_another_address_joins_its_suites(far, tmp_path):
    alt = "https://mirror.test/debian"
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    for network in ("oak", "elm"):
        _apply(far, _bundle(tmp_path, network, 1, {alt: ["noble"]}, selection=False, keys=False, left=None,
                            name=f"history-{network}.tar"))
        with SiteDB(far / ".mmw/site") as db:
            assert [t.name for t in db.tracks(U)] == ["u.test/debian/dists/noble"], network


def test_only_archives_of_one_origin_look_alike(far, tmp_path):
    docker = {V: {"Origin": "Docker", "Label": "Docker CE"}}
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    r = _apply(far, _bundle(tmp_path, "elm", 2, {V: ["noble"]}, fields=docker), deploy={"V"})
    assert not any("looks like" in line for line in r.lines)
    out = _cli("merge", "U", "V", "--yes", "--root", far)
    assert out.exit_code == 1 and _served(far) == ["noble_1.deb"]                # was: U's tree removed
    r = _apply(far, _bundle(tmp_path, "elm", 3, {"https://x.test/d": ["noble"]}, left=None))
    assert any("Alt looks like U (same Debian noble)" in line for line in r.lines)
    unnamed = identity.Known("k", "K", ["b"], fields={("", "", "noble")})
    assert unnamed.fields and not any("looks like" in x for x in identity.match([unnamed], _header({})).lines)


def _header(fields):
    from mmw.core.publisher.manifest import ManifestHeader
    return ManifestHeader("n", _at(1), None, True, format=3, selection=True, points={
        "https://y.test/z": {"label": "Y", "bases": ["y.test/z"], "points": [
            {"track": "t", "ident": "release:1", "date": _at(1), "stamp": _at(1), "fields": {"Codename": "noble", **fields}}]}})


def _files_bundle(tmp_path, network, n, names):
    files = {f"files.pythonhosted.org/packages/a/{x}-1.0-py3-none-any.whl": x.encode() for x in names}
    rows = {p: sha(b) for p, b in files.items()}
    draft = PointDraft("", content_ident(rows), _at(n), {}, rows)
    return write_format3(tmp_path / f"{network}-{n}.tar", network, {"pypi": ("PyPI", ["files.pythonhosted.org"],
                         [(draft, _at(n), None)])}, {sha(b): b for b in files.values()}, created=_at(n), selection=True)


def test_apply_says_which_packages_of_the_other_network_go(far, tmp_path):
    _apply(far, _files_bundle(tmp_path, "oak", 1, ["both", *"abcde"]))
    r = _apply(far, _files_bundle(tmp_path, "elm", 2, ["both", "z"]))
    said = [x for x in r.lines if "no longer served" in x]
    assert said and "5 packages from oak no longer served: a 1.0, b 1.0, c 1.0 and 2 more" in said[0]
    r = _apply(far, _files_bundle(tmp_path, "elm", 3, ["both"]))                # its own doing: nothing to say
    assert not any("no longer served" in x for x in r.lines)


def test_status_says_when_two_suites_disagree_on_a_file(far, tmp_path):
    def bring(network, n, suite, body):
        r = Repo("u.test/debian")
        r.suite(suite, f"{n:02d} Nov 2026 00:00:00 UTC", [r.deb("pool/shared.deb", body)])
        pts = [(d, _at(n), None) for d in split_tracks(r.rows, [r.base], r.read, _at(n))]
        _apply(far, write_format3(tmp_path / f"{network}{n}.tar", network, {U: ("U", [r.base], pts)}, r.blobs,
                                  created=_at(n), selection=True))
    bring("oak", 1, "noble", b"one")
    assert ops.marks(far / ".mmw/site", U) == [] or not any("differs" in m for m in ops.marks(far / ".mmw/site", U))
    bring("elm", 2, "jammy", b"two")
    out = _cli("status", "--root", far).output
    assert "pool/shared.deb differs between two suites" in out and "hash mismatch" in out and "from elm, oak" in out


def test_the_review_says_what_of_another_networks_bundle_isnt_applied(far, tmp_path):
    from mmw.site.apply import plan_apply
    from mmw.tui.site.apply_flow import ApplyReviewPage
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    path = _bundle(tmp_path, "elm", 2, {U: ["noble"]})
    plan = plan_apply(open_set([str(far)]), path)
    assert ApplyReviewPage(plan, path, foreign=True)._totals().startswith("not applied: this network's nginx setup")
    assert ApplyReviewPage(plan, path)._totals().startswith("always applied: keys")


# ── days, holds, and which bundle brought what ───────────────────────────────

def _synced(tmp_path, network, n, synced, created, repos):
    """As the connected side makes them: points carry the time of their sync."""
    path = _bundle(tmp_path, network, n, repos, created=created)
    import io
    import tarfile
    with tarfile.open(path) as tar:
        members = [(m, tar.extractfile(m).read()) for m in tar]
    with tarfile.open(path, "w") as tar:
        for m, data in members:
            if m.name == ".mmw/manifest.jsonl":
                head, rest = data.split(b"\n", 1)
                head = json.loads(head)
                for meta in head["points"].values():
                    for p in meta["points"]:
                        p["stamp"] = synced
                data = json.dumps(head).encode() + b"\n" + rest
                m.size = len(data)
            tar.addfile(m, io.BytesIO(data))
    return path


def test_as_of_a_bundle_goes_by_what_had_arrived(far, tmp_path):
    from mmw.tui.site.sections import arrived_bundles
    _apply(far, _synced(tmp_path, "oak", 1, "20261101T010000Z", "20261101T020000Z", {U: ["noble"]}))
    _apply(far, _synced(tmp_path, "elm", 2, "20261102T010000Z", "20261101T010000Z", {U: ["noble"]}))  # made earlier
    _apply(far, _synced(tmp_path, "oak", 3, "20261103T010000Z", "20261103T020000Z", {U: ["noble"], V: ["stable"]}))
    mset = open_set([str(far)])
    assert arrived_bundles(mset) == [("20261103T020000Z", None, 2, "oak"), ("20261101T020000Z", None, 1, "oak"),
                                     ("20261101T010000Z", None, 1, "elm")]
    for stamp, day in (("20261101T020000Z", 1), ("20261101T010000Z elm", 2), ("20261103T020000Z", 3)):
        r = _cli("serve-bundle", stamp, "--root", far, "--yes")
        assert r.exit_code == 0 and _served(far) == [f"noble_{day}.deb"], (stamp, r.output)
    r = _cli("serve-bundle", "20251101T000000Z", "--root", far, "--yes")
    assert r.exit_code == 1 and "(20261101T010000Z)" in r.output              # names what to type
    out = _cli("history", "U", "--root", far).output
    assert "from elm, oak" in out and "· elm" in out


def test_points_from_before_bundles_were_noted_are_placed_by_date(far, tmp_path):
    from mmw.tui.site.sections import arrived_bundles
    _apply(far, _synced(tmp_path, "oak", 1, "20261101T010000Z", "20261101T020000Z", {U: ["noble"]}))
    _apply(far, _synced(tmp_path, "oak", 3, "20261103T010000Z", "20261103T020000Z", {U: ["noble"]}))
    with SiteDB(far / ".mmw/site") as db:
        db._conn.execute("UPDATE points SET bundle = NULL")
        db._conn.execute("UPDATE applied SET network = NULL, previous = CASE id WHEN 2 THEN '20261101T020000Z' END")
        db._conn.commit()
    mset = open_set([str(far)])
    assert [b[2:] for b in arrived_bundles(mset)] == [(1, "oak"), (0, "oak")]
    assert _cli("serve-bundle", "20261101T020000Z", "--root", far, "--yes").exit_code == 0
    assert _served(far) == ["noble_1.deb"]


def test_serving_one_suite_leaves_a_held_repositorys_others(far, tmp_path):
    home = far / ".mmw/site"
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble", "jammy"]}))
    ops.hold(home, U)
    _apply(far, _bundle(tmp_path, "oak", 2, {U: ["noble", "jammy"]}))
    ops.serve(home, U, "2026-11-01", "noble")
    assert _served(far) == ["jammy_1.deb", "noble_1.deb"]                    # was: jammy moved to day 2
    ops.serve(home, U, "2026-11-02", "noble")
    assert _served(far) == ["jammy_1.deb", "noble_2.deb"]
    ops.forward(home, U)
    assert _served(far) == ["jammy_2.deb", "noble_2.deb"]


def test_a_move_takes_along_what_is_known_of_the_networks(far, tmp_path):
    other = tmp_path / "two"
    init_root(other, name="two", set_id="s1", network="oak")
    both = open_set([str(far), str(other)])
    for r in both.roots:
        r.set_identity(members=["main", "two"])
    alt = "https://mirror.test/debian"
    apply_to_set(open_set([str(far), str(other)]), _bundle(tmp_path, "oak", 1, {U: ["noble"]}), place={"*": str(far)})
    apply_to_set(open_set([str(far), str(other)]), _bundle(tmp_path, "elm", 1, {alt: ["noble", "jammy"]}))
    ops.move_repo(open_set([str(far), str(other)]), "U", "two")
    with SiteDB(other / ".mmw/site") as db:
        assert db.repo_state(U).aliases == (alt,)
        jammy = next(t for t in db.tracks(U) if t.name.endswith("jammy"))
        assert db.track_listed(jammy.id)["elm"] == _at(1) and "elm" in db.newest_brought(jammy.id)
        assert db.points(jammy.id)[0].bundle == f"{_at(1)} elm"


def test_over_ssh_the_same_holds(tmp_path, monkeypatch):
    """What two networks do to each other, with the mirror's root on another machine."""
    from pathlib import Path
    monkeypatch.setenv("PATH", f"{Path(__file__).parent / 'fake_ssh'}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    root, alt = tmp_path / "there", "https://mirror.test/debian"
    where = f"farhost:{root}"

    def apply(path, **kw):
        try:
            mset = open_set([where])
        except LookupError:
            mset = None
        return apply_to_set(mset, path, place={"*": where}, say=lambda *a: None, **kw)
    apply(_bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["stable"]}))
    assert load_site(root / ".mmw/site").network == "oak"
    apply(_bundle(tmp_path, "elm", 1, {alt: ["noble"]}))
    apply(_bundle(tmp_path, "oak", 2, {V: ["stable"]}))
    r = apply(_bundle(tmp_path, "elm", 3, {alt: ["noble"]}, keys=False))
    assert _served(root) == ["noble_3.deb"] and "u.test" in _nginx(root) and (root / "keys/U/k.gpg").exists(), r.lines
    apply(tmp_path / f"oak-{_at(1)}.tar")
    assert _served(root, V) == ["stable_2.deb"] and "u.test" in _nginx(root)
    (t, _rows), = open_set([where]).roots[0].history(U)
    assert t.networks == ("elm",)


# ── several roots, and who may read them ─────────────────────────────────────

def test_a_first_apply_killed_over_two_roots_can_be_run_again(tmp_path):
    path = _bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["stable"]})
    code = ("import os, sys\nfrom mmw.site import apply as A\n"
            "A.RootApply.check = lambda self: os._exit(9)\n"
            "A.apply_to_set(None, sys.argv[1], place={'u.test': sys.argv[2], '*': sys.argv[3]})")
    one, two = tmp_path / "one", tmp_path / "two"
    assert subprocess.run([sys.executable, "-c", code, path, str(one), str(two)]).returncode == 9
    again = ("apply", path, "--root", f"u.test={one}", "--root", f"*={two}")
    r = _cli(*again)
    assert r.exit_code == 5 and "mmw site verify --break-lock" in r.output
    _cli("verify", "--break-lock")                                            # as it says
    r = _cli(*again)
    assert r.exit_code == 0 and "held back" not in r.output, r.output
    assert _served(one) == ["noble_1.deb"] and _served(two, V) == ["stable_1.deb"]


def test_roots_nothing_remembers_are_opened_by_naming_them(tmp_path):
    path = _bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["stable"]})
    one, two = tmp_path / "one", tmp_path / "two"
    for root in (one, two):
        init_root(root, name=root.name, set_id="s1", network=None)
        root_at(str(root)).set_identity(members=["one", "two"], hosts={"u.test": "one", "v.test": "two"})
    r = _cli("apply", path, "--root", f"u.test={one}", "--root", f"*={two}")
    assert r.exit_code == 0 and _served(two, V) == ["stable_1.deb"], r.output


def test_what_a_killed_apply_shared_between_roots_is_cleared(far, tmp_path):
    left = far / ".mmw/store/.tmp/spool-1"
    left.mkdir(parents=True)
    (left / "x").write_bytes(b"x")
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))                    # was: Is a directory
    assert not left.exists()


def _shut(root):
    """What another user can't read or enter, but for mmw's own notes."""
    out = [] if root.stat().st_mode & 0o005 == 0o005 else ["."]
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in (".mmw", ".mmw-rendered")]
        out += [x for x in dirs if os.stat(f"{d}/{x}").st_mode & 0o005 != 0o005]
        out += [x for x in files if not os.stat(f"{d}/{x}").st_mode & 0o004]
    return out


@pytest.fixture
def umask077():
    before = os.umask(0o077)
    yield
    os.umask(before)


def test_what_a_far_side_serves_is_readable_whatever_the_umask(tmp_path, umask077):
    root = tmp_path / "srv"
    _apply(root, _bundle(tmp_path, "oak", 1, {U: ["noble"]}))
    _apply(root, _bundle(tmp_path, "oak", 2, {U: ["noble"]}))
    assert _shut(root) == [] and list((root / "u.test/debian").glob("@*"))
    assert stat.S_IMODE((root / ".mmw").stat().st_mode) == 0o700
    # A tree an older mmw left shut is said, and opened.
    (root / "u.test/debian/dists/noble/Release").chmod(0o600)
    (root / "u.test").chmod(0o700)
    home = root / ".mmw/site"
    assert any("nginx can't read it" in p for p in ops.verify(home))
    assert ops.repair(home) >= 2 and _shut(root) == [] and ops.verify(home) == []


def test_what_publish_writes_is_readable_whatever_the_umask(tmp_path, up, umask077):
    from test_pypi_publish import _cfg, _publish, _src, _sync
    cfg = _cfg(tmp_path, _src())
    _sync(cfg)
    _publish(cfg)
    root = cfg.networks[0].root
    assert (root / "pypi.org/simple/index.html").exists() and _shut(root) == []
    # The far side runs the tree's own renderer.
    from mmw.core.publisher.bundle import bundle_network
    far = tmp_path / "far"
    _apply(far, str(bundle_network(cfg.networks[0], cfg, cfg.settings.mirror_dir, tmp_path / "b.tar").out_path))
    assert (far / "pypi.org/simple/index.html").exists() and _shut(far) == []


def test_a_private_file_is_left_to_the_umask(tmp_path, umask077):
    dops.atomic_write(tmp_path / "private/site.toml", b"s")
    assert stat.S_IMODE((tmp_path / "private/site.toml").stat().st_mode) == 0o600


def test_a_kill_after_a_repository_left_still_takes_it_out(far, tmp_path, monkeypatch):
    """The first run noted that the network dropped it, and died before the
    switch: the same bundle again found nothing left to do, and it stayed served."""
    from mmw.site import apply as A
    _apply(far, _bundle(tmp_path, "oak", 1, {U: ["noble"], V: ["noble"]}))
    b = _bundle(tmp_path, "oak", 2, {U: ["noble"]}, left=[V])

    class Killed(BaseException):
        pass

    def kill(*_a, **_k):
        raise Killed
    with monkeypatch.context() as m:
        m.setattr(A, "choose", kill)
        with pytest.raises(Killed):
            _apply(far, b)
    _apply(far, b)
    with SiteDB(far / ".mmw/site") as db:
        served = {s.label: A._served_by_track(db, s) for s in db.repo_states()}
    assert served["U"] and not served["V"]


def test_nginxs_own_setup_is_not_a_served_file(far, tmp_path):
    """An image an old publish wrote for its owner alone: Docker reads it, nginx never does."""
    from mmw.site.ops import _unreadable
    tmp_path.chmod(0o755)
    (tmp_path / "nginx").mkdir()
    for rel in ("nginx/nginx-latest.tar", "deb"):
        (tmp_path / rel).write_text("x")
        (tmp_path / rel).chmod(0o600)
    assert [rel for rel, _bits in _unreadable(tmp_path, ["nginx/nginx-latest.tar", "deb"])] == ["deb"]
