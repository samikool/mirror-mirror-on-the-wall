"""A point made while its mirror's only InRelease could not be read is named
by a placeholder (`release:inrelease-<checksum>`): another far side accepts
it, stores it under the real ident when it can read the blob, and a stored
placeholder becomes the real point once its blob arrives."""
import io

import pytest
from site_apt_rows import Repo

from mmw.site.db import SiteDB
from mmw.site.home import init_root, load_site
from mmw.site.roots import Roots
from mmw.site.timeline import import_points, upgrade_placeholders
from mmw.site.tracks import placeholder_blob, release_ident, split_tracks

BASE = "ex.org/debian"
REPO = "debian"
TRACK = f"{BASE}/dists/bookworm"
STAMP = "20261101T000000Z"


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    home = init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    roots = Roots(load_site(home))
    return home, roots.store(roots.primary)


def _repo() -> Repo:
    repo = Repo(BASE)
    repo.deb("pool/main/a/a_1.deb")
    repo.deb("pool/main/b/b_1.deb")
    repo.suite("bookworm", "01 Nov 2026 00:00:00 UTC", ["pool/main/a/a_1.deb", "pool/main/b/b_1.deb"],
               release=False)
    return repo


def _inrelease(repo: Repo) -> tuple[str, bytes]:
    cs = repo.rows[f"{TRACK}/InRelease"]
    return cs, repo.blobs[cs]


def _placeholder_drafts(repo: Repo, rows=None):
    """Drafts made where the InRelease blob could not be read."""
    rows = rows if rows is not None else repo.rows
    blind = f"{TRACK}/InRelease"
    read = lambda p: None if p == blind else repo.read(p)         # noqa: E731
    drafts = [d for d in split_tracks(rows, [BASE], read, STAMP) if d.track == TRACK]
    assert placeholder_blob(drafts[0].ident) == rows[blind]
    return drafts


def _sizes(repo: Repo) -> dict[str, int]:
    return {c: len(b) for c, b in repo.blobs.items()}


def _add(store, data: bytes) -> None:
    store.add_stream(io.BytesIO(data))


def test_placeholder_point_is_accepted_on_the_other_side(site):
    home, store = site
    repo = _repo()
    _add(store, _inrelease(repo)[1])
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(d, STAMP, None) for d in _placeholder_drafts(repo)],
                             _sizes(repo), set())
    assert o.status != "conflict"


def test_placeholder_is_stored_under_the_real_ident_when_readable(site):
    home, store = site
    repo = _repo()
    _, blob = _inrelease(repo)
    _add(store, blob)
    with SiteDB(home) as db:
        import_points(db, store, REPO, "Debian", [BASE], [(d, STAMP, None) for d in _placeholder_drafts(repo)],
                      _sizes(repo), set())
        (track,) = [t for t in db.tracks(REPO) if t.name == TRACK]
        assert db.points(track.id)[0].ident == release_ident(None, blob)


def test_placeholder_joins_the_real_point_once_readable(site):
    home, store = site
    repo = _repo()
    _, blob = _inrelease(repo)
    b_deb = f"{BASE}/pool/main/b/b_1.deb"
    narrow = {p: c for p, c in repo.rows.items() if p != b_deb}
    real = [d for d in split_tracks(narrow, [BASE], repo.read, STAMP) if d.track == TRACK]
    assert real[0].ident == release_ident(None, blob)
    with SiteDB(home) as db:
        (p,) = import_points(db, store, REPO, "Debian", [BASE], [(d, STAMP, None) for d in real],
                             _sizes(repo), set())
        (q,) = import_points(db, store, REPO, "Debian", [BASE],
                             [(d, "20261102T000000Z", None) for d in _placeholder_drafts(repo)], _sizes(repo), set())
        (track,) = [t for t in db.tracks(REPO) if t.name == TRACK]
        assert len(db.points(track.id)) == 2 and q.point != p.point
        _add(store, blob)
        assert upgrade_placeholders(db, store, REPO) == 1
        (only,) = db.points(track.id)
        assert only.id == p.point and only.ident == release_ident(None, blob)
        assert only.stamp == STAMP
        assert b_deb in db.point_files(only.id)
        assert db.point(q.point) is None


def test_unreadable_and_absent_stays_a_placeholder(site):
    home, store = site
    repo = _repo()
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(d, STAMP, None) for d in _placeholder_drafts(repo)],
                             _sizes(repo), set())
        assert o.status == "incomplete"
        assert placeholder_blob(db.point(o.point).ident) == _inrelease(repo)[0]


def test_reident_moves_marks_pins_and_states(tmp_path):
    from mmw.site.tracks import PointDraft
    sizes = {"c1": 1, "c2": 2, "c3": 3}
    with SiteDB(tmp_path) as db:
        t = db.ensure_track("R", TRACK, {"Suite": "bookworm"})
        lone, _ = db.import_point(t, PointDraft(TRACK, "release:inrelease-x", STAMP, {},
                                                {f"{TRACK}/InRelease": "x1"}), {"x1": 1}, STAMP, None)
        db.set_meta(f"unverified:{t}:release:inrelease-x", "unchecked")
        assert db.reident_point(lone, "release:x") == lone
        assert db.point(lone).ident == "release:x"
        assert db.metas("unverified:") == {f"unverified:{t}:release:x": "unchecked"}

        p, _ = db.import_point(t, PointDraft(TRACK, "release:r", STAMP, {}, {f"{TRACK}/InRelease": "c1"}),
                               sizes, "20261103T000000Z", None)
        q, _ = db.import_point(t, PointDraft(TRACK, "release:inrelease-c1", STAMP, {},
                                             {f"{TRACK}/InRelease": "c1", f"{BASE}/pool/b.deb": "c2"}),
                               sizes, "20261102T000000Z", "named")
        db.mark_unmatched(db.point(q), {f"{BASE}/pool/b.deb": "c3"})
        db.set_pin(t, q)
        vid = db.add_state("R", "deb", [BASE], [q], "dg", "s", None, [])
        assert db.reident_point(q, "release:r") == p
        merged = db.point(p)
        assert merged.stamp == "20261102T000000Z" and merged.snap_label == "named"
        assert db.point_files(p) == {f"{TRACK}/InRelease": "c1", f"{BASE}/pool/b.deb": "c2"}
        assert db.unmatched(merged) == {f"{BASE}/pool/b.deb": "c3"}
        assert db.metas(f"unmatched:{t}:release:inrelease-") == {}
        assert db.track(t).pinned == p and db.state_points(vid) == [p]
        assert db.point(q) is None


def _dated_repo() -> Repo:
    repo = Repo(BASE)
    repo.deb("pool/main/a/a_1.deb")
    repo.suite("bookworm", "Sat, 24 Oct 2026 08:00:00 UTC", ["pool/main/a/a_1.deb"], release=False)
    return repo


LATE = "20261130T000000Z"            # when it arrived: well after the Release's Date:
DATED = "20261024T080000Z"


def test_placeholder_named_at_import_takes_the_release_date(site):
    home, store = site
    repo = _dated_repo()
    _add(store, _inrelease(repo)[1])
    blind = f"{TRACK}/InRelease"
    (d,) = [d for d in split_tracks(repo.rows, [BASE], lambda p: None if p == blind else repo.read(p), LATE)
            if d.track == TRACK]
    assert d.date == LATE and not d.fields
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(d, LATE, None)], _sizes(repo), set())
        assert db.point(o.point).date == DATED and o.date == DATED
        assert o.suite == "bookworm"
        (track,) = [t for t in db.tracks(REPO) if t.name == TRACK]
        assert track.suite == "bookworm" and track.codename == "bookworm"


def test_placeholder_upgraded_later_takes_the_release_date(site):
    home, store = site
    repo = _dated_repo()
    blind = f"{TRACK}/InRelease"
    (d,) = [d for d in split_tracks(repo.rows, [BASE], lambda p: None if p == blind else repo.read(p), LATE)
            if d.track == TRACK]
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(d, LATE, None)], _sizes(repo), set())
        assert db.point(o.point).date == LATE
        _add(store, _inrelease(repo)[1])
        assert upgrade_placeholders(db, store, REPO) == 1
        p = db.point(o.point)
        assert p.ident == release_ident(None, _inrelease(repo)[1]) and p.date == DATED
        (track,) = [t for t in db.tracks(REPO) if t.name == TRACK]
        assert track.suite == "bookworm"


def test_placeholder_without_a_release_date_keeps_its_date(site):
    home, store = site
    repo = Repo(BASE)
    repo.suite("bookworm", None, [], release=False)
    blind = f"{TRACK}/InRelease"
    (d,) = [d for d in split_tracks(repo.rows, [BASE], lambda p: None if p == blind else repo.read(p), LATE)
            if d.track == TRACK]
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(d, LATE, None)], _sizes(repo), set())
        _add(store, _inrelease(repo)[1])
        assert upgrade_placeholders(db, store, REPO) == 1
        assert db.point(o.point).date == LATE


def _unchecked_draft(repo: Repo, ident: str | None = None):
    """A point whose ident is the real Release's, its InRelease not in the store."""
    (d,) = [d for d in split_tracks(repo.rows, [BASE], repo.read, STAMP) if d.track == TRACK]
    return d if ident is None else d.__class__(d.track, ident, d.date, d.fields, d.files)


def test_unverifiable_point_is_checked_when_its_inrelease_arrives(site):
    from mmw.site.timeline import UNCHECKED, check_pending_releases
    home, store = site
    repo = _repo()
    _, blob = _inrelease(repo)
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(_unchecked_draft(repo), STAMP, None)],
                             _sizes(repo), set())
        point = db.point(o.point)
        assert list(db.metas(UNCHECKED)) == [f"{UNCHECKED}{point.track}:{point.ident}"]
        assert check_pending_releases(db, store, REPO) == []         # still not here
        assert len(db.metas(UNCHECKED)) == 1
        _add(store, blob)
        assert check_pending_releases(db, store, REPO) == []
        assert db.metas(UNCHECKED) == {} and db.unmatched(point) == {}


def test_a_wrong_inrelease_arriving_marks_the_point(site):
    from mmw.site.timeline import UNCHECKED, check_pending_releases
    home, store = site
    repo = _repo()
    other = _dated_repo()
    other_ident = release_ident(None, _inrelease(other)[1])
    assert other_ident != release_ident(None, _inrelease(repo)[1])
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE],
                             [(_unchecked_draft(repo, other_ident), STAMP, None)], _sizes(repo), set())
        assert o.status != "conflict" and len(db.metas(UNCHECKED)) == 1
        _add(store, _inrelease(repo)[1])
        (line,) = check_pending_releases(db, store, REPO)
        assert "Debian bookworm 2026-11-01" in line
        assert "its Release isn't the one it was recorded with — marked" in line
        assert "mmw site delete" in line and "verify --points" not in line
        assert db.metas(UNCHECKED) == {}
        assert db.unmatched(db.point(o.point)) == {f"{TRACK}/InRelease": other_ident}


def _wrong_inrelease_point(site):
    """A point recorded as `other`'s Release whose stored InRelease is `repo`'s,
    found out when that InRelease arrived: (db args, point id, the good draft)."""
    home, store = site
    repo, other = _repo(), _dated_repo()
    other_ident = release_ident(None, _inrelease(other)[1])
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE],
                             [(_unchecked_draft(repo, other_ident), STAMP, None)], _sizes(repo), set())
        from mmw.site.timeline import check_pending_releases
        _add(store, _inrelease(repo)[1])
        (line,) = check_pending_releases(db, store, REPO)
    (good,) = [d for d in split_tracks(other.rows, [BASE], other.read, STAMP) if d.track == TRACK]
    return o.point, line, good, other


def test_a_wrong_inrelease_mark_says_to_delete_and_bring_the_point_again(site):
    from mmw.site import ops
    home, _store = site
    _pid, line, _good, _other = _wrong_inrelease_point(site)
    assert "recorded Release and its InRelease disagree" in line
    assert "mmw site delete" in line and "a clean copy" not in line
    said = ops.marks(home, REPO)
    assert any("Release and its InRelease disagree: bookworm 2026-11-01" in m and "mmw site delete" in m
               for m in said)
    assert not any("clean copy" in m for m in said)


def test_deleting_the_wrong_inrelease_point_and_bringing_it_again_clears_the_mark(site):
    from mmw.site import ops
    home, store = site
    pid, _line, good, other = _wrong_inrelease_point(site)
    ops.delete_point(home, REPO, "2026-11-01", force=True)
    for blob in other.blobs.values():          # the bundle brings them
        _add(store, blob)
    with SiteDB(home) as db:

        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(good, STAMP, None)], _sizes(other), set())
        point = db.point(o.point)
        assert o.point == pid and db.unmatched(point) == {}
        assert db.point_files(pid)[f"{TRACK}/InRelease"] == good.files[f"{TRACK}/InRelease"]
    assert ops.marks(home, REPO) == []


def test_pending_mark_moves_with_a_renamed_point(tmp_path):
    from mmw.site.tracks import PointDraft
    with SiteDB(tmp_path) as db:
        t = db.ensure_track("R", TRACK, {"Suite": "bookworm"})
        p, _ = db.import_point(t, PointDraft(TRACK, "release:a", STAMP, {}, {f"{TRACK}/InRelease": "x1"}),
                               {"x1": 1}, STAMP, None)
        db.set_meta(f"release-unchecked:{t}:release:a", "1")
        db.reident_point(p, "release:b")
        assert list(db.metas("release-unchecked:")) == [f"release-unchecked:{t}:release:b"]



def test_a_merged_point_leaves_no_changes_cache_naming_it(tmp_path):
    """Point ids are reused, so a stale `changes:` text must not outlive the
    point it described."""
    from mmw.site.tracks import PointDraft
    sizes = {"c1": 1, "c2": 2}
    with SiteDB(tmp_path) as db:
        t = db.ensure_track("R", TRACK, {"Suite": "bookworm"})
        p, _ = db.import_point(t, PointDraft(TRACK, "release:r", STAMP, {}, {f"{TRACK}/InRelease": "c1"}),
                               sizes, "20261103T000000Z", None)
        q, _ = db.import_point(t, PointDraft(TRACK, "release:inrelease-c1", STAMP, {},
                                             {f"{TRACK}/InRelease": "c1", f"{BASE}/pool/b.deb": "c2"}),
                               sizes, "20261102T000000Z", None)
        r, _ = db.import_point(t, PointDraft(TRACK, "release:s", STAMP, {}, {f"{TRACK}/InRelease": "c2"}),
                               sizes, "20261104T000000Z", None)
        for key in (f"changes:{q}:{r}", f"changes:{p}:{q}", f"changes:{p}:{r}"):
            db.set_meta(key, "[]")
        assert db.reident_point(q, "release:r") == p
        assert db.point(q) is None
        assert set(db.metas("changes:")) == {f"changes:{p}:{r}"}
