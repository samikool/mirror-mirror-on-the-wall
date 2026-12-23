"""A root's export is planned and written one repository at a time: the far
side sends each repository's line as soon as it is planned, the writer takes
it and lets it go before the next is planned — and the bundle is the same,
byte for byte, as when every plan was whole first."""
import gc
import hashlib
import io
import json
import os
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
from site_apt_rows import Repo

from mmw.site.blobs import LocalReader
from mmw.site import home as H
from mmw.site import ssh, sshroot
from mmw.site.db import SiteDB
from mmw.site.export import export_bundle, iter_root_export_plan
from mmw.site.mset import open_set
from mmw.site.roots import Roots
from mmw.site.timeline import import_rows

FAKE = Path(__file__).parent / "fake_ssh"
DEB, OTHER, THIRD = "https://ex.org/debian/", "https://ex.org/other/", "https://ex.org/third/"
STAMP = "20261201T000000Z"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PATH", f"{FAKE}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    import mmw.core.publisher.manifest as manifest
    monkeypatch.setattr(manifest, "now_stamp", lambda: STAMP)


def _day(db, store, key, label, base, suite, day, *, shared=(), skip=None):
    """`suite` on `day`: its own debs 1…day, plus `shared` debs whose bytes
    another repository's also carry."""
    r = Repo(base)
    pkgs = [r.deb(f"pool/{label}{i}.deb") for i in range(1, day + 1)]
    pkgs += [r.deb(f"pool/s{i}.deb", f"shared {i}".encode()) for i in shared]
    r.suite(suite, f"0{day} Nov 2026 00:00:00 UTC", pkgs)
    for cs, data in r.blobs.items():
        if not (skip and r.rows.get(f"{base}/{skip}") == cs):
            store.add_stream(io.BytesIO(data), expect=cs)
    import_rows(db, store, key, label, [base], r.rows, {c: len(b) for c, b in r.blobs.items()},
                f"2026110{day}T120000Z", None, set())


def _root(path, name):
    home = H.init_root(path, name=name, set_id="s1", network="oak")
    roots = Roots(H.load_site(home))
    return home, roots.store(roots.primary)


@pytest.fixture
def far(tmp_path):
    """Two roots of one mirror: r1 with debian (three days, a lost file on the
    third) and other (sharing debs with debian, deployed from a third network,
    keys of its own); r2 with third, sharing a deb with r1."""
    h1, s1 = _root(tmp_path / "r1", "r1")
    h2, s2 = _root(tmp_path / "r2", "r2")
    with SiteDB(h1) as db:
        for d in (1, 2):
            _day(db, s1, DEB, "debian", "ex.org/debian", "bookworm", d, shared=(1,))
        _day(db, s1, DEB, "debian", "ex.org/debian", "trixie", 3, skip="pool/debian3.deb")
        for d in (1, 2):
            _day(db, s1, OTHER, "other", "ex.org/other", "stable", d, shared=(1, 2))
        db.set_meta("timeline", "1")
        db.set_meta("settings", json.dumps({"network": {"name": "oak"}, "mirrors": [{"name": "debian"}]}))
        db.set_meta("foreign_mirrors", json.dumps({OTHER: [{"name": "other", "url": "https://ex.org/other/"}]}))
        keys = {"keys/other/b.asc": b"KEY B", "keys/other/a.asc": b"KEY A", "keys/debian/d.asc": b"KEY D"}
        for data in keys.values():
            s1.add_stream(io.BytesIO(data), expect=hashlib.sha256(data).hexdigest())
        db.set_network_files({p: hashlib.sha256(d).hexdigest() for p, d in keys.items()},
                             {hashlib.sha256(d).hexdigest(): len(d) for d in keys.values()})
    with SiteDB(h2) as db:
        _day(db, s2, THIRD, "third", "ex.org/third", "edge", 1, shared=(2,))
        db.set_meta("timeline", "1")
    return tmp_path / "r1", tmp_path / "r2"


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# What the export wrote when every root's plan was whole before the first byte;
# taken again when each point's fields got its Origin and Label (all that differed).
GOLDEN_ALL = "84c3087756f2b97ac9f278d4da1e0e4458521241435676dbdd16506c753c85c7"
GOLDEN_NEW = "d0987d01f9b6708691fd36a843c97c6bb4051e8b55781778165fd9b39906b0e8"


def _record_some(r1):
    """elm has debian's two days: the files those carried don't go again,
    though other's points carry them too."""
    from test_site_export_plan import repos_planned
    home = H.root_home(r1)
    first = repos_planned(home, "elm")
    with SiteDB(home) as db:
        db.record_export("elm", [(rx["key"], pt["ident"], pt["files"]) for rx in first for pt in rx["points"]
                                 if rx["key"] == DEB], "20261115T000000Z")


def test_the_bundle_is_byte_identical(far, tmp_path):
    r1, r2 = far
    out = tmp_path / "all.tar"
    export_bundle(open_set([str(r1), str(r2)]), "pine", str(out), mode="all")
    _record_some(r1)
    new = tmp_path / "new.tar"
    export_bundle(open_set([str(r1), str(r2)]), "elm", str(new))
    assert (_sha(out), _sha(new)) == (GOLDEN_ALL, GOLDEN_NEW)


def test_the_bundle_is_byte_identical_through_ssh(far, tmp_path):
    r1, r2 = far
    out = tmp_path / "all.tar"
    m = open_set([str(r1), f"farhost:{r2}"])
    assert any(isinstance(r, sshroot.SshRoot) for r in m.roots)
    export_bundle(m, "pine", str(out), mode="all")
    _record_some(r1)
    new = tmp_path / "new.tar"
    export_bundle(open_set([f"farhost:{r1}", str(r2)]), "elm", str(new))
    assert (_sha(out), _sha(new)) == (GOLDEN_ALL, GOLDEN_NEW)
    assert b"export-plan-lines" in (tmp_path / "ssh.log").read_bytes()


def test_an_older_far_side_gives_the_same_bundle(far, tmp_path, monkeypatch):
    r1, r2 = far
    real = ssh.popen

    def older(host, remote):                # a far side that doesn't know the streaming verb
        return real(host, ["unknown-verb-here" if a == "export-plan-lines" else a for a in remote])
    monkeypatch.setattr(ssh, "popen", older)
    out = tmp_path / "all.tar"
    export_bundle(open_set([f"farhost:{r1}", f"farhost:{r2}"]), "pine", str(out), mode="all")
    assert _sha(out) == GOLDEN_ALL
    log = (tmp_path / "ssh.log").read_bytes()
    assert b"export-plan-lines" not in log and b"export-plan" in log


# ── one repository at a time ────────────────────────────────────────────────

def test_the_far_side_sends_a_repository_before_planning_the_next(far, monkeypatch):
    """Repository 2 is never planned before repository 1's line is taken."""
    r1, _r2 = far
    taken: list[str] = []
    real = SiteDB.tracks

    def tracks(self, repo):
        if repo == OTHER and DEB not in taken:
            raise AssertionError("asked for other before debian's line was taken")
        return real(self, repo)
    monkeypatch.setattr(SiteDB, "tracks", tracks)
    for part in iter_root_export_plan(H.root_home(r1), "elm", repos=None, mode="all", since=None):
        if "repo" in part:
            taken.append(part["repo"]["key"])
    assert taken == [DEB, OTHER]


class _Files(dict):
    """A point's file map the test can watch go."""


def _part(i: int, watch: list) -> dict:
    files = _Files({f"ex.org/r{i}/f{j}": f"{i:02d}{j:062d}" for j in range(3)})
    watch.append(weakref.ref(files))
    return {"repo": {"key": f"k{i}", "label": f"r{i}", "bases": [f"ex.org/r{i}"], "skipped": [],
                     "extra_mirrors": [], "keys": {}, "sizes": {c: 1 for c in files.values()},
                     "points": [{"track": "t", "ident": f"i{i}", "date": "20261101T000000Z",
                                 "stamp": "20261101T000000Z", "snap_label": None,
                                 "fields": {"Suite": "s"}, "files": files}]}}


class _FakeRoot:
    """A root whose planner fails if asked for repository 2 while the writer
    still holds repository 1's points."""

    def __init__(self):
        self.info = SimpleNamespace(name="fake")
        self.watch: list = []

    def export_targets(self):
        return []

    def export_plan_parts(self, target, repos, mode, since):
        yield {"head": {"settings": None}}
        for i in range(1, 4):
            gc.collect()
            held = [w for w in self.watch if w() is not None]
            assert not held, f"repository {i - 1}'s points still held when {i} was asked for"
            yield _part(i, self.watch)
        yield {"send": {f"{i:02d}{j:062d}": 1 for i in range(1, 4) for j in range(3)}}
        yield {"end": {"repos": 3}}


@pytest.mark.parametrize("dry_run", [True, False])
def test_the_writer_never_holds_two_repositories(tmp_path, dry_run):
    root = _FakeRoot()
    blobs = {}

    class _Blob(io.BytesIO):
        def __enter__(self):
            return self

    root.export_blob = lambda c: _Blob(blobs.setdefault(c, b"x"))
    root.blob_reader = lambda: LocalReader(root)
    root.record_export = lambda *a: None
    m = SimpleNamespace(roots=[root], network="oak")
    r = export_bundle(m, "elm", str(tmp_path / "x.tar"), mode="all", dry_run=dry_run)
    assert (r.points, r.files, r.bytes) == (3, 9, 9)
    assert sorted(r.per_repo) == ["r1", "r2", "r3"]


def test_the_ssh_stream_yields_each_line_as_it_comes(far, monkeypatch):
    """The local side takes a repository's line before the far side sends the next."""
    r1, _r2 = far
    lines = [ln.encode() + b"\n" for ln in map(json.dumps, iter_root_export_plan(
        H.root_home(r1), "elm", repos=None, mode="all", since=None))]
    given: list[int] = []

    class _Out:
        def __iter__(self):
            yield ssh.MARK + b"\n"
            for n, raw in enumerate(lines):
                given.append(n)
                yield raw

        def close(self):
            pass

    class _Proc:
        def __init__(self):
            self.stdout, self.returncode = _Out(), 0

            class _In:
                write = close = staticmethod(lambda *a: None)
            self.stdin = _In()

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc())
    root = _ssh_root(r1)
    seen = 0
    for part in root.export_plan_parts("elm", None, "all", None):
        seen += 1
        assert len(given) == seen                 # nothing read ahead
    assert seen == len(lines)


def _ssh_root(path) -> sshroot.SshRoot:
    from mmw.site.home import read_root
    info = read_root(str(path))
    return sshroot.SshRoot(f"farhost:{info.path}", {"path": str(info.path), "name": info.name, "set_id": info.set_id,
                                               "network": info.network, "members": list(info.members),
                                               "hostnames": []})


# ── the far side's verb holds one repository too ───────────────────────────

class _FarRoot:
    """A far side's root whose planner fails if the verb still holds the
    line before when it asks for the next."""

    def __init__(self):
        self.watch: list = []

    def export_plan_parts(self, target, repos, mode, since):
        yield {"head": {"settings": None}}
        for i in range(1, 4):
            gc.collect()
            assert not [w for w in self.watch if w() is not None], \
                f"repository {i - 1}'s line still held when {i} was planned"
            yield _part(i, self.watch)
        yield {"end": {"repos": 3}}


def test_the_far_side_verb_never_holds_two_repositories():
    from mmw.site import remote
    out = io.BytesIO()
    ask = io.BytesIO(json.dumps({"target": "elm", "repos": None, "mode": "all", "since": None}).encode())
    assert remote._export_plan_lines(_FarRoot(), [], ask, out) == 0
    assert len(out.getvalue().splitlines()) == 5


def test_an_end_count_must_be_a_number():
    from mmw.site.export import assemble_plan
    repo = _part(1, [])
    with pytest.raises(ValueError, match="ended after 1 of True"):
        assemble_plan(iter([{"head": {}}, repo, {"end": {"repos": True}}]))


# ── the spool sits beside the bundle ───────────────────────────────────────

def _spools(where: Path) -> list[str]:
    return sorted(p.name for p in where.iterdir() if ".spool" in p.name)


def test_the_spool_sits_beside_the_bundle_and_goes(far, tmp_path, monkeypatch):
    from mmw.site import export
    r1, r2 = far
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    seen = []
    real = export._Spool.__init__

    def spy(self, rows, beside=None):
        real(self, rows, beside)
        seen.append(self.path)
    monkeypatch.setattr(export._Spool, "__init__", spy)
    export_bundle(open_set([str(r1), str(r2)]), "pine", str(out_dir / "a.tar"), mode="all")
    (path,) = seen
    assert path.parent == out_dir and path.name.startswith("a.tar.") and path.name.endswith(".spool")
    assert _spools(out_dir) == []
    stop = __import__("threading").Event()
    stop.set()
    with pytest.raises(ValueError, match="stopped"):
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(out_dir / "b.tar"), mode="all", stop_event=stop)
    assert _spools(out_dir) == [] and not (out_dir / "b.tar").exists()


def test_a_spool_that_cant_be_written_says_where(far, tmp_path, monkeypatch):
    from mmw.site import export
    r1, r2 = far
    real = export._Spool.__init__

    def small(self, rows, beside=None):          # a disk with no room past what's there
        real(self, rows, beside)
        pages = self._db.execute("PRAGMA page_count").fetchone()[0]
        self._db.execute(f"PRAGMA max_page_count = {pages}")
    monkeypatch.setattr(export._Spool, "__init__", small)
    out = tmp_path / "c.tar"
    with pytest.raises(ValueError, match=r"c\.tar\.\w+\.spool .*disk is full"):
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(out), mode="all")
    assert _spools(tmp_path) == [] and not out.exists()


def _unlockable(monkeypatch):
    """A folder SQLite can't hold a database in (a FUSE or network mount
    that can't lock): opening the spool beside the bundle fails."""
    import sqlite3

    from mmw.site import export
    real = export._Spool._open

    def refuse(self, where):
        if where:
            raise sqlite3.OperationalError("database is locked")
        real(self, where)
    monkeypatch.setattr(export._Spool, "_open", refuse)


@pytest.mark.parametrize("code", [None, 3850])         # Python 3.10's shape (no code); SQLITE_IOERR_LOCK
def test_a_spool_sqlite_cant_lock_falls_back_though_it_says_disk_io_error(far, tmp_path, monkeypatch, code):
    """The probe wrote: the disk takes writes. "disk I/O error" from SQLite
    then — with no code to tell (Python 3.10), or a lock's — is a folder it
    can't hold a database in, not a full one: the temporary folder is used."""
    import sqlite3

    from mmw.site import export
    r1, r2 = far
    real = export._Spool._open

    def unlockable(self, where):
        if where:
            e = sqlite3.OperationalError("disk I/O error")
            if code is not None:
                e.sqlite_errorcode = code
            raise e
        real(self, where)
    monkeypatch.setattr(export._Spool, "_open", unlockable)
    out = tmp_path / "out"
    out.mkdir()
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    assert _sha(out / "all.tar") == GOLDEN_ALL
    (note,) = r.notes
    assert note.startswith("the bundle's folder can't hold its working spool (disk I/O error) — using ")


def test_a_folder_that_cant_hold_the_spool_uses_the_temp_folder(far, tmp_path, monkeypatch):
    r1, r2 = far
    _unlockable(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    assert _sha(out / "all.tar") == GOLDEN_ALL
    (note,) = r.notes
    assert note.startswith("the bundle's folder can't hold its working spool (database is locked) — using ")
    assert note.endswith("instead; it needs about the manifest's size there")
    assert sorted(p.name for p in out.iterdir()) == ["all.tar"]


def test_the_cli_says_the_spool_moved(far, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mmw.cli import app
    r1, _r2 = far
    _unlockable(monkeypatch)
    r = CliRunner().invoke(app, ["site", "bundle", "--to", "pine", "--all", "--out", str(tmp_path / "x.tar"),
                                 "--root", str(r1)])
    assert r.exit_code == 0, r.output
    assert "warning: the bundle's folder can't hold its working spool" in r.output


# ── nothing of a repository lingers in the readers' frames ─────────────────

def test_the_planner_lets_a_repositorys_last_point_go(far):
    """Item: the planner's frame holds no point of the repository it yielded."""
    from mmw.site.export import _plan_repos
    r1, _r2 = far
    home = H.root_home(r1)
    with SiteDB(home) as db:
        g = _plan_repos(db, home, "elm", None, "all", None)
        rx = next(g)
        assert rx.points
        frame = g.gi_frame.f_locals
        assert frame["files"] is None and frame["p"] is None and frame["t"] is None
        g.close()


def test_the_ssh_reader_lets_a_lines_bytes_go(far, monkeypatch):
    """Item: the ssh reader's frame holds no line's raw bytes while the next comes."""
    from mmw.site import export
    r1, _r2 = far
    lines = [json.dumps(p).encode() + b"\n" for p in iter_root_export_plan(
        H.root_home(r1), "elm", repos=None, mode="all", since=None)]
    readers = []
    real = export.check_parts

    def spy(parts, damaged):
        readers.append(parts)
        return real(parts, damaged)
    monkeypatch.setattr(export, "check_parts", spy)

    class _Proc:
        def __init__(self):
            self.stdout, self.returncode = iter(lines), 0
            self.stdout = type("O", (), {"__iter__": lambda s: iter([ssh.MARK + b"\n", *lines]), "close": lambda s: None})()

            class _In:
                write = close = staticmethod(lambda *a: None)
            self.stdin = _In()

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc())
    for part in _ssh_root(r1).export_plan_parts("elm", None, "all", None):
        if "repo" in part:
            assert "raw" not in readers[0].gi_frame.f_locals


# ── the spool is the export's own file, and any error with it names it ─────

def test_a_file_already_named_like_the_spool_is_never_touched(far, tmp_path):
    r1, r2 = far
    mine = tmp_path / "all.tar.spool"
    mine.write_bytes(b"the user's own file")
    export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert mine.read_bytes() == b"the user's own file"
    assert _sha(tmp_path / "all.tar") == GOLDEN_ALL


def test_two_exports_to_one_folder_keep_to_their_own_spools(far, tmp_path):
    """Another export's live spool beside the same bundle survives this one, whole."""
    from mmw.site import export
    r1, r2 = far
    other = export._Spool(rows=True, beside=tmp_path / "all.tar")
    other.add_rows([("x", "c" * 64, None, 1, ())])
    try:
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
        assert other.path.exists() and list(other.lines()) == [b'{"p": "x", "c": "' + b"c" * 64 + b'", "s": 1}\n']
        assert _spools(tmp_path) == [other.path.name]
    finally:
        other.close()
    assert _spools(tmp_path) == []


def test_an_old_spool_left_by_a_killed_export_is_said_not_removed(far, tmp_path):
    r1, r2 = far
    old = tmp_path / "all.tar.abc123.spool"
    old.write_bytes(b"")
    os.utime(old, (0, 0))
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert r.notes == [f"old spool left by an earlier export: {old} — delete it"] and old.exists()


def test_a_spool_that_cant_be_removed_still_falls_back(far, tmp_path, monkeypatch):
    """The folder refuses the database and its removal: still the temp folder, said."""
    from mmw.core import disk_io
    r1, r2 = far
    _unlockable(monkeypatch)
    real = disk_io.ops.unlink

    def stuck(path, *a, **k):
        if str(path).endswith(".spool"):
            raise PermissionError(f"can't remove {path}")
        return real(path, *a, **k)
    monkeypatch.setattr(disk_io.ops, "unlink", stuck)
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert any("can't hold its working spool" in n for n in r.notes)
    assert _sha(tmp_path / "all.tar") == GOLDEN_ALL


def test_a_missing_folder_is_said_as_such(far, tmp_path):
    r1, r2 = far
    with pytest.raises(ValueError, match=r"no folder .*nope — make it") as e:
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "nope" / "all.tar"), mode="all")
    assert "spool" not in str(e.value)


def test_a_home_relative_bundle_and_its_spool_are_one_place(far, tmp_path, monkeypatch):
    r1, r2 = far
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", "~/all.tar", mode="all")
    assert _sha(home / "all.tar") == GOLDEN_ALL and not r.notes
    assert sorted(p.name for p in home.iterdir()) == ["all.tar"] and not (tmp_path / "~").exists()


def test_a_spool_read_error_names_the_spool(far, tmp_path, monkeypatch):
    from mmw.site import export
    r1, r2 = far
    real = export._Spool.totals

    def broken(self):
        self._db.execute("DROP TABLE carry")
        return real(self)
    monkeypatch.setattr(export._Spool, "totals", broken)
    with pytest.raises(ValueError, match=r"working file in .*all\.tar\.\w+\.spool \(no such table") as e:
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert str(e.value).endswith("nothing was written; free space or check the disk there, and try again")
    assert _spools(tmp_path) == []


def test_a_live_spool_stays_fresh_through_a_long_tar(far, tmp_path, monkeypatch):
    """Writing members (reads only, no journal) still touches the spool, so a
    concurrent export never calls it a leftover."""
    import time

    from mmw.site import export
    r1, r2 = far
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    mtimes, real = [], LocalReader.open

    def slow(self, checksum):                        # a day-long tar phase, a minute per member
        (spool,) = tmp_path.glob("all.tar.*.spool")
        mtimes.append(spool.stat().st_mtime)         # touched before each member
        assert export._stale_spools(tmp_path / "all.tar") == []          # never called a leftover
        os.utime(spool, (0, 0))                      # as stale as can be, until the tar loop touches it
        clock[0] += 61
        return real(self, checksum)
    monkeypatch.setattr(LocalReader, "open", slow)
    export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert mtimes and min(mtimes) > time.time() - 3600
    assert _sha(tmp_path / "all.tar") == GOLDEN_ALL


def test_a_spool_touched_within_the_day_is_not_reported(far, tmp_path):
    import time
    r1, r2 = far
    recent = tmp_path / "all.tar.live1.spool"
    recent.write_bytes(b"")
    os.utime(recent, (time.time() - 23 * 3600,) * 2)
    r = export_bundle(open_set([str(r1), str(r2)]), "pine", str(tmp_path / "all.tar"), mode="all")
    assert r.notes == [] and recent.exists()


def test_the_first_touch_happens_however_early_the_clock(tmp_path, monkeypatch):
    """A monotonic clock just past boot (under a minute) still touches at once."""
    import time

    from mmw.site import export
    monkeypatch.setattr(time, "monotonic", lambda: 5.0)
    spool = export._Spool(rows=True, beside=tmp_path / "x.tar")
    try:
        os.utime(spool.path, (0, 0))
        spool.keep_fresh()
        assert spool.path.stat().st_mtime > time.time() - 3600
    finally:
        spool.close()


def test_a_folder_the_spool_cant_be_made_in_is_refused_at_once(far, tmp_path, monkeypatch):
    """Only a folder SQLite can't lock in moves the spool to the temporary
    folder: one the bundle can't be written to (full, read-only, not ours)
    is refused before anything is written, naming the folder and why."""
    import errno
    import tempfile
    r1, r2 = far
    out = tmp_path / "out"
    out.mkdir()

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(tempfile, "mkstemp", full)
    with pytest.raises(ValueError) as e:
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    assert str(e.value) == (f"can't write the bundle's working spool in {out} (No space left on device) — "
                            "nothing was written; free space or check the disk there, or write the bundle elsewhere")
    assert sorted(p.name for p in out.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_read_only_bundle_folder_is_refused_at_once(far, tmp_path):
    r1, r2 = far
    out = tmp_path / "ro"
    out.mkdir()
    out.chmod(0o555)
    try:
        with pytest.raises(ValueError, match=rf"can't write the bundle's working spool in {out} \(Permission denied\)"):
            export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    finally:
        out.chmod(0o755)


@pytest.mark.parametrize("message,code", [("database or disk is full", 13),
                                          ("database or disk is full", None),
                                          ("disk I/O error", 778)])
def test_a_full_disk_sqlite_reports_is_refused_not_moved_to_the_temp_folder(far, tmp_path, monkeypatch, message, code):
    """The spool file made, the disk then full: SQLite says so (SQLITE_FULL)
    — refused like any full folder, never a fallback that fills another disk."""
    import sqlite3

    from mmw.site import export
    r1, r2 = far
    real = export._Spool._open

    def full(self, where):
        if where:
            e = sqlite3.OperationalError(message)
            if code is not None:
                e.sqlite_errorcode = code
            raise e
        real(self, where)
    monkeypatch.setattr(export._Spool, "_open", full)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(ValueError, match=rf"can't write the bundle's working spool in {out} "
                                         rf"\({message}\)"):
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    assert sorted(p.name for p in out.iterdir()) == []


@pytest.mark.parametrize("code,why", [("EDQUOT", "Disk quota exceeded"), ("ENOSPC", "No space left on device"),
                                      ("EROFS", "Read-only file system")])
def test_a_spool_the_disk_cant_take_is_refused_from_the_probe_write(far, tmp_path, monkeypatch, code, why):
    """A quota SQLite would report only as "disk I/O error" (and, on Python
    3.10, with no code to tell it from a lock it can't take) arrives as the
    OSError it is: the spool file's first write is a plain one."""
    import errno

    from mmw.site import export
    r1, r2 = far
    out = tmp_path / "out"
    out.mkdir()
    real = os.write

    def write(fd, data):
        if os.readlink(f"/proc/self/fd/{fd}").endswith(export.SPOOL_SUFFIX):
            raise OSError(getattr(errno, code), why)
        return real(fd, data)
    monkeypatch.setattr(os, "write", write)
    with pytest.raises(ValueError) as e:
        export_bundle(open_set([str(r1), str(r2)]), "pine", str(out / "all.tar"), mode="all")
    assert f"can't write the bundle's working spool in {out} ({why})" in str(e.value)
    assert sorted(p.name for p in out.iterdir()) == []
