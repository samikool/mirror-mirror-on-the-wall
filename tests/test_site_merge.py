"""`mmw site merge OLDER NEWER`: one archive held here under two URLs becomes
one repository — the older one's points join the newer one's history (an
identical Release kept once), the newer one serves, and the older one's
paths stop being served."""
import asyncio

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.site.db import SiteDB
from test_repository_identity import _apply, bundle, release_tree, site  # noqa: F401

OLD, OLD_BASE = "http://old.deb.debian.org/debian", "old.deb.debian.org/debian"
NEW, NEW_BASE = "https://deb.debian.org/debian", "deb.debian.org/debian"


@pytest.fixture
def two(site, tmp_path):  # noqa: F811
    home, root = site
    for n, (key, label, base, day) in enumerate([(OLD, "old", OLD_BASE, 1), (NEW, "new", NEW_BASE, 5),
                                                 (OLD, "old", OLD_BASE, 3), (NEW, "new", NEW_BASE, 3)]):
        _apply(root, bundle(tmp_path / f"b{n}.tar", "oak", {key: (label, base, [release_tree(day, base=base)])},
                            created=f"2026111{n}T000000Z"))
    with SiteDB(home) as db:
        assert {st.repo for st in db.repo_states()} == {OLD, NEW}
    return home, root


def _days(home, repo):
    with SiteDB(home) as db:
        st = db.repo_state(repo)
        if st is None:
            return None
        return sorted(p.date[:8] for t in db.tracks(repo) if t.name for p in db.points(t.id, stubs=True))


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *args])


def test_site_merge_moves_points_and_serves(two):
    from mmw.site.merge import merge_site_repositories
    home, root = two
    result = merge_site_repositories(home, "old", "new")
    assert (result.moved, result.same) == (1, 1)
    assert _days(home, OLD) is None
    assert _days(home, NEW) == ["20261101", "20261103", "20261105"]
    assert (root / NEW_BASE / "pool/main/h/hello/hello_5_amd64.deb").exists()
    assert not (root / OLD_BASE / "dists/bookworm/Release").exists()


def test_site_merge_dry_run(two):
    home, root = two
    r = run("merge", "old", "new", "--root", str(root), "--dry-run")
    assert r.exit_code == 0, r.output
    assert "2 point(s)" in r.output and "identical Release" in r.output
    assert _days(home, OLD) == ["20261101", "20261103"]
    assert (root / OLD_BASE / "dists/bookworm/Release").exists()


def test_site_merge_twice(two):
    home, root = two
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 0, r.output
    r = run("merge", OLD, NEW, "--root", str(root), "--yes")
    assert r.exit_code == 0, r.output
    assert "already one repository" in r.output


def test_site_merge_refuses_unrelated(site, tmp_path):  # noqa: F811
    home, root = site
    _apply(root, bundle(tmp_path / "a.tar", "oak", {OLD: ("old", OLD_BASE, [release_tree(1, base=OLD_BASE)])}))
    _apply(root, bundle(tmp_path / "b.tar", "oak", {NEW: ("new", NEW_BASE, [release_tree(5, base=NEW_BASE,
                                                                                         suite="trixie")])},
                        created="20261116T000000Z"))
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 1 and "nothing shows they are one repository" in r.output
    assert _days(home, OLD) == ["20261101"]


def test_site_tui_merge_action(two):
    from mmw.site.mset import open_set
    from mmw.tui.pick import PickPage
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import settle, until
    home, root = two

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._states)
            page = app.screen
            while page.selected_repo() != OLD:
                await pilot.press("down")
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, PickPage)
                        and app.screen.query("#pick-list") and app.screen.query("#btn-done"))
            app.screen.query_one("#pick-list").select(f"new ({NEW})")
            # Pressed, not clicked: a click lands by position, and a button
            # that is mounted but not laid out yet has none.
            app.screen.query_one("#btn-done").press()
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm"))
            app.screen.query_one("#confirm").press()
            await until(pilot, lambda: _days(home, OLD) is None)
            await settle(pilot)
    asyncio.run(go())
    assert _days(home, NEW) == ["20261101", "20261103", "20261105"]


def test_site_merge_refuses_a_path_that_differs_inside_one_release(two):
    from mmw.site.merge import merge_site_repositories
    home, root = two
    with SiteDB(home) as db:
        t = next(t for t in db.tracks(OLD) if t.name)
        pid = next(p.id for p in db.points(t.id) if p.date[:8] == "20261103")
        bad = db._blob_id("e" * 64, 1)
        db._conn.execute("UPDATE point_files SET blob = ? WHERE point = ? AND path = "
                         "(SELECT id FROM paths WHERE path = ?)",
                         (bad, pid, f"{OLD_BASE}/dists/bookworm/main/binary-amd64/Packages.gz"))
        db.commit()
    with pytest.raises(ValueError, match="differs between"):
        merge_site_repositories(home, "old", "new")
    assert _days(home, OLD) == ["20261101", "20261103"]
    assert _days(home, NEW) == ["20261103", "20261105"]


def test_site_merge_names_a_placeholder_its_inrelease_can_now_settle(two):
    """The merge runs the follow-ups on the repository that keeps the
    points: a placeholder whose InRelease is in the store is named."""
    import hashlib
    import io

    from mmw.site.home import load_site
    from mmw.site.merge import merge_site_repositories
    from mmw.site.roots import Roots
    from mmw.site.tracks import PLACEHOLDER_PREFIX, PointDraft, release_ident
    home, _root = two
    data = b"Origin: Debian\nSuite: stable\nCodename: bookworm\nDate: 02 Nov 2026 00:00:00 UTC\n"
    cs = hashlib.sha256(data).hexdigest()
    roots = Roots(load_site(home))
    roots.store(roots.primary).add_stream(io.BytesIO(data))
    track = f"{OLD_BASE}/dists/bookworm"
    with SiteDB(home) as db:
        (t,) = [t for t in db.tracks(OLD) if t.name == track]
        db.import_point(t.id, PointDraft(track, PLACEHOLDER_PREFIX + cs, "20261102T000000Z", {},
                                         {f"{track}/InRelease": cs}), {cs: len(data)}, "20261102T000000Z", None)
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        idents = {p.ident for t in db.tracks(NEW) if t.name for p in db.points(t.id, stubs=True)}
    assert release_ident(None, data) in idents
    assert not any(i.startswith(PLACEHOLDER_PREFIX) for i in idents)


def test_site_merge_stays_done_when_its_follow_up_fails(two, monkeypatch):
    from mmw.site import timeline
    from mmw.site.merge import merge_site_repositories

    def boom(*a, **k):
        raise RuntimeError("store unreadable")
    monkeypatch.setattr(timeline, "upgrade_placeholders", boom)
    home, _root = two
    result = merge_site_repositories(home, "old", "new")
    assert any("new: could not finish checking its Releases" in ln and "store unreadable" in ln
               for ln in result.lines), result.lines
    assert _days(home, OLD) is None
    assert _days(home, NEW) == ["20261101", "20261103", "20261105"]


def test_site_merge_keeps_each_points_marks(two):
    """A point's marks are keyed by its track: the merge re-keys them to the
    track the point joins (its unmatched paths re-prefixed), so they are not
    forgotten with older's tracks."""
    from mmw.site.adopt import unverified_key
    from mmw.site.merge import merge_site_repositories
    from mmw.site.timeline import UNCHECKED
    home, _root = two
    deb = "pool/main/h/hello/hello_1_amd64.deb"
    with SiteDB(home) as db:
        t = next(t for t in db.tracks(OLD) if t.name)
        old = next(p for p in db.points(t.id, stubs=True) if p.date[:8] == "20261101")
        db.set_meta(unverified_key(old), "1")
        db.set_meta(f"{UNCHECKED}{old.track}:{old.ident}", "1")
        db.set_meta(db.unmatched_key(old), '{"%s/%s": "%s"}' % (OLD_BASE, deb, "f" * 64))
        ident = old.ident
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        t = next(t for t in db.tracks(NEW) if t.name)
        new = next(p for p in db.points(t.id, stubs=True) if p.ident == ident)
        assert db.get_meta(unverified_key(new)) == "1"
        assert db.unmatched(new) == {f"{NEW_BASE}/{deb}": "f" * 64}
        assert not db.metas("unmatched:").keys() - {db.unmatched_key(new)}
        assert set(db.metas("unverified:")) == {unverified_key(new)}


def test_site_merge_marks_a_pending_release_its_inrelease_contradicts(two):
    """A point of older whose Release could not be checked yet is checked
    by the merge's follow-up once it joins newer: an InRelease naming
    another Release marks the point."""
    import hashlib
    import io

    from mmw.site.home import load_site
    from mmw.site.merge import merge_site_repositories
    from mmw.site.roots import Roots
    from mmw.site.timeline import UNCHECKED
    from mmw.site.tracks import PointDraft, release_ident
    home, _root = two
    data = b"Origin: Debian\nSuite: stable\nCodename: bookworm\nDate: 02 Nov 2026 00:00:00 UTC\n"
    other = data.replace(b"02 Nov", b"04 Nov")
    cs = hashlib.sha256(data).hexdigest()
    roots = Roots(load_site(home))
    roots.store(roots.primary).add_stream(io.BytesIO(data))
    track = f"{OLD_BASE}/dists/bookworm"
    ident = release_ident(None, other)
    with SiteDB(home) as db:
        (t,) = [t for t in db.tracks(OLD) if t.name == track]
        pid, _ = db.import_point(t.id, PointDraft(track, ident, "20261102T000000Z", {},
                                                  {f"{track}/InRelease": cs}),
                                 {cs: len(data)}, "20261102T000000Z", None)
        db.set_meta(f"{UNCHECKED}{t.id}:{ident}", "1")
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        new = next(p for t in db.tracks(NEW) if t.name for p in db.points(t.id, stubs=True) if p.ident == ident)
        assert db.unmatched(new) == {f"{NEW_BASE}/dists/bookworm/InRelease": ident}
        assert not db.metas(UNCHECKED)


def test_site_merge_keeps_newers_verdict_on_a_release_it_held_already(two):
    """Day 3 is in both: newer's point keeps its own word on its signature
    and its Release — older's "unverified" and "unchecked" don't overwrite
    it — but a bad signature older found is carried, and differing paths
    are a union."""
    from mmw.site.adopt import unverified_key
    from mmw.site.merge import merge_site_repositories
    from mmw.site.timeline import UNCHECKED
    home, _root = two
    with SiteDB(home) as db:
        old = next(p for t in db.tracks(OLD) if t.name for p in db.points(t.id, stubs=True)
                   if p.date[:8] == "20261103")
        new = next(p for t in db.tracks(NEW) if t.name for p in db.points(t.id, stubs=True)
                   if p.date[:8] == "20261103")
        db.set_meta(unverified_key(old), "1")
        db.set_meta(f"{UNCHECKED}{old.track}:{old.ident}", "1")
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        assert db.get_meta(unverified_key(new)) is None
        assert db.get_meta(f"{UNCHECKED}{new.track}:{new.ident}") is None


def test_site_merge_carries_a_bad_signature_onto_a_release_newer_held(two):
    from mmw.site.adopt import unverified_key
    from mmw.site.merge import merge_site_repositories
    home, _root = two
    with SiteDB(home) as db:
        old = next(p for t in db.tracks(OLD) if t.name for p in db.points(t.id, stubs=True)
                   if p.date[:8] == "20261103")
        new = next(p for t in db.tracks(NEW) if t.name for p in db.points(t.id, stubs=True)
                   if p.date[:8] == "20261103")
        db.set_meta(unverified_key(old), "bad: no public key")
        db.set_meta(unverified_key(new), "1")
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        assert db.get_meta(unverified_key(new)) == "bad: no public key"


def test_a_merge_refused_part_way_leaves_both_repositories_as_they_were(site, tmp_path):  # noqa: F811
    """Older's newest point joins newer (a deleted one: its stub), then a
    later point differs inside one Release: nothing of the merge stays."""
    from mmw.site.adopt import unverified_key
    from mmw.site.merge import merge_site_repositories
    home, root = site
    for n, (key, label, base, day) in enumerate([(OLD, "old", OLD_BASE, 1), (NEW, "new", NEW_BASE, 5),
                                                 (OLD, "old", OLD_BASE, 3), (NEW, "new", NEW_BASE, 1)]):
        _apply(root, bundle(tmp_path / f"b{n}.tar", "oak", {key: (label, base, [release_tree(day, base=base)])},
                            created=f"2026111{n}T000000Z"))
    with SiteDB(home) as db:
        t = next(t for t in db.tracks(OLD) if t.name)
        third = next(p for p in db.points(t.id) if p.date[:8] == "20261103")
        db.stub_point(third.id)                                   # deleted here: it joins as a stub
        db.set_meta(unverified_key(third), "1")
        first = next(p.id for p in db.points(t.id) if p.date[:8] == "20261101")
        bad = db._blob_id("e" * 64, 1)
        db._conn.execute("UPDATE point_files SET blob = ? WHERE point = ? AND path = "
                         "(SELECT id FROM paths WHERE path = ?)",
                         (bad, first, f"{OLD_BASE}/dists/bookworm/main/binary-amd64/Packages.gz"))
        db.commit()

    def snapshot():
        with SiteDB(home) as db:
            return ({p.ident: (p.date, p.held) for t in db.tracks(NEW) for p in db.points(t.id, stubs=True)},
                    [t.name for t in db.tracks(NEW)], db.metas("unverified:"))
    before = snapshot()
    with pytest.raises(ValueError, match="differs between"):
        merge_site_repositories(home, "old", "new")
    assert snapshot() == before
    assert _days(home, OLD) == ["20261101", "20261103"]


def test_merge_keeps_a_release_deleted_on_both_sides(two):
    from mmw.site.merge import merge_site_repositories
    home, _ = two
    with SiteDB(home) as db:
        for repo in (OLD, NEW):
            track = next(t for t in db.tracks(repo) if t.name)
            shared = next(p for p in db.points(track.id) if p.date.startswith("20261103"))
            db.stub_point(shared.id)
    merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        assert not db.point(shared.id).held


def test_merge_recovers_after_older_is_gone(two, monkeypatch):
    from mmw.site import apply
    from mmw.site.lock import SiteLock
    home, root = two
    # This used to be a root with generated nginx. Dropping the last foreign
    # repository restores the bundle's config and clears the recorded digest.
    with SiteDB(home) as db:
        db.set_meta("nginx:main", '{"nginx/old.conf": "old"}')
    (root / "nginx").mkdir(exist_ok=True)
    (root / "nginx/old.conf").write_text("old")
    settle = apply.settle_nginx

    def interrupted(db, roots):
        assert settle(db, roots)
        raise OSError("lost mount")

    with monkeypatch.context() as patch:
        patch.setattr(apply, "settle_nginx", interrupted)
        r = run("merge", "old", "new", "--root", str(root), "--yes")
        assert "lost mount" in r.output
    assert _days(home, OLD) is None
    with SiteLock(home):                 # older is forgotten: the database is one again, nothing is gated
        pass
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 0, r.output
    assert "recreate nginx" in r.output
    assert "1 point(s) moved, 1 already there" in r.output
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None


def test_merge_refused_while_carrying_pins_rolls_back_the_points(two, monkeypatch):
    from mmw.site.merge import merge_site_repositories
    home, _ = two
    with SiteDB(home) as db:
        track = next(t for t in db.tracks(OLD) if t.name)
        db.set_pin(track.id, db.points(track.id)[0].id)

    def failed(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(SiteDB, "set_pin", failed)
    with pytest.raises(OSError, match="disk full"):
        merge_site_repositories(home, "old", "new")
    assert _days(home, OLD) == ["20261101", "20261103"]
    assert _days(home, NEW) == ["20261103", "20261105"]


def test_tui_says_a_merge_finished_after_older_was_forgotten(two, monkeypatch):
    """Stopped after older was forgotten, the merge gates nothing: the TUI's
    first look finishes it and says what it would have (nginx changed)."""
    from mmw.site import ops
    from mmw.site.merge import merge_site_repositories
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import until

    home, root = two
    with SiteDB(home) as db:                      # generated nginx the merge settles: the TUI must say so
        db.set_meta("nginx:main", '{"nginx/old.conf": "old"}')
    (root / "nginx").mkdir(exist_ok=True)
    (root / "nginx/old.conf").write_text("old")

    def interrupted(*args):
        raise OSError("mount disconnected")

    with monkeypatch.context() as patch:
        patch.setattr(ops, "_render", interrupted)
        with pytest.raises(OSError, match="mount disconnected"):
            merge_site_repositories(home, "old", "new")
    assert _days(home, OLD) is None

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm-message")
                        and app.screen.query("#confirm"))
            said = str(app.screen.query_one("#confirm-message").render())
            assert "recreate nginx" in said and "1 point(s) moved, 1 already there" in said
            app.screen.query_one("#confirm").press()
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage))
            await until(pilot, lambda: len(app.screen._states) == 1 and app.screen._states[0].merge_from is None)

    asyncio.run(go())
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None and db.get_meta("merge-notes") is None


def _stopped_carrying(home, monkeypatch, where="reserve"):
    """A merge stopped after its carry, older still here: the gated phase."""
    from mmw.site import ops
    from mmw.site.db import SiteDB as DB
    from mmw.site.merge import merge_site_repositories

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        if where == "reserve":
            patch.setattr(ops, "_reserve", full)
        else:                                     # older's own files already removed
            patch.setattr(DB, "drop_repo", full)
        with pytest.raises(OSError, match="No space left"):
            merge_site_repositories(home, "old", "new")
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress")
    assert _days(home, OLD) == ["20261101", "20261103"]


def test_an_unfinished_merge_gates_other_writers_naming_both_ways_out(two, monkeypatch):
    from mmw.site.lock import MergePending, SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch)
    with pytest.raises(MergePending, match=rf"mmw site merge {OLD} {NEW} \(or give it up: .* --abandon\)"):
        with SiteLock(home):
            pytest.fail("an unrelated writer admitted")


def test_abandon_leaves_both_repositories_consistent_and_ungated(two, monkeypatch):
    """A resumed step that keeps failing (a full disk) leaves every remedy
    refused — abandoning is the way out: newer keeps the points carried,
    older its own and its served files, and the merge can run again."""
    from mmw.site import ops
    from mmw.site.lock import SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch, where="drop")
    assert not (root / OLD_BASE / "dists/bookworm/Release").exists()     # removed before older's drop failed
    with monkeypatch.context() as patch:                                 # the disk stays full: no resume
        patch.setattr(ops, "_reserve", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
        r = run("merge", "old", "new", "--root", str(root), "--yes")
        assert r.exit_code == 1 and "the disk is full" in r.output and str(root) in r.output.replace("\n", "")
    r = run("merge", "old", "new", "--root", str(root), "--abandon", "--yes")
    assert r.exit_code == 0, r.output
    assert "abandoned the merge of old into new" in r.output and "run the merge again" in r.output
    assert "put back" in r.output
    assert _days(home, OLD) == ["20261101", "20261103"]
    assert _days(home, NEW) == ["20261101", "20261103", "20261105"]
    assert (root / OLD_BASE / "dists/bookworm/Release").exists()
    assert ops.verify(home) == []
    with SiteLock(home):
        pass
    r = run("merge", "old", "new", "--root", str(root), "--yes")       # and run again, it finishes
    assert r.exit_code == 0, r.output
    assert "old is now new: 0 point(s) moved, 2 already there" in r.output
    assert _days(home, OLD) is None


def test_a_record_whose_newer_is_gone_is_cleared_and_said(two, monkeypatch):
    """An older mmw ignores the record and may remove newer: no merge can
    finish then — it gates nothing, is cleared, and what was left is said by
    the next command and by status (once)."""
    from mmw.site.lock import SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch)
    with SiteDB(home) as db:
        db.drop_repo(NEW)
    with SiteLock(home):
        pass
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None
    r = run("history", "old", "--root", str(root))
    assert r.exit_code == 0, r.output
    said = f"the merge of old into {NEW} was left unfinished, and {NEW} is no longer here — old keeps its 2 point(s)"
    assert said in r.output
    r = run("status", "--root", str(root))
    assert r.exit_code == 0 and r.output.count(said) == 1, r.output
    r = run("status", "--root", str(root))
    assert said not in r.output


@pytest.mark.parametrize("raw", ["not json", '{"plan": {"older": "x"}}', '["a"]'])
def test_an_unreadable_record_never_gates(two, raw):
    from mmw.site.lock import SiteLock
    home, root = two
    with SiteDB(home) as db:
        db.set_meta("merge-in-progress", raw)
    r = run("status", "--root", str(root))
    assert r.exit_code == 0, r.output
    assert "an unfinished merge's record could not be read, so it was cleared" in r.output
    with SiteLock(home):
        pass
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 0 and "old is now new" in r.output, r.output


def test_repositories_moved_apart_mid_merge_name_the_way_out(two, monkeypatch):
    """Moved into different roots after the carry (by an older mmw): "move
    one beside the other" would be refused by the record itself — the
    refusal names abandoning first, which frees the move."""
    from mmw.site import roots as roots_mod
    from mmw.site.lock import SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch)
    real = roots_mod.Roots.of

    def apart(self, state):
        found = real(self, state)
        return found.model_copy(update={"name": "elsewhere"}) if state is not None and state.repo == OLD else found

    with monkeypatch.context() as patch:
        patch.setattr(roots_mod.Roots, "of", apart)
        r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 1
    assert "old and new are in different roots (elsewhere, main) — abandon this merge (mmw site merge old new " \
           "--abandon" in r.output
    r = run("merge", "old", "new", "--root", str(root), "--abandon", "--yes")
    assert r.exit_code == 0, r.output
    with SiteLock(home):                     # mmw site move is no longer refused
        pass


def test_tui_resumes_or_abandons_an_unfinished_merge(two, monkeypatch):
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from site_jobs import close_job, job_done, wait_job
    from waiting import until

    home, root = two
    _stopped_carrying(home, monkeypatch)

    async def go(button, done, title):
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._states)
            app.screen.query_one("#site-repos").move_cursor(
                row=next(i for i, s in enumerate(app.screen._states) if s.repo == NEW))
            await until(pilot, lambda: app.screen.selected_repo() == NEW)
            assert next(s for s in app.screen._states if s.repo == NEW).merge_from == OLD
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query(button))
            assert app.screen.query("#confirm") and app.screen.query("#other")
            app.screen.query_one(button).press()
            view = await wait_job(pilot, app, "ActionRun")
            assert view.TITLE == title                    # by its label, not its key
            assert done in job_done(app), job_done(app)
            await close_job(pilot, app)

    asyncio.run(go("#other", "abandoned the merge of old into new", "Abandoning the merge of old into new"))
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None
    assert _days(home, OLD) == ["20261101", "20261103"]
    _stopped_carrying(home, monkeypatch)              # stopped once more, then resumed from the TUI
    asyncio.run(go("#confirm", "old is now new", "Merging old into new"))
    assert _days(home, OLD) is None


def test_a_damaged_site_database_is_refused_by_name_not_a_traceback(site):  # noqa: F811
    """Every locker reads site.db for an unfinished merge, `mmw site certs`
    too: a damaged one is a refusal naming the file and the fix."""
    from mmw.site.lock import LOCK, SiteLock
    home, root = site
    (home / "site.db").write_bytes(b"not a database, " * 512)
    with pytest.raises(ValueError, match=rf"the site database {home / 'site.db'} is damaged .* restore it from "
                                         r"a backup, or move it aside and adopt the served trees again"):
        with SiteLock(home):
            pytest.fail("a damaged database admitted")
    assert not (home / LOCK).exists()
    for args in (["certs"], ["status"]):
        r = run(*args, "--root", str(root))
        assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
        assert "is damaged" in r.output and "mmw site adopt" in r.output


def test_a_refused_first_run_rolls_back_itself_not_by_closing(two, monkeypatch):
    """The carry is undone by the merge's own rollback — not left to closing
    the database to discard (a close that committed would keep half of it)."""
    from mmw.site.merge import merge_site_repositories
    home, _ = two
    with SiteDB(home) as db:
        track = next(t for t in db.tracks(OLD) if t.name)
        db.set_pin(track.id, db.points(track.id)[0].id)

    def failed(*args, **kwargs):
        raise OSError("disk full")

    def committing_close(self):
        self._conn.commit()
        self._conn.close()

    with monkeypatch.context() as patch:
        patch.setattr(SiteDB, "set_pin", failed)
        patch.setattr(SiteDB, "close", committing_close)
        with pytest.raises(OSError, match="disk full"):
            merge_site_repositories(home, "old", "new")
    assert _days(home, NEW) == ["20261103", "20261105"]
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None


def test_points_an_older_mmw_added_to_older_mid_merge_are_carried_on_resume(two, monkeypatch, tmp_path):
    """An older mmw ignores the record: a bundle it applies may add points to
    older after the carry. Resuming carries again, so none go with older."""
    from mmw.site.lock import SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch)
    with monkeypatch.context() as patch:              # as an older mmw: no merge record checked
        patch.setattr(SiteLock, "_check_merge", lambda self: None)
        _apply(root, bundle(tmp_path / "late.tar", "oak", {OLD: ("old", OLD_BASE, [release_tree(7, base=OLD_BASE)])},
                            created="20261120T000000Z"))
    assert _days(home, OLD) == ["20261101", "20261103", "20261107"]
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 0, r.output
    assert "old is now new: 2 point(s) moved, 1 already there" in r.output
    assert _days(home, OLD) is None
    assert _days(home, NEW) == ["20261101", "20261103", "20261105", "20261107"]


def test_status_shows_an_unfinished_merge(two, monkeypatch):
    home, root = two
    _stopped_carrying(home, monkeypatch)
    r = run("status", "--root", str(root))
    assert r.exit_code == 0, r.output
    assert "unfinished merge of old — mmw site merge old new (or --abandon)" in r.output


def test_tui_says_how_to_finish_an_unfinished_merge_its_own_way(two, monkeypatch):
    """Refused by an unfinished merge, the TUI names its own way out — M on
    the repository's card — not the CLI command."""
    from textual.widgets import Static

    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from waiting import until

    home, root = two
    _stopped_carrying(home, monkeypatch)

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._states)
            await until(pilot, lambda: app.screen.selected_repo() is not None)
            await pilot.press("h")
            status = app.screen.query_one("#page-status", Static)
            await until(pilot, lambda: "interrupted merge" in str(status.render()))
            said = str(status.render())
            assert "finish the interrupted merge first: press M on new to finish or abandon it" in said, said
            assert "mmw site merge" not in said

    asyncio.run(go())


def _apart(two, tmp_path):
    """old moved into a second root of the set: the two are in different roots."""
    from mmw.site import ops
    from mmw.site.mset import open_set
    home, root = two
    ops.add_root(open_set(), str(tmp_path / "other"))
    ops.move_repo(open_set(), "old", "other")
    other = tmp_path / "other" / ".mmw" / "site"
    assert _days(other, OLD) == ["20261101", "20261103"] and _days(home, OLD) is None
    return home, root, other


def test_repositories_in_different_roots_are_refused_not_called_one(two, tmp_path):
    home, root, other = _apart(two, tmp_path)
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 1, r.output
    assert "already one repository" not in r.output
    assert "old and new are in different roots (other, main) — move one beside the other first (mmw site move), " \
           "then merge" in r.output
    assert _days(other, OLD) == ["20261101", "20261103"]


def test_an_unfinished_merge_whose_older_left_its_root_is_kept_and_refused(two, monkeypatch, tmp_path):
    """Older moved to another root after the carry (by an older mmw): the
    merge can't finish in either root. It is refused — abandon, move, merge
    again — and the record stays until abandoned; it is never finished as if
    older were part of newer, nor cleared."""
    from mmw.site.lock import MergePending, SiteLock
    from mmw.site.merge import merge_site_repositories
    home, root = two
    _stopped_carrying(home, monkeypatch)
    with monkeypatch.context() as patch:                  # as an older mmw: the record isn't looked at
        patch.setattr(SiteLock, "_check_merge", lambda self: None)
        _home, _root, other = _apart(two, tmp_path)
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 1, r.output
    assert "old and new are in different roots (other, main) — abandon this merge (mmw site merge old new " \
           "--abandon" in r.output
    with pytest.raises(ValueError, match="old and new are not in one root .* abandon this merge"):
        merge_site_repositories(home, OLD, NEW, confirmed=True)        # the root's own merge, as the TUI's
    run("status", "--root", str(root))
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress")
    with pytest.raises(MergePending):
        with SiteLock(home):
            pass
    assert _days(other, OLD) == ["20261101", "20261103"]
    r = run("merge", "old", "new", "--root", str(root), "--abandon", "--yes")
    assert r.exit_code == 0 and "abandoned the merge of old into new" in r.output, r.output
    assert "old is not in this root (moved away, or removed) — whatever it holds stays where it is" in r.output
    assert "keeps its own" not in r.output


def test_tui_refuses_merging_into_a_repository_in_another_root(two, tmp_path):
    from textual.widgets import Static

    from mmw.site.mset import open_set
    from mmw.tui.pick import PickPage
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from waiting import until

    _home, root, other = _apart(two, tmp_path)

    async def go():
        app = SiteApp(open_set())
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and len(app.screen._states) == 2)
            page = app.screen
            page.query_one("#site-repos").move_cursor(row=next(i for i, s in enumerate(page._states) if s.repo == OLD))
            await until(pilot, lambda: page.selected_repo() == OLD)
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, PickPage) and app.screen.query("#btn-all"))
            await pilot.click("#btn-all")                   # the one other repository: new, in another root
            await pilot.click("#btn-done")
            await until(pilot, lambda: app.screen is page
                        and "different roots" in str(page.query_one("#page-status", Static).render()))
            said = str(page.query_one("#page-status", Static).render())
            assert "old and new are in different roots (other, main) — move one beside the other first " \
                   "(Move, in Mirror), then merge" in said, said
            assert "already one repository" not in said

    asyncio.run(go())
    assert _days(other, OLD) == ["20261101", "20261103"]


def test_tui_says_a_merge_note_on_the_first_look_while_another_run_finishes_it(two, monkeypatch):
    """Another run holds the site and is finishing the merge as the TUI first
    looks: the TUI waits for it, and its note is said on that first look."""
    import threading
    import time

    from mmw.site import merge, ops
    from mmw.site.lock import LOCK
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import until

    home, root = two
    with monkeypatch.context() as patch:
        patch.setattr(ops, "_render", lambda *a: (_ for _ in ()).throw(OSError("mount disconnected")))
        with pytest.raises(OSError):
            merge.merge_site_repositories(home, "old", "new")
    real = merge.finish

    def slow(*args, **kwargs):
        time.sleep(2)                                 # finishing while the TUI's first look reads
        return real(*args, **kwargs)
    monkeypatch.setattr(merge, "finish", slow)
    finisher = threading.Thread(target=lambda: _enter_session(home))
    finisher.start()
    end = time.monotonic() + 10
    while not (home / LOCK).exists():
        assert time.monotonic() < end, "the other run never took the site"
        time.sleep(0.01)

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm-message"),
                        timeout=15)
            said = str(app.screen.query_one("#confirm-message").render())
            assert "the interrupted merge finished" in said and "1 point(s) moved, 1 already there" in said, said

    try:
        asyncio.run(go())
    finally:
        finisher.join()
    with SiteDB(home) as db:
        assert db.get_meta("merge-notes") is None


def _enter_session(home):
    from mmw.site import ops
    with ops._session(home):
        pass


def test_status_says_a_merge_note_while_another_run_finishes_it(two, monkeypatch):
    """The CLI's status waits as the TUI's first look does."""
    import threading
    import time

    from mmw.site import merge, ops
    from mmw.site.lock import LOCK
    home, root = two
    with monkeypatch.context() as patch:
        patch.setattr(ops, "_render", lambda *a: (_ for _ in ()).throw(OSError("mount disconnected")))
        with pytest.raises(OSError):
            merge.merge_site_repositories(home, "old", "new")
    real = merge.finish

    def slow(*args, **kwargs):
        time.sleep(2)
        return real(*args, **kwargs)
    monkeypatch.setattr(merge, "finish", slow)
    finisher = threading.Thread(target=lambda: _enter_session(home))
    finisher.start()
    end = time.monotonic() + 10
    while not (home / LOCK).exists():
        assert time.monotonic() < end, "the other run never took the site"
        time.sleep(0.01)
    try:
        r = run("status", "--root", str(root))
    finally:
        finisher.join()
    assert r.exit_code == 0, r.output
    assert r.output.count("the interrupted merge finished: old is now new") == 1, r.output


def _record(**change):
    import json
    good = {"plan": {"older": OLD, "newer": NEW, "points": 2, "tracks": {}, "proof": "identity"},
            "old_label": "old", "moved": 1, "same": 1}
    plan = {**good["plan"], **change.pop("plan", {})}
    return json.dumps({**good, "plan": plan, **change})


@pytest.mark.parametrize("raw", [
    _record(plan={"older": 5}), _record(plan={"newer": ["x"]}), _record(old_label=7), _record(phase=3),
    _record(plan={"tracks": ["bookworm"]}), _record(phase="dropped"), _record(moved="many"),
    _record(phase="dropped", nginx_before=[])], ids=["older", "newer", "label", "phase", "tracks",
                                                  "dropped-without-nginx", "moved", "nginx-not-a-dict"])
def test_a_record_of_the_wrong_types_is_cleared_with_a_note(two, raw):
    from mmw.site.lock import SiteLock
    home, root = two
    with SiteDB(home) as db:
        db.set_meta("merge-in-progress", raw)
    r = run("status", "--root", str(root))
    assert r.exit_code == 0, r.output
    assert "an unfinished merge's record could not be read, so it was cleared" in r.output
    assert "damaged" not in r.output
    with SiteLock(home):
        pass
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None


def test_an_unfinished_merge_is_named_in_any_case_as_labels_are(two, monkeypatch):
    home, root = two
    _stopped_carrying(home, monkeypatch)
    r = run("merge", "OLD", "New", "--root", str(root), "--abandon", "--yes")
    assert r.exit_code == 0 and "abandoned the merge of old into new" in r.output, r.output
    _stopped_carrying(home, monkeypatch)
    r = run("merge", "Old", "NEW", "--root", str(root), "--yes")
    assert r.exit_code == 0 and "old is now new" in r.output, r.output


def test_notes_already_told_never_take_the_site_lock(two, monkeypatch):
    """Once every note has been said, a command's one-time notices only read:
    a writer starting then is never refused by a notice taking the lock."""
    from mmw.site import ops
    from mmw.site.lock import SiteLock
    from mmw.site.merge import add_note
    home, root = two
    with SiteDB(home) as db:
        add_note(db, NEW, "an old note", commit=True)
    assert ops.converted_notice(home) == "an old note"          # said once: told
    taken = []
    real = SiteLock.__enter__
    monkeypatch.setattr(SiteLock, "__enter__", lambda self: taken.append(1) or real(self))
    assert ops.converted_notice(home) is None
    assert taken == []


def _stopped_after_drop(home, monkeypatch):
    from mmw.site import ops
    from mmw.site.merge import merge_site_repositories
    with monkeypatch.context() as patch:
        patch.setattr(ops, "_render", lambda *a: (_ for _ in ()).throw(OSError("mount disconnected")))
        with pytest.raises(OSError):
            merge_site_repositories(home, "old", "new")
    assert _days(home, OLD) is None


def test_a_database_failure_finishing_a_merge_is_said_never_a_traceback(two, monkeypatch):
    import sqlite3

    from mmw.site import merge
    home, root = two
    _stopped_after_drop(home, monkeypatch)

    def failing(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(merge, "finish", failing)
    r = run("status", "--root", str(root))
    assert r.exit_code == 0, r.output
    assert "unfinished merge of old — its last steps didn't finish on their own; mmw site merge old new " \
           "finishes them (and says why, if it can't)" in r.output
    r = run("merge", "old", "new", "--root", str(root), "--yes")
    assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
    assert "the site database failed (disk I/O error) — check its disk and permissions" in r.output
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress")


def _malformed(home):
    """Damage that opening doesn't see: the header, the schema and the meta
    table are fine; the repositories' own pages are not."""
    import sqlite3
    db = home / "site.db"
    with sqlite3.connect(db) as c:
        size = c.execute("PRAGMA page_size").fetchone()[0]
        (page,) = c.execute("SELECT rootpage FROM sqlite_master WHERE name = 'repos'").fetchone()
    with open(db, "r+b") as f:
        f.seek((page - 1) * size)
        f.write(b"\xff" * 64)
    from mmw.site.db import SiteDB as DB
    with DB(home) as opened:                      # opening still works: only a later query sees it
        assert opened.get_meta("timeline") is not None


def test_damage_seen_only_by_a_later_query_is_the_named_refusal(two):
    home, root = two
    _malformed(home)
    r = run("status", "--root", str(root))
    assert r.exit_code == 1 and isinstance(r.exception, SystemExit), r.output
    assert f"the site database {home / 'site.db'} is damaged (database disk image is malformed)" in r.output
    assert "mmw site adopt" in r.output


def test_tui_says_damage_seen_only_by_a_later_query_with_its_fix(two):
    from textual.widgets import Static

    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from waiting import until

    home, root = two
    mset = open_set([str(root)])
    _malformed(home)

    async def go():
        app = SiteApp(mset)
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage)
                        and "is damaged" in str(app.screen.query_one("#page-status", Static).render()))
            said = str(app.screen.query_one("#page-status", Static).render())
            assert "database disk image is malformed" in said and "mmw site adopt" in said, said

    asyncio.run(go())


def test_a_stale_lock_over_an_unfinished_merge_is_said_not_waited_for(two, monkeypatch):
    """A merge killed after older's drop leaves its lock: status doesn't wait
    for a run that is gone — it says who holds the lock, and the way out."""
    import socket
    import subprocess
    import time

    from mmw.site.lock import LOCK
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    gone = subprocess.Popen(["true"])
    gone.wait()                                       # a pid of this machine no process has now
    (home / LOCK).write_text(f"{socket.gethostname()} {gone.pid} 2026-12-13T10:00:00\n")
    started = time.monotonic()
    r = run("status", "--root", str(root))
    assert time.monotonic() - started < 5, "status waited for a run that is gone"
    assert r.exit_code == 0, r.output
    assert f"the site lock is held by {socket.gethostname()} {gone.pid}" in r.output
    assert "which looks gone" in r.output and "mmw site verify --break-lock" in r.output
    r = run("verify", "--root", str(root), "--break-lock")
    r = run("status", "--root", str(root))
    assert "the interrupted merge finished" in r.output, r.output


def test_abandoning_a_merge_past_the_drop_names_newer_by_its_label(two, monkeypatch):
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    from mmw.site.merge import abandon
    lines = abandon(home, "old", "new")
    assert lines[0] == "old is already part of new — nothing to abandon; finished the merge instead"


def _old_release(home):
    with SiteDB(home) as db:
        st = db.repo_state(OLD)
        files = db.served_files(st.serving.id, db.repo_overlay(OLD))
    return next(cs for rel, cs in files.items() if rel.endswith("dists/bookworm/Release"))


def test_a_record_whose_newer_is_gone_puts_back_what_older_lost_and_says_so(two, monkeypatch):
    from mmw.site.lock import SiteLock
    home, root = two
    _stopped_carrying(home, monkeypatch, where="drop")          # older's own files removed already
    assert not (root / OLD_BASE / "dists/bookworm/Release").exists()
    with SiteDB(home) as db:
        db.drop_repo(NEW)
    with SiteLock(home):
        pass
    assert (root / OLD_BASE / "dists/bookworm/Release").exists()
    r = run("status", "--root", str(root))
    assert "old keeps its 2 point(s); put back" in r.output and "served as before" not in r.output, r.output


def test_abandoning_onto_an_unmounted_root_says_to_mount_it_and_renders_nothing(two, monkeypatch):
    from mmw.site import ops
    from mmw.site.merge import abandon
    from mmw.site.roots import Roots
    home, root = two
    _stopped_carrying(home, monkeypatch, where="drop")
    rendered = []
    monkeypatch.setattr(ops, "_render", lambda *a: rendered.append(a))
    real = Roots.check_mounted

    def unmounted(self, cfg):
        raise FileNotFoundError(f"root {cfg.name!r} at {cfg.path} is not there (not mounted?)")
    monkeypatch.setattr(Roots, "check_mounted", unmounted)
    lines = abandon(home, "old", "new")
    monkeypatch.setattr(Roots, "check_mounted", real)
    assert any("isn't mounted — mount it, then run mmw site verify --repair" in line for line in lines), lines
    assert rendered == []


def test_files_the_store_lacks_are_counted_when_abandoning(two, monkeypatch):
    from mmw.site.store import Store
    home, root = two
    _stopped_carrying(home, monkeypatch, where="drop")
    Store(root).path(_old_release(home)).unlink()
    from mmw.site.merge import abandon
    lines = abandon(home, "old", "new")
    assert any(line.startswith("1 of old's served file(s) could not be put back: its store lacks them — mmw "
                               "site verify lists them; mmw site verify --repair") for line in lines), lines


def test_abandon_honours_dry_run_and_asks_as_merge_does(two, monkeypatch):
    home, root = two
    _stopped_carrying(home, monkeypatch)
    r = run("merge", "old", "new", "--root", str(root), "--abandon", "--dry-run")
    assert r.exit_code == 0, r.output
    assert "would abandon the merge of old into new: new would keep the 2 point(s) already carried, and old its " \
           "own, served as before" in r.output
    r = run("merge", "old", "new", "--root", str(root), "--abandon")               # no terminal, no --yes
    assert r.exit_code == 1 and "pass --yes to abandon it" in r.output, r.output
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress")
    r = run("merge", "old", "new", "--root", str(root), "--abandon", "--yes")
    assert r.exit_code == 0 and "abandoned the merge of old into new" in r.output, r.output


def test_tui_offers_only_finish_for_a_merge_past_the_drop(two, monkeypatch):
    """Past older's drop there is nothing to abandon: the card's dialog
    offers Finish, not Abandon."""
    from mmw.site import merge
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from site_jobs import job_done, wait_job
    from waiting import until

    home, root = two
    _stopped_after_drop(home, monkeypatch)
    real = merge.finish
    failing = [True]

    def finish(*args, **kwargs):                      # the disk is full until the user finishes it by hand
        if failing[0]:
            raise OSError(28, "No space left on device")
        return real(*args, **kwargs)
    monkeypatch.setattr(merge, "finish", finish)

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._states
                        and app.screen.selected_repo() == NEW)
            assert app.screen._states[0].merge_from == OLD and not app.screen._states[0].merge_gating
            await pilot.press("M")
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm"))
            assert not app.screen.query("#other")
            assert str(app.screen.query_one("#confirm").label) == "Finish"
            failing[0] = False
            app.screen.query_one("#confirm").press()
            await wait_job(pilot, app, "ActionRun")
            assert "old is now new" in job_done(app), job_done(app)

    asyncio.run(go())
    with SiteDB(home) as db:
        assert db.get_meta("merge-in-progress") is None


def test_status_settling_a_merge_says_a_database_failure_in_its_session_as_it_is(two, monkeypatch):
    import sqlite3

    from mmw.site import ops
    home, root = two
    _stopped_after_drop(home, monkeypatch)

    def failing(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(ops, "resume_switches", failing)
    r = run("status", "--root", str(root))
    assert r.exit_code == 1, r.output                   # the failure is said, not blamed on the merge's last steps
    assert "the site database failed (disk I/O error) — check its disk and permissions" in r.output, r.output
    assert "last steps" not in r.output


def test_abandoning_a_merge_past_the_drop_asks_to_finish_it_not_to_abandon(two, monkeypatch, capsys):
    import builtins
    import sys
    from types import SimpleNamespace

    from mmw.commands import site as csite
    from mmw.site import merge
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    monkeypatch.setattr(merge, "finish", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
    asked = []
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(builtins, "input", lambda prompt="": asked.append(prompt) or "n")
    assert csite.merge("old", "new", root=root, abandon=True) == 1
    assert "it would finish the merge instead" in capsys.readouterr().out
    assert asked == ["Finish the merge of old into new? [y/N] "], asked


def _gone_lock(home):
    import socket
    import subprocess

    from mmw.site.lock import LOCK
    gone = subprocess.Popen(["true"])
    gone.wait()                                       # a pid of this machine no process has now
    (home / LOCK).write_text(f"{socket.gethostname()} {gone.pid} 2026-12-13T10:00:00\n")
    return home / LOCK


def test_tui_shows_a_stale_lock_on_the_page_not_in_a_dialog_on_every_load(two, monkeypatch):
    from textual.widgets import Static

    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import until
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    _gone_lock(home)

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._locks)
            page = app.screen
            await until(pilot, lambda: page.query_one("#site-lock-row").display)
            assert "which looks gone" in str(page.query_one("#site-lock", Static).render())
            page.action_refresh()
            await until(pilot, lambda: not page._acting() and page._locks)
            await pilot.pause(0.5)
            assert not any(isinstance(s, ConfirmDialog) for s in app.screen_stack), app.screen_stack

    asyncio.run(go())


def test_tui_breaks_a_stale_lock_with_a_confirm_as_the_cli_does(two, monkeypatch):
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import until
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    lock = _gone_lock(home)

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 42)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage) and app.screen._locks)
            page = app.screen
            await until(pilot, lambda: page.query_one("#site-lock-row").display)
            page.query_one("#btn-site-break-lock").press()
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm"))
            assert lock.exists()                      # asked first
            app.screen.query_one("#confirm").press()
            await until(pilot, lambda: not lock.exists())
            await until(pilot, lambda: not page._locks)
            assert not page.query_one("#site-lock-row").display

    asyncio.run(go())


def test_the_cli_breaks_the_same_lock_with_the_same_function(two, monkeypatch):
    home, root = two
    _stopped_after_drop(home, monkeypatch)
    lock = _gone_lock(home)
    r = run("verify", "--root", str(root), "--break-lock")
    assert "removed the lock in" in r.output and not lock.exists(), r.output
