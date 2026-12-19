"""The far-side TUI says a database failure in the CLI's words, with its fix."""
import sqlite3

from textual.widgets import DataTable

from mmw.site.mset import LocalRoot
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_tui import _run, _three, env  # noqa: F401
from waiting import until


def test_a_database_failure_in_a_page_action_is_said_with_its_fix(env, tmp_path, monkeypatch):  # noqa: F811
    cfg, home_dir, root, _ = _three(env, tmp_path)

    def fail(self, repo):
        raise sqlite3.OperationalError("attempt to write a readonly database")
    monkeypatch.setattr(LocalRoot, "hold", fail)

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query_one("#site-repos", DataTable).row_count == 2)
        home = app.screen
        home.query_one("#site-repos", DataTable).move_cursor(row=0)
        await until(pilot, lambda: home.selected_repo() is not None)
        home.action_hold()
        await until(pilot, lambda: "the site database failed" in str(home.query_one("#page-status").render()))
        said = str(home.query_one("#page-status").render())
        assert "check its disk and permissions" in said, said
    _run(home_dir, check)


def test_a_cancelled_plan_never_posts_its_dialog_over_the_newer_one(env, tmp_path, monkeypatch):  # noqa: F811
    """Two quick presses during a slow plan: the first worker is cancelled
    (its thread can't be stopped), and its answer must not open a dialog."""
    import threading

    from site_points import nth
    from test_site_tui_audit import _pick_version
    from mmw.tui.ui.dialog import ConfirmDialog
    cfg, home_dir, root, _ = _three(env, tmp_path)
    gate = threading.Event()
    started = []
    real = LocalRoot.serve_preview

    def slow(self, key, when, track=None):
        started.append(when)
        gate.wait(20)
        return real(self, key, when, track)
    monkeypatch.setattr(LocalRoot, "serve_preview", slow)

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query_one("#site-repos", DataTable).row_count == 2)
        home = await _pick_version(app, pilot, "a", nth(home_dir, "a", 1))
        home.action_serve()
        await until(pilot, lambda: len(started) == 1)
        home = await _pick_version(app, pilot, "a", nth(home_dir, "a", 2))
        home.action_serve()
        await until(pilot, lambda: len(started) == 2)
        gate.set()
        await until(pilot, lambda: isinstance(app.screen, ConfirmDialog))
        await pilot.pause(0.5)                       # the cancelled one would land by now
        assert [type(s).__name__ for s in app.screen_stack].count("ConfirmDialog") == 1, app.screen_stack
    _run(home_dir, check)
