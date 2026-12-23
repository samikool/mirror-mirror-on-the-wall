"""The far-side TUI: repositories and their history, acting on versions,
and applying a bundle — all through mmw.site's own operations."""
import asyncio

from textual.widgets import DataTable

from mmw.site import ops
from mmw.tui.site.app import SiteApp

from site_points import nth, row_of
from test_site_apply import env  # noqa: F401
from test_site_ops import _three
from test_dry_run_totals import two_mirrors  # noqa: F401
from site_run import run_done
from waiting import settle, until
from site_jobs import close_job, job_named, job_view, stop_job, to_section  # noqa: F401


def _rows(app, table_id):
    """Each row's cells; a repository's card comes back as its lines."""
    t = app.screen.query_one(f"#{table_id}", DataTable)
    if table_id == "site-repos":
        return [tuple(str(t.get_row_at(i)[0]).splitlines()) for i in range(t.row_count)]
    return [tuple(str(c) for c in t.get_row_at(i)) for i in range(t.row_count)]


def _cards(app):
    t = app.screen.query_one("#site-repos", DataTable)
    return [str(t.get_row_at(i)[0]) for i in range(t.row_count)]


def _run(home, check, size=(120, 40)):
    async def go():
        from mmw.site.mset import open_set
        app = SiteApp(open_set())                   # the env root is remembered on this machine
        async with app.run_test(size=size) as pilot:
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")
            await check(app, pilot)
    asyncio.run(go())


def test_lists_repos_and_history(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)
    second = nth(home, "a", 2)
    ops.serve(home, "a", second)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        rows = _rows(app, "site-repos")
        a = next(r for r in rows if r[0] == "a")
        assert a[1].startswith("▶ ") and a[1].endswith("pinned · newer stored")
        app.screen.query_one("#site-repos", DataTable).move_cursor(row=[r[0] for r in rows].index("a"))
        await until(pilot, lambda: len(_rows(app, "site-history")) == 4)       # its suite, then 3 points
        hist = _rows(app, "site-history")
        assert hist[0][0] == "files"
        assert row_of(app.screen, second) == 2
        assert hist[2][0].startswith("▶ ") and "serving" in hist[2][3] and "previous" in hist[1][3]
        assert "pinned — Forward serves each suite's newest" in str(app.screen.query_one("#site-detail").render())
    _run(home, check)


def test_empty_site_says_apply(env):  # noqa: F811
    _cfg, _net, _md, home, _root = env

    async def check(app, pilot):
        await until(pilot, lambda: "nothing applied yet" in str(app.screen.query_one("#page-status").render()))
    _run(home, check)


async def _pick(app, pilot, repo_label, point=None):
    """Select a repository, and (`point`: its digest) one of its points."""
    t = app.screen.query_one("#site-repos", DataTable)
    await until(pilot, lambda: t.row_count > 0)
    t.move_cursor(row=[r[0] for r in _rows(app, "site-repos")].index(repo_label))
    if point is not None:
        h = app.screen.query_one("#site-history", DataTable)
        await until(pilot, lambda: row_of(app.screen, point) is not None)
        h.move_cursor(row=row_of(app.screen, point))
        h.focus()


def test_serve_from_history_confirms_then_switches(env, tmp_path):  # noqa: F811
    cfg, home, root, trees = _three(env, tmp_path)
    from test_site_apply import _tree

    async def check(app, pilot):
        await _pick(app, pilot, "a", nth(home, "a", 1))
        await pilot.press("enter")
        await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog" and app.screen.query("#confirm"))
        details = str(app.screen.query_one("#confirm-details Label").render())
        assert "now serving files" in details and "nothing to copy" in details and "indexes switch last" in details
        assert "stays pinned" in details
        app.screen.query_one("#confirm").press()
        await _ran(app, pilot, "SwitchRun")
        await until(pilot, lambda: any(r[0] == "a" and "pinned" in r[1] for r in _rows(app, "site-repos")))
    _run(home, check)
    assert _tree(root) == trees[0]


async def _ran(app, pilot, page):
    """The job `page` ran to its end in Activity: closed, back home."""
    await until(pilot, lambda: job_named(app, page) and job_view(app).query("#btn-run-close")
                and not job_view(app).query_one("#btn-run-close").disabled)
    await close_job(pilot, app)
    await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")


def test_forward_and_hold_keys(env, tmp_path):  # noqa: F811
    cfg, home, root, trees = _three(env, tmp_path)
    ops.serve(home, "a", nth(home, "a", 1))

    async def check(app, pilot):
        await _pick(app, pilot, "a")
        app.screen.query_one("#site-repos", DataTable).focus()
        await pilot.press("f")
        await _ran(app, pilot, "SwitchRun")
        await until(pilot, lambda: any(r[0] == "a" and r[1].endswith("current") for r in _rows(app, "site-repos")))
        app.screen.query_one("#site-repos", DataTable).focus()
        await pilot.press("h")
        await until(pilot, lambda: any(r[0] == "a" and r[1].endswith("held") for r in _rows(app, "site-repos")))
    _run(home, check)


def test_an_older_load_landing_late_never_hides_a_newer_one(env, tmp_path, monkeypatch):  # noqa: F811
    """Two loads of Repositories can be in flight (a job's end and a switch
    back each start one). One that read the mirror before a hold, landing
    after the hold's own reload, must not put the old state back on screen."""
    import threading
    from mmw.tui.site import home as home_page
    cfg, home, root, trees = _three(env, tmp_path)
    real, gate, read_first = home_page.ops.set_status, threading.Event(), threading.Event()
    calls = []

    def slow_first(mset):
        rows = real(mset)
        calls.append(1)
        if len(calls) == 2:                       # the stale load: read, then held back
            read_first.set()
            gate.wait(30)
        return rows
    monkeypatch.setattr(home_page.ops, "set_status", slow_first)

    async def check(app, pilot):
        await until(pilot, lambda: any(r[0] == "a" for r in _rows(app, "site-repos")))
        app.screen.action_refresh()               # the load that will land late
        await until(pilot, lambda: read_first.is_set())
        ops.hold(home, "a")
        app.screen.action_refresh()               # the newer load: sees the hold
        await until(pilot, lambda: any(r[0] == "a" and r[1].endswith("held") for r in _rows(app, "site-repos")))
        gate.set()
        await settle(pilot)
        assert any(r[0] == "a" and r[1].endswith("held") for r in _rows(app, "site-repos"))
    _run(home, check)


def test_delete_refusal_is_a_status(env, tmp_path):  # noqa: F811
    cfg, home, root, trees = _three(env, tmp_path)

    p1, p2 = nth(home, "a", 1), nth(home, "a", 2)

    async def check(app, pilot):
        await _pick(app, pilot, "a", p2)                   # served before the newest: kept for rolling back
        await pilot.press("d")
        await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog" and app.screen.query("#confirm"))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "ActionRun")
                    and "served before" in run_done(app))
        await close_job(pilot, app)
        await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")
        await _pick(app, pilot, "a", p1)
        await pilot.press("d")
        await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog" and app.screen.query("#confirm"))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "ActionRun")
                    and "freed" in run_done(app))
        await close_job(pilot, app)
        await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage"
                    and any("stub" in r[3] for r in _rows(app, "site-history")))
    _run(home, check)


def test_lock_held_is_a_status(env, tmp_path):  # noqa: F811
    from mmw.site.lock import SiteLock
    cfg, home, root, trees = _three(env, tmp_path)

    async def check(app, pilot):
        await _pick(app, pilot, "a")
        app.screen.query_one("#site-repos", DataTable).focus()
        with SiteLock(home):
            await pilot.press("h")
            await until(pilot, lambda: "in use by" in str(app.screen.query_one("#page-status").render()))
        assert all(r[1].endswith("current") for r in _rows(app, "site-repos"))
    _run(home, check)


async def _choose(app, pilot, path):
    from textual.widgets import Input
    await pilot.press("2")                                   # Bundles
    await until(pilot, lambda: app.current_mode == "bundles" and app.screen.is_mounted)
    await pilot.press("a")
    await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage" and app.screen.query("#path-input"))
    app.screen.query_one("#path-input", Input).value = str(path)
    app.screen.query_one("#btn-use").press()
    await until(pilot, lambda: type(app.screen).__name__ == "ApplyReviewPage" and app.screen.query("#btn-review-go"))


def _delta_site(env, tmp_path, hold_a=False):  # noqa: F811
    from mmw.site.apply import apply_bundle
    from test_site_apply import _bundle
    from test_snapshot_repo_versions import _change_a
    from test_bundle_mmw import _change_b
    cfg, net, md, home, root = env
    apply_bundle(home, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), say=lambda *a: None)
    if hold_a:
        ops.hold(home, "a")
    _change_a(md)
    _change_b(md)
    return cfg, home, root, _bundle(cfg, net, md, tmp_path / "2")


def test_review_ticks_all_but_held(env, tmp_path):  # noqa: F811
    from textual.widgets import SelectionList
    from test_snapshot_repo_versions import _key
    cfg, home, root, bundle = _delta_site(env, tmp_path, hold_a=True)

    async def check(app, pilot):
        await _choose(app, pilot, bundle)
        sl = app.screen.query_one("#review-repos", SelectionList)
        assert set(sl.selected) == {_key(cfg, "b")}
        notes = str(app.screen.query_one("#review-notes").render())
        assert "held at 20" in notes and "held at v" not in notes and "stored either way" in notes
        assert "always applied" in str(app.screen.query_one("#review-totals").render())
    _run(home, check)


def test_review_untick_note(env, tmp_path):  # noqa: F811
    from textual.widgets import SelectionList
    from test_snapshot_repo_versions import _key
    cfg, home, root, bundle = _delta_site(env, tmp_path)

    async def check(app, pilot):
        await _choose(app, pilot, bundle)
        sl = app.screen.query_one("#review-repos", SelectionList)
        await until(pilot, lambda: sl.is_mounted)
        sl.deselect(_key(cfg, "a"))
        await until(pilot, lambda: "stored and held" in str(app.screen.query_one("#review-notes").render()))
    _run(home, check)


def test_review_of_a_non_bundle_is_a_status(env, tmp_path):  # noqa: F811
    from textual.widgets import Input
    _cfg, _net, _md, home, _root = env
    junk = tmp_path / "junk.tar"
    junk.write_text("not a tar")

    async def check(app, pilot):
        await pilot.press("2")
        await until(pilot, lambda: app.current_mode == "bundles" and app.screen.is_mounted)
        await pilot.press("a")
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage" and app.screen.query("#path-input"))
        app.screen.query_one("#path-input", Input).value = str(junk)
        app.screen.query_one("#btn-use").press()
        await until(pilot, lambda: type(app.screen).__name__ == "BundlesSection"
                    and "not a bundle" in str(app.screen.query_one("#page-status").render()))
    _run(home, check)


async def _review_and_go(app, pilot, bundle):
    await _choose(app, pilot, bundle)
    app.screen.query_one("#btn-review-go").press()
    await until(pilot, lambda: job_named(app, "ApplyRun") and job_view(app).query("#btn-run-stop"))


def test_apply_flow_end_to_end(env, tmp_path):  # noqa: F811
    cfg, home, root, bundle = _delta_site(env, tmp_path)

    async def check(app, pilot):
        await _review_and_go(app, pilot, bundle)
        await until(pilot, lambda: job_view(app).finished)
        done = run_done(app)
        assert "a  files " in done and "b  files " in done and " → " in done
        await close_job(pilot, app)
        await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage"
                    and all(r[1].endswith("current") for r in _rows(app, "site-repos")))
    _run(home, check)


def test_apply_flow_shows_a_failed_check(env, tmp_path):  # noqa: F811
    from test_site_apply import _rewrite, _tree
    cfg, home, root, bundle = _delta_site(env, tmp_path)
    bad = _rewrite(bundle, tmp_path / "bad.tar", lambda m, d: d[:-1] + b"!" if m.name.endswith(".deb") else d)
    before = _tree(root)

    async def check(app, pilot):
        await _review_and_go(app, pilot, bad)
        await until(pilot, lambda: job_view(app).finished)
        done = run_done(app)
        assert "damaged" in done and "the mirror is unchanged" in done
    _run(home, check)
    assert _tree(root) == before


def test_apply_flow_stop_before_switch(env, tmp_path, monkeypatch):  # noqa: F811
    from test_site_apply import _tree
    from mmw.site import apply as apply_mod
    cfg, home, root, bundle = _delta_site(env, tmp_path)
    before = _tree(root)
    real = apply_mod.members_of

    import threading
    gate = threading.Event()

    def slow(*a, **kw):                 # the stop lands while the bundle is still arriving
        gate.wait(30)
        return real(*a, **kw)

    async def check(app, pilot):
        await _choose(app, pilot, bundle)
        monkeypatch.setattr(apply_mod, "members_of", slow)   # the apply's read, not the review's
        app.screen.query_one("#btn-review-go").press()
        await until(pilot, lambda: job_named(app, "ApplyRun")
                    and job_view(app).query("#btn-run-stop"))
        page = job_view(app)
        await stop_job(pilot, app)
        await until(pilot, lambda: page._stop.is_set())
        gate.set()
        await until(pilot, lambda: page.finished)
        assert "stopped" in run_done(app)
    _run(home, check)
    assert _tree(root) == before


def test_tui_c_signs(env, tmp_path):  # noqa: F811
    from mmw.site import certs as C
    from mmw.site.apply import apply_bundle
    from test_site_apply import _bundle
    cfg, net, md, home, root = env
    apply_bundle(home, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), say=lambda *a: None)
    crt, key = C.make_ca(tmp_path / "ca", "Lab CA", None)
    C.load_ca(crt, key, None)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        await to_section(pilot, app, "serving")                    # certificates are in Serving
        await pilot.press("c")
        await until(pilot, lambda: "signed" in str(app.screen.query_one("#page-status").render()))
    _run(home, check)
    assert (root / ".mmw/tls/mirror.crt").exists()



# ── cards, detail and buttons ────────────────────────────────────────────────

def test_cards_show_root_versions_and_size(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        card = next(c for c in _cards(app) if c.startswith("a\n"))
        assert "3 points" in card and ("B" in card)                # its hostname is in the detail
    _run(home, check)


def test_detail_says_where_what_and_how_much(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        detail = lambda: str(app.screen.query_one("#site-detail").render())  # noqa: E731
        await until(pilot, lambda: "root" in detail() and "kept" in detail())
        for word in ("hostname", "serving", "state", "https", "last apply"):
            assert word in detail()
    _run(home, check)


def test_buttons_reach_the_actions(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        for b in ("serve", "forward", "hold", "delete", "changes", "page-more"):
            assert app.screen.query(f"#btn-{'site-' if b != 'page-more' else ''}{b}"), b
        assert "clean_up" in type(app.screen).MORE                 # under More…
        await pilot.press("2")                                     # applying is in Bundles
        await until(pilot, lambda: app.current_mode == "bundles" and app.screen.query("#btn-bundles-apply"))
        assert app.screen.query_one("#btn-bundles-apply").variant == "primary"
        app.screen.query_one("#btn-bundles-apply").press()
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage")
    _run(home, check)


def test_history_still_loads_when_a_root_cannot_say_its_details(env, tmp_path, monkeypatch):  # noqa: F811
    # An older mmw over ssh has no `details` verb.
    from mmw.site.mset import LocalRoot
    cfg, home, root, _ = _three(env, tmp_path)

    def older(self):
        raise ValueError("unknown verb 'details'")
    monkeypatch.setattr(LocalRoot, "details", older)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        await until(pilot, lambda: len(_rows(app, "site-history")) >= 1)
        assert "serving" in str(app.screen.query_one("#site-detail").render())
    _run(home, check)


def test_version_buttons_are_on_screen_at_80x24(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        await until(pilot, lambda: len(_rows(app, "site-history")) == 4)
        await until(pilot, lambda: "last apply" in str(app.screen.query_one("#site-detail").render()))

        def fits():                     # once the filled-in detail has been laid out
            split = app.screen.query_one("#site-split").region
            buttons = [app.screen.query_one(f"#btn-site-{b}").region for b in ("serve", "forward", "hold", "delete")]
            return (all(b.height == 1 and b.bottom <= split.bottom for b in buttons)
                    and app.screen.query_one("#site-history").region.height >= 4)
        await until(pilot, fits)
    _run(home, check, size=(80, 24))


def _detail_plain(states, repo, rows, details):
    from textual.content import Content
    from mmw.tui.site.home import SiteHomePage
    page = SiteHomePage()
    page._states = states
    return Content.from_markup(page._detail_text(repo, rows, details)).plain


def test_detail_shows_brackets_in_names_and_paths():
    from types import SimpleNamespace
    s = SimpleNamespace(repo="r", label="mirror [eu]", held=False, serving=None, bases=["x.org/[a]"])
    plain = _detail_plain([s], "r", [], {"root": "oak", "location": "/srv/[Mirror]\\", "https": "signed [by CA]"})
    for text in ("mirror [eu]", "/srv/[Mirror]\\", "signed [by CA]"):
        assert text in plain, plain


def test_detail_says_held_with_no_versions_kept():
    from types import SimpleNamespace
    s = SimpleNamespace(repo="r", label="r", held=True, serving=None, bases=[])
    assert "held" in _detail_plain([s], "r", [], {})


def test_a_failed_reload_keeps_where_each_repository_lives(env, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.mset import LocalRoot
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        before = dict(app.screen._root_of)

        def down(self, repo):
            raise OSError("root went away")
        monkeypatch.setattr(LocalRoot, "history", down)
        app.screen.action_refresh()
        await until(pilot, lambda: "went away" in str(app.screen.query_one("#page-status").render()))
        assert app.screen._root_of == before and before
    _run(home, check)


def test_actions_wait_while_one_is_running(env, tmp_path, monkeypatch):  # noqa: F811
    import threading
    from textual.widgets import Button
    cfg, home, root, _ = _three(env, tmp_path)
    go = threading.Event()
    calls = []

    def slow(mset, path):
        calls.append(path)
        go.wait(20)
        return "new root x"
    monkeypatch.setattr(ops, "add_root", slow)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        page = await to_section(pilot, app, "mirror")
        page.add_root_path("lnxp005:/data")
        await until(pilot, lambda: "Adding root" in str(page.query_one("#page-status").render()))
        await until(pilot, lambda: page.query_one("#btn-mirror-move", Button).disabled)
        assert not page.check_action("move", ())
        page.query_one("#btn-mirror-add-root", Button).press()
        await pilot.pause()
        go.set()
        await until(pilot, lambda: not page.query_one("#btn-mirror-move", Button).disabled)
        assert calls == ["lnxp005:/data"]
    _run(home, check)


def test_serve_bundle_from_the_home(env, tmp_path, monkeypatch):  # noqa: F811
    import itertools
    from textual.widgets import Select
    from mmw.core import snapshots as _snaps
    days = itertools.count(1)
    monkeypatch.setattr(_snaps, "now_stamp", lambda: f"202610{next(days):02d}T120000Z")
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        await pilot.press("2")
        await until(pilot, lambda: app.current_mode == "bundles" and app.screen.is_mounted)
        await pilot.press("b")
        await until(pilot, lambda: type(app.screen).__name__ == "ServeBundlePage" and app.screen.query("#bundle-pick"))
        pick = app.screen.query_one("#bundle-pick", Select)
        labels = [str(p) for p, _v in pick._options]
        assert "01 Oct" in labels[-1] and "2 repositories" in labels[-1]   # oldest last; it brought a and b
        pick.value = next(v for _p, v in pick._options if str(v).startswith("20261001T120000Z"))
        app.screen.query_one("#btn-bundle-go").press()
        await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog" and app.screen.query("#confirm"))
        details = str(app.screen.query_one("#confirm-details Label").render())
        assert "files 2026-10-03 → 2026-10-01" in details and "already as it was then" in details
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "SwitchRun"))
        assert "As of the 01 Oct" in job_view(app).TITLE
        await _ran(app, pilot, "SwitchRun")
        await until(pilot, lambda: any(r[0] == "a" and r[1].startswith("▶ 01 Oct") for r in _rows(app, "site-repos")))
    _run(home, check)


def test_page_buttons_fit_the_action_bar_at_80(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)

        def fits():
            bar = app.screen.query_one("#page-actions").region
            buttons = [b.region for b in app.screen.query("#page-actions Button")]
            return buttons and all(b.width > 0 and b.right <= bar.right for b in buttons)
        await until(pilot, fits)
        assert app.screen.query_one("#btn-site-delete")
        assert app.screen.query_one("#page-status").region.width >= len("2 repositories")
    _run(home, check, size=(80, 24))


def test_bundles_are_told_apart_by_year_and_time():
    import time
    from mmw.tui.site.home import _bundle_when
    this = time.gmtime().tm_year
    stamps = [f"{this}1028T150000Z", f"{this}1028T090000Z", f"{this - 1}1028T120000Z"]
    assert _bundle_when(stamps[0], stamps) == "28 Oct 15:00"
    assert _bundle_when(stamps[2], stamps) == f"28 Oct {this - 1}"
    assert _bundle_when(f"{this}1001T120000Z", stamps) == "01 Oct"


def test_a_failed_action_reloads_what_did_happen(env, tmp_path):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        page = app.screen

        first = nth(home, "a", 1)

        def half(repo):
            ops.serve(home, repo, first)             # one change lands…
            raise OSError("then the lock was held")  # …and the next is refused
        page._act("never said", half, "a")
        await until(pilot, lambda: "lock was held" in str(page.query_one("#page-status").render()))
        await until(pilot, lambda: any(r[0] == "a" and "pinned" in r[1] for r in _rows(app, "site-repos")))
    _run(home, check)


def _no_mmw_there(monkeypatch, tmp_path, *, installer: bool):
    """ops.add_root meets a host without mmw once; an installer beside a recent bundle, or none."""
    from mmw.core.runtime import mmw_version
    from mmw.site import ssh
    from mmw.tui.site import apply_flow
    bundle = tmp_path / "carried" / "oak-20261101T000000Z.tar"
    bundle.parent.mkdir()
    bundle.write_bytes(b"bundle")
    tar = bundle.parent / f"mmw-{mmw_version()}-x86_64.tar"
    if installer:
        tar.write_bytes(b"installer")
    calls, installs = [], []

    def add_root(mset, path):
        calls.append(path)
        if not installs:
            raise ssh.RemoteMmw("mmw isn't installed on nas — carry …", reason="mmw isn't installed on nas",
                                installable=True)
        return "new root data at nas:/data"
    monkeypatch.setattr(ops, "add_root", add_root)
    monkeypatch.setattr(ssh, "remote_arch", lambda host: "x86_64")
    monkeypatch.setattr(ssh, "install_remote", lambda host, t, progress=None: installs.append((host, t)))
    monkeypatch.setattr(apply_flow, "recent_paths", lambda: [str(bundle)])
    return tar, calls, installs


def test_add_root_offers_to_install_mmw_there(env, tmp_path, monkeypatch):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)
    tar, calls, installs = _no_mmw_there(monkeypatch, tmp_path, installer=True)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        page = await to_section(pilot, app, "mirror")
        page.add_root_path("nas:/data")
        await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog"
                    and app.screen.query("#confirm-details Label"))
        assert str(app.screen.query_one("#confirm-title").render()) == "Install mmw on nas?"
        assert tar.name in str(app.screen.query_one("#confirm-details Label").render())
        app.screen.query_one("#confirm").press()
        await _ran(app, pilot, "InstallRun")
        await until(pilot, lambda: "new root data" in str(page.query_one("#page-status").render()))
        assert installs == [("nas", tar)] and calls == ["nas:/data", "nas:/data"]
    _run(home, check)


def test_without_an_installer_beside_a_bundle_it_asks_for_one(env, tmp_path, monkeypatch):  # noqa: F811
    cfg, home, root, _ = _three(env, tmp_path)
    tar, calls, installs = _no_mmw_there(monkeypatch, tmp_path, installer=False)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        page = await to_section(pilot, app, "mirror")
        page.add_root_path("nas:/data")
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage" and app.screen.query("#path-tree"))
        assert "nas" in app.screen.TITLE
        wrong = tmp_path / "mmw-0.1.0-x86_64.tar"
        wrong.write_bytes(b"old")
        app.screen.dismiss(str(wrong))
        await until(pilot, lambda: "isn't an installer for nas" in str(page.query_one("#page-status").render()))
        assert installs == []
    _run(home, check)


def test_a_root_says_where_it_is():
    from mmw.tui.site.home import where
    assert where("sam-server-remote:/12-tb/mirrors") == "on sam-server-remote · /12-tb/mirrors"
    assert where("sam@nas:/data") == "on sam@nas · /data"
    assert where("/mnt/oak") == "/mnt/oak"


def test_move_lists_each_root_with_where_it_is():
    from textual.app import App
    from textual.widgets import Select
    from mmw.tui.site.home import MoveRootPage

    class Harness(App):
        def on_mount(self):
            self.push_screen(MoveRootPage("a", "oak", [("oak", "/mnt/oak"),
                                                      ("nas", "sam-server-remote:/12-tb/mirrors")]))

    async def go():
        app = Harness()
        async with app.run_test() as pilot:
            await until(pilot, lambda: app.screen.query("#move-root"))
            labels = [str(p) for p, _v in app.screen.query_one("#move-root", Select)._options]
            assert labels == ["oak — /mnt/oak", "nas — on sam-server-remote · /12-tb/mirrors"]
            assert "/mnt/oak" in app.screen.subtitle
    asyncio.run(go())
