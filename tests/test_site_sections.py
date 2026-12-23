"""`mmw site manage` laid out like `mmw manage`: six sections in a sidebar,
the same with no mirror, an adopted one (no network, no bundle ever) and one
a bundle made — nothing assumes a bundle arrived."""
import asyncio

import pytest
from textual.widgets import Input, Static
from typer.testing import CliRunner

from apt_tree import make_tree
from mmw import cli
from test_site_apply import env  # noqa: F401
from test_dry_run_totals import two_mirrors  # noqa: F401
from waiting import until

SIDEBAR = ["1 Repositories", "2 Bundles", "3 Mirror", "4 Serving", "5 Activity", "6 Settings"]
MODES = ["repositories", "bundles", "mirror", "serving", "activity", "settings"]


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *args])


@pytest.fixture
def no_mirror(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return None


@pytest.fixture
def mirror_folder(tmp_path, monkeypatch):
    """A machine with no mirror opened, and the mirror folder it has."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian", day=1)
    return mirror


@pytest.fixture
def adopted(mirror_folder):
    """Adopted in place: network None, no `settings` meta, no bundle ever."""
    r = run("adopt", str(mirror_folder), "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    from mmw.site.mset import open_set
    return open_set()


@pytest.fixture
def bundled(env):  # noqa: F811
    """A mirror a bundle made."""
    from mmw.site.apply import apply_bundle
    from mmw.site.mset import open_set
    from test_site_apply import _bundle
    cfg, net, md, home, root = env
    apply_bundle(home, str(_bundle(cfg, net, md, root.parent / "1", from_ref=None)), say=lambda *a: None)
    return open_set()


@pytest.fixture(params=["no_mirror", "adopted", "bundled"])
def start(request):
    return request.getfixturevalue(request.param)


def _app(mset):
    from mmw.tui.site.app import SiteApp
    return SiteApp(mset)


def _run(mset, check, size=(120, 40)):
    async def go():
        app = _app(mset)
        async with app.run_test(size=size) as pilot:
            await until(pilot, lambda: app.current_mode == "repositories"
                        and type(app.screen).__name__ == "SiteHomePage" and app.screen.is_mounted)
            await check(app, pilot)
        return app
    return asyncio.run(go())


def _text(app, selector) -> str:
    return str(app.screen.query_one(selector, Static).render())


def _status(app) -> str:
    return _text(app, "#page-status")


# ── Task 3: the frame ────────────────────────────────────────────────────────

def test_six_sections_in_order(start):
    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query(".section-link"))
        assert [str(link.render()) for link in app.screen.query(".section-link")] == SIDEBAR
    _run(start, check)


def test_keys_reach_every_section(start):
    async def check(app, pilot):
        for key, mode in zip("123456", MODES):
            await pilot.press(key)
            await until(pilot, lambda: app.current_mode == mode and app.screen.is_mounted)
            await pilot.pause(0.1)
            assert app.return_code is None
            assert "Traceback" not in _status(app)
    _run(start, check)


def test_no_mirror_offers_the_ways_in(no_mirror):
    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query("#start-upgrade"))
        adopt = app.screen.query_one("#start-upgrade")
        assert str(adopt.label) == "Adopt a mirror you have…" and adopt.variant == "primary"
        assert app.screen.query("#start-apply") and app.screen.query("#start-open")
        assert not app.screen.query_one("#site-split").display
    _run(no_mirror, check)


async def adopt_from_ways_in(app, pilot, folder):
    app.screen.query_one("#start-upgrade").press()
    await until(pilot, lambda: type(app.screen).__name__ == "AdoptPage" and app.screen.query("#adopt-path"))
    app.screen.query_one("#adopt-path", Input).value = str(folder)
    app.screen.query_one("#btn-adopt-look").press()
    await until(pilot, lambda: "in place" in str(app.screen.query_one("#adopt-report").render()))
    app.screen.query_one("#btn-adopt-go").press()


def test_first_adopt_opens_the_mirror_in_every_section(mirror_folder):
    """Review Focus 4: afterwards every section shows the new mirror."""
    from site_jobs import wait_job

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query("#start-upgrade"))
        await adopt_from_ways_in(app, pilot, mirror_folder)
        view = await wait_job(pilot, app, "AdoptRun")
        assert view.succeeded
        await until(pilot, lambda: app.mset is not None)
        await pilot.press("1")
        await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage" and app.screen.query("#site-repos")
                    and app.screen.query_one("#site-repos").row_count == 1)
        await pilot.press("3")
        await until(pilot, lambda: app.current_mode == "mirror" and "main" in body_text(app))
    _run(None, check)


def body_text(app) -> str:
    """Everything the page body says: its lines and its tables' cells."""
    from textual.widgets import DataTable
    body = app.screen.query_one("#page-body")
    parts = [str(w.render()) for w in body.query(Static)]
    for t in body.query(DataTable):
        parts += [str(c) for i in range(t.row_count) for c in t.get_row_at(i)]
    return "\n".join(parts)


# ── Task 4: jobs run in Activity ────────────────────────────────────────────

def _blocking_view():
    """A job that runs until told to stop (or released)."""
    import threading

    from mmw.tui.site.run_view import RunView

    class Blocking(RunView):
        TITLE = "Blocking"
        STOP_NOTE = "stopping leaves everything as it was"

        def __init__(self):
            super().__init__(None, [("x", "x")])
            self.release = threading.Event()

        def job(self, progress, stop):
            while not (stop.is_set() or self.release.is_set()):
                stop.wait(0.05)
            return "ok"

        def _done(self, result):
            self.query_one("#run-done", Static).update(f"done {result}")
            self._finish()
    return Blocking()


def test_a_job_runs_in_activity_and_you_can_leave(adopted):
    from site_jobs import job_named, job_view, wait_job

    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await pilot.press("v")
        await until(pilot, lambda: type(app.screen).__name__ == "VerifyPickPage"
                    and app.screen.query("#btn-verify-served"))
        app.screen.query_one("#btn-verify-served").press()
        await until(pilot, lambda: app.current_mode == "activity" and job_named(app, "ActionRun"))
        view = job_view(app)
        await pilot.press("1")
        await until(pilot, lambda: app.current_mode == "repositories"
                    and type(app.screen).__name__ == "SiteHomePage")
        await pilot.press("5")
        await until(pilot, lambda: app.current_mode == "activity")
        await wait_job(pilot, app, "ActionRun")
        assert job_view(app) is view
        log = app.screen.query_one("#activity-log", Static)
        await until(pilot, lambda: "Verifying" in str(log.render()))
    _run(adopted, check)


def test_second_job_is_refused(adopted):
    """Review Focus 3."""
    from site_jobs import job_view

    async def check(app, pilot):
        first = _blocking_view()
        assert app.start_job(first)
        await until(pilot, lambda: app.current_mode == "activity" and first.is_mounted and first.running)
        await pilot.press("2")
        await until(pilot, lambda: app.current_mode == "bundles")
        second = _blocking_view()
        assert not app.start_job(second)
        await until(pilot, lambda: any("see Activity" in str(n.message) for n in app._notifications))
        assert app.current_mode == "bundles"
        assert job_view(app) is first and first.running and not second.is_mounted
        first.release.set()
        await until(pilot, lambda: first.finished)
    _run(adopted, check)


def test_quit_during_a_site_job_asks(adopted):
    """Review Focus 2."""
    from mmw.tui.ui.dialog import ConfirmDialog
    view = _blocking_view()

    async def check(app, pilot):
        app.start_job(view)
        await until(pilot, lambda: view.is_mounted and view.running)
        await pilot.press("q")
        await until(pilot, lambda: isinstance(app.screen, ConfirmDialog))
        body = " ".join(str(w.render()) for w in app.screen.query(Static))
        assert view.STOP_NOTE in body
        app.screen.dismiss(True)
        await until(pilot, lambda: app.return_code is not None or not app.is_running)
    _run(adopted, check)
    assert view._stop.is_set()


def test_running_job_on_the_sidebar(adopted):
    async def check(app, pilot):
        view = _blocking_view()
        app.start_job(view)
        await until(pilot, lambda: view.is_mounted and view.running)
        await until(pilot, lambda: str(app.screen.query_one("#nav-activity", Static).render())
                    .startswith("5 Activity ▸"))
        view.release.set()
        await until(pilot, lambda: view.finished)
        await until(pilot, lambda: str(app.screen.query_one("#nav-activity", Static).render()) == "5 Activity")
    _run(adopted, check)


def test_a_finished_job_clears_its_link_at_once(adopted):
    """Not at the sidebar's next tick: the moment the job ends."""
    async def check(app, pilot):
        view = _blocking_view()
        app.start_job(view)
        await until(pilot, lambda: str(app.screen.query_one("#nav-activity", Static).render())
                    .startswith("5 Activity ▸"))
        view.release.set()
        await until(pilot, lambda: view.finished)
        assert str(app.screen.query_one("#nav-activity", Static).render()) == "5 Activity"
    _run(adopted, check)


def test_a_job_that_fails_as_it_is_shown_is_not_left_running(adopted, monkeypatch):
    """Mounted (so its on_mount said running), then the start failed: it
    leaves the jobs not running, and its link never reads as running."""
    from mmw.tui.site.activity import ActivitySection
    shown = ActivitySection.show

    async def failing(self, view, on_done=None):
        await shown(self, view, on_done)
        raise RuntimeError("boom")
    monkeypatch.setattr(ActivitySection, "show", failing)

    async def check(app, pilot):
        view = _blocking_view()
        app.start_job(view)
        await until(pilot, lambda: "didn't start: boom" in str(app.screen.query_one("#page-status").render()))
        assert not view.running and "activity" not in app.jobs
        assert str(app.screen.query_one("#nav-activity", Static).render()) == "5 Activity"
        view.release.set()
    _run(adopted, check)


def test_stop_asks_first(adopted):
    from mmw.tui.ui.dialog import ConfirmDialog

    async def check(app, pilot):
        view = _blocking_view()
        app.start_job(view)
        await until(pilot, lambda: view.is_mounted and view.running)
        view.query_one("#btn-run-stop").press()
        await until(pilot, lambda: isinstance(app.screen, ConfirmDialog))
        assert not view._stop.is_set()
        app.screen.dismiss(True)
        await until(pilot, lambda: view.finished)
    _run(adopted, check)


def test_close_shows_idle_and_the_log(adopted):
    async def check(app, pilot):
        view = _blocking_view()
        app.start_job(view)
        await until(pilot, lambda: view.is_mounted and view.running)
        view.release.set()
        await until(pilot, lambda: view.finished)
        view.query_one("#btn-run-close").press()
        await until(pilot, lambda: app.screen.query_one("#activity-idle").display and not view.display)
        assert "Blocking" in str(app.screen.query_one("#activity-log", Static).render())
    _run(adopted, check)


def test_starting_a_job_leaves_no_page_behind(env, tmp_path):  # noqa: F811
    """Review Focus 1: the review page is gone before the job switches to Activity."""
    from mmw.site.mset import open_set
    from site_jobs import wait_job
    from test_site_tui import _delta_site, _review_and_go
    _cfg, _home, _root, bundle = _delta_site(env, tmp_path)

    async def check(app, pilot):
        await _review_and_go(app, pilot, bundle)
        await wait_job(pilot, app, "ApplyRun")
        await pilot.press("1")
        await until(pilot, lambda: app.current_mode == "repositories")
        assert type(app.screen).__name__ == "SiteHomePage" and len(app.screen_stack) == 1
    _run(open_set(), check)


# ── Task 5: Bundles ──────────────────────────────────────────────────────────

def _table(app, table_id):
    from textual.widgets import DataTable
    t = app.screen.query_one(f"#{table_id}", DataTable)
    return [tuple(str(c) for c in t.get_row_at(i)) for i in range(t.row_count)]


async def _to(pilot, app, key, mode):
    await pilot.press(key)
    await until(pilot, lambda: app.current_mode == mode and app.screen.is_mounted)


def test_bundles_lists_what_arrived(bundled):
    from mmw.tui.site.home import _bundle_when
    stamps = bundled.roots[0].details()["applied"]
    assert len(stamps) == 1

    async def check(app, pilot):
        await _to(pilot, app, "2", "bundles")
        await until(pilot, lambda: len(_table(app, "bundles-arrived")) == 1)
        when, network, _label, changed = _table(app, "bundles-arrived")[0]
        assert when == _bundle_when(stamps[0], stamps) and changed == "2" and network == bundled.network
        for b in ("#btn-bundles-apply", "#btn-bundles-as-of", "#btn-bundles-send"):
            assert app.screen.query_one(b).display
    _run(bundled, check)


def test_bundles_on_an_adopted_mirror(adopted):
    async def check(app, pilot):
        await _to(pilot, app, "2", "bundles")
        await until(pilot, lambda: "No bundle has arrived yet." in _text(app, "#bundles-none"))
        assert _table(app, "bundles-arrived") == []
        for b in ("#btn-bundles-apply", "#btn-bundles-as-of", "#btn-bundles-send"):
            assert app.screen.query_one(b).display
        await pilot.press("b")
        await until(pilot, lambda: "no bundle has arrived yet" in _status(app).lower())
    _run(adopted, check)


def test_bundles_with_no_mirror_offers_only_apply(no_mirror):
    async def check(app, pilot):
        await _to(pilot, app, "2", "bundles")
        await until(pilot, lambda: "applying a bundle makes one" in _text(app, "#bundles-none"))
        assert app.screen.query_one("#btn-bundles-apply").display
        assert not app.screen.query_one("#btn-bundles-as-of").display
        assert not app.screen.query_one("#btn-bundles-send").display
    _run(no_mirror, check)


def test_apply_from_bundles_runs_in_activity(env, tmp_path):  # noqa: F811
    from mmw.site.mset import open_set
    from site_jobs import wait_job
    from test_site_tui import _delta_site, _review_and_go
    _cfg, _home, _root, bundle = _delta_site(env, tmp_path)

    async def check(app, pilot):
        await _review_and_go(app, pilot, bundle)
        await wait_job(pilot, app, "ApplyRun")
        await pilot.press("2")
        # Two test bundles made in one second share a stamp: as many rows as the mirror recorded.
        applied = app.mset.roots[0].details()["applied"]
        await until(pilot, lambda: app.current_mode == "bundles" and len(app.screen_stack) == 1
                    and len(_table(app, "bundles-arrived")) == len(applied))
    _run(open_set(), check)


# ── Task 6: Mirror ───────────────────────────────────────────────────────────

def test_mirror_lists_roots_and_space(adopted, mirror_folder):
    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await until(pilot, lambda: len(_table(app, "mirror-roots")) == 1)
        name, state, location, hosts, free = _table(app, "mirror-roots")[0]
        assert name == "main" and location == str(mirror_folder)
        assert "deb.debian.org" in hosts and free and state == "here"
        await until(pilot, lambda: "main" in _text(app, "#mirror-space"))
        for b in ("#btn-mirror-adopt", "#btn-mirror-add-root", "#btn-mirror-move", "#btn-mirror-verify"):
            assert app.screen.query(b), b
        assert app.screen.query_one("#btn-mirror-adopt").variant == "primary"
    _run(adopted, check)


def test_mirror_section_with_a_missing_root(adopted, tmp_path):
    """Review Focus 5: a root gone shows why, and nothing raises."""
    import shutil

    from mmw.site import ops
    from mmw.site.mset import open_set
    second = tmp_path / "second"
    ops.add_root(adopted, str(second))
    shutil.rmtree(second)
    mset = open_set()
    assert mset.missing

    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await until(pilot, lambda: len(_table(app, "mirror-roots")) == 2)
        gone = next(r for r in _table(app, "mirror-roots") if r[0] != "main")
        assert gone[1].startswith("MISSING — ")          # beside its name: seen at 80 columns
        assert app.return_code is None
    _run(mset, check)


def test_mirror_with_no_mirror_offers_adopt_and_open(no_mirror):
    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await until(pilot, lambda: app.screen.query("#start-upgrade"))
        assert app.screen.query("#start-open") and not app.screen.query("#start-apply")
        assert not app.screen.query_one("#mirror-roots").display
    _run(no_mirror, check)


def test_verify_from_mirror_runs_in_activity(adopted):
    from site_jobs import wait_job

    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await pilot.press("v")
        await until(pilot, lambda: type(app.screen).__name__ == "VerifyPickPage"
                    and app.screen.query("#btn-verify-served"))
        app.screen.query_one("#btn-verify-served").press()
        view = await wait_job(pilot, app, "ActionRun")
        assert view.succeeded
        await _to(pilot, app, "3", "mirror")
        assert len(app.screen_stack) == 1
    _run(adopted, check)


# ── Task 7: Serving ──────────────────────────────────────────────────────────

def test_serving_shows_the_same_facts(adopted):
    async def check(app, pilot):
        await _to(pilot, app, "4", "serving")
        await until(pilot, lambda: "deb.debian.org" in body_text(app))
        text = body_text(app)
        assert "https: off" in text and "nginx: changed " in text
        assert "No CA yet" in _text(app, "#serving-ca")
        assert app.screen.query_one("#btn-serving-certs").variant == "primary"
        assert app.screen.query("#btn-serving-keys")
        assert "local_update" in type(app.screen).MORE
    _run(adopted, check)


def test_serving_with_no_mirror(no_mirror):
    async def check(app, pilot):
        await _to(pilot, app, "4", "serving")
        await until(pilot, lambda: "No mirror" in body_text(app))
    _run(no_mirror, check)


# ── Task 8: Settings; every old action reachable ─────────────────────────────

def test_settings_section_saves(adopted):
    async def check(app, pilot):
        await _to(pilot, app, "6", "settings")
        await until(pilot, lambda: app.screen.query("#set-keep"))
        app.screen.query_one("#set-keep").value = "3"
        app.screen.query_one("#btn-set-save").press()
        await until(pilot, lambda: "the newest 3" in _status(app))
        assert app.current_mode == "settings" and len(app.screen_stack) == 1
        from mmw.core.runtime import mmw_version
        assert _text(app, "#settings-mmw") == f"mmw {mmw_version()}"
    _run(adopted, check)
    out = run("settings").output
    assert "keeps the newest 3" in out, out


def test_settings_with_no_mirror(no_mirror):
    async def check(app, pilot):
        await _to(pilot, app, "6", "settings")
        await until(pilot, lambda: "No mirror" in _text(app, "#settings-none"))
        assert not app.screen.query("#set-keep")
    _run(no_mirror, check)


def test_s_opens_settings(adopted):
    async def check(app, pilot):
        await pilot.press("s")
        await until(pilot, lambda: app.current_mode == "settings")
    _run(adopted, check)


# Every action of the old home page (dev before this change: SiteHomePage's
# BINDINGS and MORE), and the section that has it now.
OLD_HOME_ACTIONS = [
    ("serve", "repositories"), ("forward", "repositories"), ("hold", "repositories"),
    ("delete", "repositories"), ("apply", "bundles"), ("adopt", "mirror"), ("clean_up", "repositories"),
    ("add_root", "mirror"), ("serve_bundle", "bundles"), ("export", "bundles"), ("move", "mirror"),
    ("certs", "serving"), ("tidy", "mirror"), ("packages", "repositories"), ("signing_keys", "serving"),
    ("local_update", "serving"), ("combine", "repositories"), ("merge_into", "repositories"),
    ("settings", "settings"), ("suite_settings", "repositories"), ("check_signatures", "mirror"),
    ("adopted", "mirror"), ("verify", "mirror"), ("changes", "repositories"), ("find", "repositories"),
    ("label", "repositories"), ("refresh", "repositories"),
]


@pytest.mark.parametrize("action,mode", OLD_HOME_ACTIONS)
def test_every_old_home_action_still_reachable(action, mode):
    from mmw.tui.site.app import SiteApp
    page = SiteApp.MODES[mode]
    if action == "settings":
        assert page.__name__ == "SettingsSection"
        assert any(b.key == "s" and b.action == "section('settings')" for b in SiteApp.BINDINGS)
        return
    assert callable(getattr(page, f"action_{action}", None)), f"{page.__name__} has no action_{action}"
    # Changes is the history pane's own button (#btn-site-changes); Find, its own box (and in More…).
    buttons = set(getattr(page, "_BUTTONS", {}).values())
    assert action in buttons or action in page.MORE or any(
        b.action == action and b.show for b in page.BINDINGS) or action == "changes", \
        f"{action}: no button, footer key or More… entry in {page.__name__}"


# ── review fixes ─────────────────────────────────────────────────────────────

def test_a_root_added_in_mirror_shows_everywhere(adopted, tmp_path):
    """Adding a root changes the set on disk: Mirror and Serving read it again."""
    async def check(app, pilot):
        page = await _to_mirror(pilot, app)
        page.add_root_path(str(tmp_path / "second"))
        await until(pilot, lambda: len(_table(app, "mirror-roots")) == 2)
        assert len(app.mset.roots) == 2
        await _to(pilot, app, "4", "serving")
        await until(pilot, lambda: str(tmp_path / "second") in body_text(app))
    _run(adopted, check)


async def _to_mirror(pilot, app):
    await _to(pilot, app, "3", "mirror")
    await until(pilot, lambda: len(_table(app, "mirror-roots")) >= 1)
    return app.screen


def test_quit_during_a_job_that_cant_stop_says_it_finishes_first(adopted):
    from mmw.tui.ui.dialog import ConfirmDialog
    view = _blocking_view()
    view.STOP_NOTE = ""
    view.started = lambda: setattr(view.query_one("#btn-run-stop"), "disabled", True)

    async def check(app, pilot):
        app.start_job(view)
        await until(pilot, lambda: view.is_mounted and view.running)
        await pilot.press("q")
        await until(pilot, lambda: isinstance(app.screen, ConfirmDialog))
        body = " ".join(str(w.render()) for w in app.screen.query(Static))
        assert "can't stop part-way" in body and "once it has finished" in body
        app.screen.dismiss(False)
        await pilot.pause()
        view.release.set()
        await until(pilot, lambda: view.finished)
    _run(adopted, check)
