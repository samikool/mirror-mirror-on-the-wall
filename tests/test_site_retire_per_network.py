"""A track's retirement follows the networks that list it."""
import io
import sqlite3

import pytest
from site_apt_rows import Repo
from site_format3 import write_format3

from mmw.site import ops
from mmw.site.adopt import adopt_tree, check_tree, find_trees
from mmw.site.apply import apply_bundle, apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import init_root, load_site, save_settings
from mmw.site.mset import open_set
from mmw.site.roots import Roots
from mmw.site.switch import switch_in
from mmw.site.tracks import split_tracks

BASE = "ex.org/debian"
REPO = "debian"
TRIXIE = f"{BASE}/dists/trixie/Release"


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    return init_root(root, name="main", set_id="s1", network="oak"), root


def _repository(suites, day):
    repo = Repo(BASE)
    for suite in suites:
        repo.suite(suite, f"{day:02d} Nov 2026 00:00:00 UTC", [])
    return repo


def _apply(site, tmp_path, network, day, *suites, selection=True, direct=False):
    home, root = site
    repo = _repository(suites, day)
    stamp = f"202611{day:02d}T000000Z"
    points = [(d, stamp, None) for d in split_tracks(repo.rows, [BASE], repo.read, stamp)]
    path = write_format3(tmp_path / f"{network}-{day}.tar", network, {REPO: ("Debian", [BASE], points)},
                         repo.blobs, created=stamp, selection=selection)
    if direct:
        return apply_bundle(home, path, say=lambda *a: None)
    return apply_to_set(open_set([str(root)]), path, place={"*": str(root)}, say=lambda *a: None)


def test_foreign_suite_survives_own_next_bundle(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "bookworm")
    _apply(site, tmp_path, "elm", 2, "trixie")
    assert (site[1] / TRIXIE).is_file()

    _apply(site, tmp_path, "oak", 3, "bookworm")

    assert (site[1] / TRIXIE).is_file()


def test_suite_retires_when_every_contributor_dropped_it(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "bookworm", "trixie")
    _apply(site, tmp_path, "elm", 2, "bookworm", "trixie")
    _apply(site, tmp_path, "oak", 3, "bookworm")
    assert (site[1] / TRIXIE).is_file()

    _apply(site, tmp_path, "elm", 4, "bookworm")

    assert not (site[1] / TRIXIE).exists()


def test_foreign_selection_can_retire_its_own_suite(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "bookworm")
    _apply(site, tmp_path, "elm", 2, "bookworm", "trixie")
    assert (site[1] / TRIXIE).is_file()

    _apply(site, tmp_path, "elm", 3, "bookworm")

    assert not (site[1] / TRIXIE).exists()


def test_adopted_suite_is_never_retired_by_a_bundle(site, tmp_path):
    repo = _repository(["trixie"], 1)
    original = tmp_path / "original"
    for path in repo.rows:
        dest = original / path.removeprefix(f"{BASE}/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(repo.read(path))
    (tree,) = find_trees(original)
    adopt_tree(site[0], tree, check_tree(tree, None), repo=REPO, label="Debian", base=BASE)
    assert (site[1] / TRIXIE).is_file()

    _apply(site, tmp_path, "oak", 2, "bookworm", direct=True)

    assert (site[1] / TRIXIE).is_file()


def test_upgrade_keeps_existing_gone_flags(site):
    home, _root = site
    with SiteDB(home) as db:
        gone = db.ensure_track(REPO, "trixie", {})
        present = db.ensure_track(REPO, "bookworm", {})
    with sqlite3.connect(home / "site.db") as conn:
        conn.execute("PRAGMA user_version=0")  # schema before per-network contributions
        conn.execute("DROP TABLE IF EXISTS track_networks")
        conn.execute("DELETE FROM meta WHERE key = 'track-networks'")
        conn.execute("UPDATE tracks SET gone = 1 WHERE id = ?", (gone,))

    with SiteDB(home) as db:
        assert db.track(gone).gone
        assert not db.track(present).gone
    with sqlite3.connect(home / "site.db") as conn:
        rows = conn.execute("SELECT track, network, present FROM track_networks ORDER BY track").fetchall()
    assert rows == [(gone, "oak", 0), (present, "oak", 1)]


def test_export_does_not_create_a_contribution(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "bookworm", "trixie")
    _apply(site, tmp_path, "elm", 2, "trixie", selection=None)
    _apply(site, tmp_path, "oak", 3, "bookworm")

    assert not (site[1] / TRIXIE).exists()


def test_move_preserves_track_contributions(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "bookworm", "trixie", "bullseye")
    _apply(site, tmp_path, "oak", 2, "bookworm", "trixie")
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    ops.move_repo(open_set(), REPO, "other")
    moved = other / ".mmw" / "site", other
    with SiteDB(moved[0]) as db:
        assert {t.suite for t in db.tracks(REPO) if t.gone} == {"bullseye"}

    _apply(moved, tmp_path, "oak", 3, "bookworm", direct=True)

    assert not (other / TRIXIE).exists()
    assert not (other / f"{BASE}/dists/bullseye/Release").exists()


def test_last_contributor_can_retire_the_last_suite(site, tmp_path):
    _apply(site, tmp_path, "oak", 1, "trixie")
    assert (site[1] / TRIXIE).is_file()

    _apply(site, tmp_path, "oak", 2)

    assert not (site[1] / TRIXIE).exists()


def test_upgrade_without_home_network_keeps_omitted_suite_retired(site, tmp_path):
    home, root = site
    _apply(site, tmp_path, "oak", 1, "bookworm", "trixie")
    _apply(site, tmp_path, "oak", 2, "bookworm")
    save_settings(home, load_site(home).model_copy(update={"network": None}))
    with sqlite3.connect(home / "site.db") as conn:
        conn.execute("PRAGMA user_version=0")  # schema before per-network contributions
        conn.execute("DROP TABLE track_networks")
        conn.execute("DELETE FROM meta WHERE key = 'track-networks'")

    with SiteDB(home) as db:
        assert next(t.gone for t in db.tracks(REPO) if t.suite == "trixie")
    _apply(site, tmp_path, "oak", 3, "bookworm", direct=True)
    assert not (root / TRIXIE).exists()

    _apply(site, tmp_path, "oak", 4, "bookworm", "trixie", direct=True)
    assert (root / TRIXIE).is_file()


@pytest.mark.parametrize("network", ["oak", None])
def test_timeline_upgrade_keeps_older_suite_retired(site, tmp_path, network):
    home, root = site
    save_settings(home, load_site(home).model_copy(update={"network": network}))
    roots = Roots(load_site(home))
    store = roots.store(roots.primary)
    with SiteDB(home) as db:
        for day, suites in enumerate((["bookworm", "trixie"], ["bookworm"]), 1):
            repo = _repository(suites, day)
            for checksum, data in repo.blobs.items():
                store.add_stream(io.BytesIO(data), expect=checksum)
            files = [(path, checksum, len(repo.blobs[checksum])) for path, checksum in repo.rows.items()]
            version = db.add_version(REPO, "Debian", day, str(day), f"202611{day:02d}T000000Z",
                                     None, [BASE], files)
        switch_in(db, roots, REPO, version)

    assert not (root / TRIXIE).exists()
    _apply(site, tmp_path, "oak", 3, "bookworm", selection=None, direct=True)

    assert not (root / TRIXIE).exists()


def test_move_keeps_a_pending_release_check(site, tmp_path):
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.site.timeline import UNCHECKED, import_points
    from mmw.site.tracks import PointDraft
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    track = f"{BASE}/dists/sid"
    draft = PointDraft(track, "release:" + "cd" * 32, "20261101T000000Z", {"Suite": "sid"},
                       {f"{track}/InRelease": "e" * 64})
    roots = Roots(load_site(home))
    with SiteDB(home) as db:
        (o,) = import_points(db, roots.store(roots.primary), REPO, "Debian", [BASE],
                             [(draft, "20261101T000000Z", None)], {"e" * 64: 1}, set())
        db.stub_point(o.point)        # a held point's blobs are copied by a move; its InRelease is not here
        assert len(db.metas(UNCHECKED)) == 1
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    ops.move_repo(open_set(), REPO, "other")
    with SiteDB(other / ".mmw" / "site") as db:
        (p,) = [p for t in db.tracks(REPO) for p in db.points(t.id, stubs=True)
                if p.ident == draft.ident]
        assert list(db.metas(UNCHECKED)) == [f"{UNCHECKED}{p.track}:{p.ident}"]


def test_a_held_pending_point_moves_incomplete_and_says_so(site, tmp_path):
    """A held point whose InRelease never arrived has a blob this root lacks:
    the move carries it incomplete, with its mark, and says so."""
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.site.timeline import UNCHECKED, import_points
    from mmw.site.tracks import PointDraft
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    track = f"{BASE}/dists/sid"
    draft = PointDraft(track, "release:" + "cd" * 32, "20261101T000000Z", {"Suite": "sid"},
                       {f"{track}/InRelease": "e" * 64})
    roots = Roots(load_site(home))
    with SiteDB(home) as db:
        (o,) = import_points(db, roots.store(roots.primary), REPO, "Debian", [BASE],
                             [(draft, "20261101T000000Z", None)], {"e" * 64: 1}, set())
        assert db.point(o.point).held and len(db.metas(UNCHECKED)) == 1
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    assert ops.move_preview(open_set(), REPO, "other").copies >= 0
    result = ops.move_repo(open_set(), REPO, "other")
    assert any("Debian sid 2026-11-01: moved incomplete — 1 file(s) not in main's store" in n
               for n in result.notes)
    with SiteDB(other / ".mmw" / "site") as db:
        (p,) = [p for t in db.tracks(REPO) for p in db.points(t.id, stubs=True) if p.ident == draft.ident]
        assert p.held and db.point_files(p.id) == draft.files
        assert list(db.metas(UNCHECKED)) == [f"{UNCHECKED}{p.track}:{p.ident}"]


def test_a_move_names_a_placeholder_its_inrelease_can_settle(site, tmp_path):
    """The move runs the follow-ups on the destination: a placeholder whose
    InRelease came along is named by its Release there."""
    import hashlib
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.site.tracks import PLACEHOLDER_PREFIX, PointDraft, release_ident
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    data = b"Origin: Debian\nSuite: sid\nCodename: sid\nDate: 02 Nov 2026 00:00:00 UTC\n"
    cs = hashlib.sha256(data).hexdigest()
    roots = Roots(load_site(home))
    roots.store(roots.primary).add_stream(io.BytesIO(data))
    track = f"{BASE}/dists/sid"
    with SiteDB(home) as db:
        tid = db.ensure_track(REPO, track, {"Suite": "sid"})
        db.import_point(tid, PointDraft(track, PLACEHOLDER_PREFIX + cs, "20261102T000000Z", {"Suite": "sid"},
                                        {f"{track}/InRelease": cs}), {cs: len(data)}, "20261102T000000Z", None)
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    ops.move_repo(open_set(), REPO, "other")
    with SiteDB(other / ".mmw" / "site") as db:
        idents = {p.ident for t in db.tracks(REPO) for p in db.points(t.id, stubs=True)}
    assert release_ident(None, data) in idents
    assert not any(i.startswith(PLACEHOLDER_PREFIX) for i in idents)


def _settleable(site, tmp_path):
    """A served placeholder whose InRelease is in the store, beside a point
    already named by that Release: a move settles one into the other."""
    import hashlib
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.site.tracks import PLACEHOLDER_PREFIX, PointDraft, release_ident
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    data = b"Origin: Debian\nSuite: sid\nCodename: sid\nDate: 02 Nov 2026 00:00:00 UTC\n"
    cs = hashlib.sha256(data).hexdigest()
    roots = Roots(load_site(home))
    roots.store(roots.primary).add_stream(io.BytesIO(data))
    track = f"{BASE}/dists/sid"
    with SiteDB(home) as db:
        tid = db.ensure_track(REPO, track, {"Suite": "sid"})
        files = {f"{track}/InRelease": cs}
        real, _ = db.import_point(tid, PointDraft(track, release_ident(None, data), "20261102T000000Z",
                                                  {"Suite": "sid"}, files), {cs: len(data)}, "20261102T000000Z", None)
        placeholder, _ = db.import_point(tid, PointDraft(track, PLACEHOLDER_PREFIX + cs, "20261102T000000Z",
                                                         {"Suite": "sid"}, files), {cs: len(data)},
                                         "20261102T000000Z", None)
        serving = db.repo_state(REPO).serving.id
        db.set_state_points(serving, [*db.state_points(serving), placeholder])
    return data, real, placeholder


def test_a_served_placeholder_the_move_settles_leaves_valid_served_points(site, tmp_path):
    from mmw.site.tracks import release_ident
    data, _real, _placeholder = _settleable(site, tmp_path)
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    ops.move_repo(open_set(), REPO, "other")
    with SiteDB(other / ".mmw" / "site") as db:
        serving = db.repo_state(REPO).serving
        pts = db.state_points(serving.id)
        assert pts and all(db.point(p) is not None for p in pts)
        assert release_ident(None, data) in {db.point(p).ident for p in pts}


def test_a_moves_follow_up_lines_reach_its_result(site, tmp_path):
    from mmw.site.timeline import UNCHECKED
    from mmw.site.tracks import PointDraft
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    track = f"{BASE}/dists/sid"
    with SiteDB(home) as db:
        (t,) = [t for t in db.tracks(REPO) if t.name.endswith("bookworm")]
        release = next(iter(db.point_files(db.points(t.id)[0].id).values()))
        tid = db.ensure_track(REPO, track, {"Suite": "sid"})
        db.import_point(tid, PointDraft(track, "release:" + "ab" * 32, "20261101T000000Z", {"Suite": "sid"},
                                        {f"{track}/Release": release}), db.blob_sizes({release}),
                        "20261101T000000Z", None)
        db.set_meta(f"{UNCHECKED}{tid}:release:{'ab' * 32}", "1")
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    result = ops.move_repo(open_set(), REPO, "other")
    assert any("Debian sid 2026-11-01: its Release isn't the one it was recorded with" in n for n in result.notes)


def _incomplete_setup(site, tmp_path, cs="e" * 64):
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.site.timeline import import_points
    from mmw.site.tracks import PointDraft
    home, _root = site
    _apply(site, tmp_path, "oak", 1, "bookworm")
    track = f"{BASE}/dists/sid"
    draft = PointDraft(track, "release:" + "cd" * 32, "20261101T000000Z", {"Suite": "sid"},
                       {f"{track}/InRelease": cs})
    roots = Roots(load_site(home))
    with SiteDB(home) as db:
        import_points(db, roots.store(roots.primary), REPO, "Debian", [BASE], [(draft, "20261101T000000Z", None)],
                      {cs: 1}, set())
    return draft


def test_the_incomplete_note_counts_only_what_the_destination_lacks(site, tmp_path):
    """The source never had a file, but the destination does: nothing is
    missing there, so nothing is said to be."""
    import hashlib
    from mmw.site.home import load_site, read_root
    from mmw.site.roots import Roots
    blob = b"an InRelease only the destination holds"
    cs = hashlib.sha256(blob).hexdigest()
    _incomplete_setup(site, tmp_path, cs)
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    roots = Roots(load_site(read_root(str(other)).home))
    roots.store(roots.primary).add_stream(io.BytesIO(blob), expect=cs)
    result = ops.move_repo(open_set(), REPO, "other")
    assert not [n for n in result.notes if "moved incomplete" in n]
    with SiteDB(other / ".mmw" / "site") as db:
        assert any(p.ident == "release:" + "cd" * 32 for t in db.tracks(REPO) for p in db.points(t.id, stubs=True))


def test_move_says_its_notes_on_the_cli(site, tmp_path):
    from typer.testing import CliRunner
    from mmw import cli
    _incomplete_setup(site, tmp_path)
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    r = CliRunner().invoke(cli.app, ["site", "move", REPO, "other", "--root", str(site[1]), "--yes"])
    assert r.exit_code == 0, r.output
    assert "! Debian sid 2026-11-01: moved incomplete — 1 file(s) not in main's store" in r.output


def test_a_track_is_named_alike_here_and_as_another_root_describes_it():
    """A move's notes name a track from another root's description by the
    one rule a track here is named by."""
    from types import SimpleNamespace

    from mmw.site.timeline import track_suite
    for suite, codename, name in (("stable", "bookworm", "d.org/debian/dists/stable"),
                                  (None, "sid", "d.org/debian/dists/sid"), (None, None, "d.org/flat/x")):
        here = SimpleNamespace(suite=suite, codename=codename, name=name)
        assert track_suite({"name": name, "suite": suite, "codename": codename}) == track_suite(here)
    assert track_suite({"name": "d.org/debian/dists/sid"}) == "sid"         # an older mmw's: no suite fields
