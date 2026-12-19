"""What a far side sends another network: per target, the points it hasn't
sent there (or since a date, or all), and only the files those need."""
import io

import pytest
from site_apt_rows import Repo

from mmw.site import home as H
from mmw.site.db import SiteDB
from mmw.site.export import iter_root_export_plan
from mmw.site.roots import Roots
from mmw.site.timeline import import_rows

KEY = "https://ex.org/debian/"


def _day(db, store, day: int, *, skip_blob: str | None = None):
    """bookworm on `day`: p1.deb … p{day}.deb (each day adds one)."""
    r = Repo()
    pkgs = [r.deb(f"pool/p{i}.deb") for i in range(1, day + 1)]
    r.suite("bookworm", f"0{day} Nov 2026 00:00:00 UTC", pkgs)
    for cs, data in r.blobs.items():
        if not (skip_blob and r.rows.get(skip_blob) == cs):
            store.add_stream(io.BytesIO(data), expect=cs)
    import_rows(db, store, KEY, "debian", [r.base], r.rows, {c: len(b) for c, b in r.blobs.items()},
                f"2026110{day}T120000Z", None, set())
    return r


@pytest.fixture
def site(tmp_path):
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    roots = Roots(H.load_site(home))
    store = roots.store(roots.primary)
    with SiteDB(home) as db:
        for d in (1, 2, 3):
            _day(db, store, d)
        db.set_meta("timeline", "1")
    return home, store


def plan(home, target, *, mode="new", since=None, repos=None):
    """(each repository's part, checksum → size of what goes) — the plan
    the export writes from, as it streams it."""
    parts = list(iter_root_export_plan(home, target, repos=repos, mode=mode, since=since))
    return ([p["repo"] for p in parts if "repo" in p],
            {c: size for p in parts if "send" in p for c, size in p["send"].items()})


def repos_planned(home, target, **kw):
    return plan(home, target, **kw)[0]


def _dates(repos):
    return [pt["date"][:8] for rx in repos for pt in rx["points"]]


def test_new_skips_what_the_ledger_has(site):
    home, _store = site
    first = repos_planned(home, "elm")
    assert sorted(_dates(first)) == ["20261101", "20261102", "20261103"]
    with SiteDB(home) as db:
        db.record_export("elm", [(KEY, pt["ident"]) for rx in first for pt in rx["points"]
                                 if pt["date"] < "20261103"], "20261115T000000Z")
        assert db.export_targets() == ["elm"]
    assert _dates(repos_planned(home, "elm")) == ["20261103"]
    assert sorted(_dates(repos_planned(home, "pine"))) == ["20261101", "20261102", "20261103"]   # per target


def test_new_blobs_skip_files_already_sent(site):
    home, _store = site
    first = repos_planned(home, "elm")
    with SiteDB(home) as db:
        db.record_export("elm", [(KEY, pt["ident"]) for rx in first for pt in rx["points"]
                                 if pt["date"] < "20261103"], "20261115T000000Z")
    again, blobs = plan(home, "elm")
    files = again[0]["points"][0]["files"]
    p1 = files["ex.org/debian/pool/p1.deb"]
    p3deb = files["ex.org/debian/pool/p3.deb"]
    assert p1 not in blobs and p3deb in blobs                       # p1.deb went with day 1
    assert plan(home, "elm", mode="all")[1][p1] > 0


def test_since_and_all(site):
    home, _store = site
    assert _dates(repos_planned(home, "elm", mode="since", since="2026-11-02")) == ["20261103"]
    assert len(_dates(repos_planned(home, "elm", mode="all"))) == 3


def test_incomplete_and_stub_points_are_skipped_and_said(site):
    home, store = site
    with SiteDB(home) as db:
        _day(db, store, 4, skip_blob="ex.org/debian/pool/p4.deb")    # its new package never arrived
        (t,) = db.tracks(KEY)
        oldest = db.points(t.id)[-1]
        db.stub_point(oldest.id)
    (rx,) = repos_planned(home, "elm", mode="all")
    assert sorted(_dates([rx])) == ["20261102", "20261103"]
    assert any("2026-11-04" in s and "incomplete" in s for s in rx["skipped"])
    assert any("2026-11-01" in s and "deleted" in s for s in rx["skipped"])


def test_repos_filter_by_label(site):
    home, _store = site
    assert len(repos_planned(home, "elm", repos=["debian"], mode="all")) == 1
    assert repos_planned(home, "elm", repos=["nothing-here"], mode="all") == []


def test_nothing_to_send_says_what_was_skipped(tmp_path):
    """Its only point incomplete here: the refusal says so, not just "nothing new"."""
    from mmw.site.export import export_bundle
    from mmw.site.mset import open_set
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    roots = Roots(H.load_site(home))
    with SiteDB(home) as db:
        _day(db, roots.store(roots.primary), 1, skip_blob="ex.org/debian/pool/p1.deb")
        db.set_meta("timeline", "1")
    with pytest.raises(ValueError, match="nothing new for elm; skipped") as e:
        export_bundle(open_set([str(tmp_path / "srv")]), "elm", str(tmp_path / "1.tar"))
    assert "incomplete" in str(e.value) and not (tmp_path / "1.tar").exists()


def test_a_file_lost_since_import_is_skipped_not_a_crash(site, tmp_path):
    from mmw.site.export import export_bundle
    from mmw.site.mset import open_set
    home, store = site
    with SiteDB(home) as db:
        (t,) = db.tracks(KEY)
        newest = db.points(t.id)[0]
        lost = db.point_files(newest.id)["ex.org/debian/pool/p3.deb"]
    store.path(lost).unlink()                                   # gone from the disk since
    r = export_bundle(open_set([str(tmp_path / "srv")]), "elm", str(tmp_path / "1.tar"))
    assert any("2026-11-03" in s and "incomplete" in s for s in r.skipped) and (tmp_path / "1.tar").exists()
