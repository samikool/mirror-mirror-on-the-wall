"""What follows an import that has committed: placeholder points named by
their real Release (a clash said, the stub merge branches, an error a
warning), pending Release checks batched, and the lines they say."""
from dataclasses import replace

import pytest
from site_apt_rows import Repo

from mmw.site import timeline
from mmw.site.db import SiteDB
from mmw.site.timeline import UNCHECKED, check_pending_releases, import_points, import_rows, upgrade_placeholders
from mmw.site.tracks import PointDraft

from test_site_inrelease_only import (  # noqa: F401
    BASE, REPO, STAMP, TRACK, _add, _inrelease, _placeholder_drafts, _repo, _sizes, _unchecked_draft, site)


def _clashing_pair(repo: Repo):
    """(placeholder draft, real draft): the same Release, but the real
    point holds another `b_1.deb` than the placeholder."""
    (blind,) = _placeholder_drafts(repo)
    (real,) = [replace(d, files={**d.files, f"{BASE}/pool/main/b/b_1.deb": "f" * 64}) for d in
               [_unchecked_draft(repo)]]
    return blind, real


def test_a_clash_merging_a_placeholder_is_said(site):  # noqa: F811
    home, store = site
    repo = _repo()
    blind, real = _clashing_pair(repo)
    sizes = {**_sizes(repo), "f" * 64: 1}
    with SiteDB(home) as db:
        import_points(db, store, REPO, "Debian", [BASE], [(real, STAMP, None)], sizes, set())
        import_points(db, store, REPO, "Debian", [BASE], [(blind, "20261102T000000Z", None)], sizes, set())
        _add(store, _inrelease(repo)[1])
        said: list[str] = []
        assert upgrade_placeholders(db, store, REPO, said) == 1
        (line,) = said
        assert "Debian bookworm 2026-11-01" in line and f"{BASE}/pool/main/b/b_1.deb" in line
        assert "kept this mirror's copy" in line


def test_a_clash_reaches_an_imports_lines(site):  # noqa: F811
    home, store = site
    repo = _repo()
    blind, real = _clashing_pair(repo)
    sizes = {**_sizes(repo), "f" * 64: 1}
    with SiteDB(home) as db:
        import_points(db, store, REPO, "Debian", [BASE], [(real, STAMP, None)], sizes, set())
        import_points(db, store, REPO, "Debian", [BASE], [(blind, "20261102T000000Z", None)], sizes, set())
        _add(store, _inrelease(repo)[1])
        said: list[str] = []
        # the next import to this repository names the placeholder, and says the clash
        import_points(db, store, REPO, "Debian", [BASE], [(real, STAMP, None)], sizes, set(), said)
        assert any("kept this mirror's copy" in line for line in said)


def _stub_pair(tmp_path, *, point_held: bool, into_held: bool):
    sizes = {"c1": 1, "c2": 2, "c3": 3}
    db = SiteDB(tmp_path)
    t = db.ensure_track("R", TRACK, {"Suite": "bookworm"})
    into, _ = db.import_point(t, PointDraft(TRACK, "release:r", STAMP, {}, {f"{TRACK}/InRelease": "c1"}),
                              sizes, "20261103T000000Z", None)
    p, _ = db.import_point(t, PointDraft(TRACK, "release:inrelease-c1", STAMP, {},
                                         {f"{TRACK}/InRelease": "c1", f"{BASE}/pool/b.deb": "c2"}),
                           sizes, "20261102T000000Z", None)
    for pid, held in ((into, into_held), (p, point_held)):
        if not held:
            db.stub_point(pid)
    return db, into, p


@pytest.mark.parametrize("point_held,into_held,files,held", [
    (False, True, {f"{TRACK}/InRelease"}, True),                           # a stub into a held point: takes nothing
    (False, False, {f"{TRACK}/InRelease", f"{BASE}/pool/b.deb"}, False),  # two stubs stay one stub
    (True, False, {f"{TRACK}/InRelease", f"{BASE}/pool/b.deb"}, True),     # a held point refills the stub
])
def test_stub_merge_branches(tmp_path, point_held, into_held, files, held):
    db, into, p = _stub_pair(tmp_path, point_held=point_held, into_held=into_held)
    with db:
        assert db.reident_point(p, "release:r") == into
        assert set(db.point_files(into)) == files
        assert db.point(into).held is held
        assert db.point(p) is None


def test_a_failing_followup_is_a_warning_not_a_failed_import(site, monkeypatch):  # noqa: F811
    home, store = site
    repo = _repo()
    (blind,) = _placeholder_drafts(repo)

    def boom(*a, **k):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(timeline, "upgrade_placeholders", boom)
    with SiteDB(home) as db:
        said: list[str] = []
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(blind, STAMP, None)], _sizes(repo), set(), said)
        assert o.point is not None and db.point(o.point) is not None
        (line,) = said
        assert "could not finish checking" in line and "disk gone" in line


def test_a_failing_check_after_import_rows_is_a_warning(site, monkeypatch):  # noqa: F811
    home, store = site
    repo = _repo()

    def boom(*a, **k):
        raise RuntimeError("meta locked")
    monkeypatch.setattr(timeline, "check_pending_releases", boom)
    with SiteDB(home) as db:
        said: list[str] = []
        outcomes = import_rows(db, store, REPO, "Debian", [BASE], repo.rows, _sizes(repo), STAMP, None, set(),
                               said=said)
        assert outcomes and db.points(db.tracks(REPO)[0].id, stubs=True)
        assert any("meta locked" in line for line in said)


def test_pending_checks_clear_in_one_commit(site):  # noqa: F811
    home, store = site
    repo = _repo()
    with SiteDB(home) as db:
        (o,) = import_points(db, store, REPO, "Debian", [BASE], [(_unchecked_draft(repo), STAMP, None)],
                             _sizes(repo), set())
        db.set_meta(f"{UNCHECKED}9999:release:gone", "1")           # another track's, not this repo's
        _add(store, _inrelease(repo)[1])
        commits = []
        real = db._conn

        class Spy:
            def __getattr__(self, name):
                return getattr(real, name)

            def commit(self):
                commits.append(1)
                real.commit()

        db._conn = Spy()
        try:
            assert check_pending_releases(db, store, REPO) == []
        finally:
            db._conn = real
        assert len(commits) == 1
        assert list(db.metas(UNCHECKED)) == [f"{UNCHECKED}9999:release:gone"]
        assert o.point
