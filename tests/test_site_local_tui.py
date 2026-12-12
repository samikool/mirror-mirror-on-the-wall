"""Local instances from the far-side TUI: Mirror → Local instances… lists what
`mmw site local list` shows, and adds, removes and updates them through the
same command functions as the CLI."""
import asyncio

import pytest
from textual.widgets import DataTable, Static
from typer.testing import CliRunner

from mmw import cli
from test_layers import lab  # noqa: F401
from test_site_layers import site  # noqa: F401
from test_site_local import instance, pytestmark  # noqa: F401
from waiting import until


@pytest.fixture
def opened(site, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from mmw.site import recents
    from mmw.site.mset import open_set
    recents.remember(str(site.root))                 # opened on this machine, as `mmw site open` does
    return site, open_set()


def local_cli(site, *args):  # noqa: F811
    return CliRunner().invoke(cli.app, ["site", "local", *args, "--root", str(site.root)])


def _run(mset, check):
    async def go():
        from mmw.tui.site.app import SiteApp
        app = SiteApp(mset)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: app.current_mode == "repositories" and app.screen.is_mounted)
            await check(app, pilot)
    asyncio.run(go())


def _status(app) -> str:
    return str(app.screen.query_one("#page-status", Static).render())


async def _local_page(app, pilot):
    from site_jobs import to_section
    mirror = await to_section(pilot, app, "mirror")
    await until(pilot, lambda: mirror.query("#btn-mirror-local") and mirror.query_one("#btn-mirror-local").display)
    mirror.query_one("#btn-mirror-local").press()
    await until(pilot, lambda: type(app.screen).__name__ == "LocalInstancesPage" and app.screen.is_mounted
                and not app.screen.reading)
    return app.screen


def _rows(page) -> list[tuple[str, str]]:
    t = page.query_one("#local-table", DataTable)
    return [tuple(str(c) for c in t.get_row_at(i)) for i in range(t.row_count)]


def test_cli_refuses_a_folder_that_isnt_an_instance(site, tmp_path):  # noqa: F811
    r = local_cli(site, "add", str(tmp_path / "nothing"), "-n", "local")
    assert r.exit_code == 1 and "no mmw instance at" in r.output


def test_no_instances_says_so_and_offers_add(opened):
    s, mset = opened

    async def check(app, pilot):
        page = await _local_page(app, pilot)
        assert "No local instances." in str(page.query_one("#local-none", Static).render())
        assert page.query_one("#btn-local-add").display
        assert not page.query_one("#btn-local-remove").display
        assert not page.query_one("#btn-local-update").display
    _run(mset, check)
    assert "No local instances." in local_cli(s, "list").output


def test_add_lists_it_as_the_cli_does(opened, instance):  # noqa: F811
    s, mset = opened

    async def check(app, pilot):
        page = await _local_page(app, pilot)
        page.query_one("#btn-local-add").press()
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage")
        app.screen.dismiss(None)
        await until(pilot, lambda: app.screen is page)
        page.add_path(str(instance))                 # what the picker hands back
        await until(pilot, lambda: _rows(page) == [("local", str(instance.resolve()))])
        assert "added local" in _status(app)
    _run(mset, check)
    assert f"local  {instance.resolve()}" in local_cli(s, "list").output


def test_add_refuses_with_the_clis_words(opened, tmp_path):
    s, mset = opened

    async def check(app, pilot):
        page = await _local_page(app, pilot)
        page.add_path(str(tmp_path / "nothing"))
        await until(pilot, lambda: "no mmw instance at" in _status(app))
        assert _rows(page) == []
    _run(mset, check)


def test_remove_asks_then_says_what_stays(opened, instance):  # noqa: F811
    s, mset = opened
    assert local_cli(s, "add", str(instance), "-n", "local").exit_code == 0

    async def check(app, pilot):
        from mmw.tui.ui.dialog import ConfirmDialog
        page = await _local_page(app, pilot)
        assert _rows(page) == [("local", str(instance.resolve()))]
        page.query_one("#btn-local-remove").press()
        def said():                                  # the dialog current AND its words mounted
            return isinstance(app.screen, ConfirmDialog) and \
                " ".join(str(s.render()) for s in app.screen.query(Static))
        await until(pilot, lambda: "what it brought stays served" in (said() or ""))
        app.screen.dismiss(True)
        await until(pilot, lambda: app.screen is page and _rows(page) == [] and "removed local" in _status(app))
    _run(mset, check)
    assert "No local instances." in local_cli(s, "list").output


def test_update_runs_in_activity(opened, instance):  # noqa: F811
    from site_jobs import job_done, wait_job
    s, mset = opened
    assert local_cli(s, "add", str(instance), "-n", "local").exit_code == 0

    async def check(app, pilot):
        page = await _local_page(app, pilot)
        page.query_one("#btn-local-update").press()
        view = await wait_job(pilot, app, "ActionRun")
        assert app.current_mode == "activity"
        assert view.succeeded and "local: 1 updated" in job_done(app)
    _run(mset, check)
    assert "unchanged" in local_cli(s, "update").output


def test_servings_u_runs_the_same_job(opened, instance):  # noqa: F811
    from site_jobs import job_done, to_section, wait_job
    s, mset = opened
    assert local_cli(s, "add", str(instance), "-n", "local").exit_code == 0

    async def check(app, pilot):
        await to_section(pilot, app, "serving")
        await pilot.press("u")
        view = await wait_job(pilot, app, "ActionRun")
        assert view.succeeded and "local: 1 updated" in job_done(app)
    _run(mset, check)


# ── review fixes ─────────────────────────────────────────────────────────────

def test_servings_u_with_none_says_so_in_place(opened):
    s, mset = opened

    async def check(app, pilot):
        from site_jobs import job_view, to_section
        await to_section(pilot, app, "serving")
        await pilot.press("u")
        await until(pilot, lambda: "No local instances" in _status(app))
        assert app.current_mode == "serving" and job_view(app) is None
    _run(mset, check)


def test_two_roots_here_ask_whose_list(opened, instance, tmp_path):  # noqa: F811
    """Each root keeps its own list (`--root`): the TUI asks which, and adds to that one."""
    s, mset = opened
    second = tmp_path / "second"
    second.mkdir()
    from mmw.site import ops
    from mmw.site.mset import open_set
    ops.add_root(mset, str(second))                      # Mirror → Add root…
    mset = open_set()
    name = next(x.info.name for x in mset.roots if x.info.path and str(second) in str(x.info.path))

    async def check(app, pilot):
        from site_jobs import to_section
        from mmw.tui.ui.dialog import MoreMenu
        mirror = await to_section(pilot, app, "mirror")
        await until(pilot, lambda: mirror.query_one("#btn-mirror-local").display)
        mirror.query_one("#btn-mirror-local").press()
        await until(pilot, lambda: isinstance(app.screen, MoreMenu))
        app.screen.dismiss(name)
        await until(pilot, lambda: type(app.screen).__name__ == "LocalInstancesPage" and not app.screen.reading)
        page = app.screen
        assert page.subtitle.startswith(f"root {name}")
        page.add_path(str(instance))
        await until(pilot, lambda: _rows(page) == [("local", str(instance.resolve()))])
    _run(mset, check)
    assert "local" in CliRunner().invoke(cli.app, ["site", "local", "list", "--root", str(second)]).output
    assert "No local instances." in local_cli(s, "list").output          # the first root's list is untouched
