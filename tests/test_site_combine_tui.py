"""Combine… in the far side's TUI: all that `mmw site combine` does."""
import asyncio

import pytest
from site_run import run_done
from test_site_recipe import both, far  # noqa: F401  (fixtures)
from textual.widgets import DataTable, Input
from two_networks import apply, apt_bundle, apt_sees, pypi_bundle, pypi_sees, record
from waiting import settle, until

from mmw.site import recents
from mmw.site.combine import change, recipes
from mmw.site.mset import open_set
from mmw.tui.site.app import SiteApp
from mmw.tui.site.combine_flow import BlockPage, CombinePage
from mmw.tui.site.home import SiteHomePage
from mmw.tui.ui.dialog import ConfirmDialog


def drive(root, steps):
    recents.remember(str(root))

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 44)) as pilot:
            await until(pilot, lambda: isinstance(app.screen, SiteHomePage))
            t = app.screen.query_one("#site-history", DataTable)
            await until(pilot, lambda: t.row_count >= 2)
            t.move_cursor(row=1)
            await steps(app, pilot, app.screen)
    asyncio.run(go())


async def _confirm(app, pilot, *said):
    await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("#confirm")
                and any(str(w.render()).strip() for w in app.screen.query("Label")))
    await settle(pilot)
    text = " ".join(str(w.render()) for w in app.screen.query("Label"))
    for words in said:
        assert words in text, text
    app.screen.query_one("#confirm").press()


async def _open(app, pilot, page, kind, key):
    app.switch_mode("repositories")
    await until(pilot, lambda: app.screen is page)
    page.query_one("#site-history", DataTable).focus()
    await pilot.press(key)
    await until(pilot, lambda: isinstance(app.screen, kind) and app.screen.query("Button")
                and app.screen.query(app.screen.AUTO_FOCUS))
    await settle(pilot)
    return app.screen


def test_a_suites_recipe(both, tmp_path):  # noqa: F811
    root, home = both

    async def steps(app, pilot, page):
        detail = page.query_one("#site-detail")
        await until(pilot, lambda: "amd64 2026-11-01, 1 day behind" in str(detail.render()))
        rows = page.query_one("#site-history", DataTable)
        assert any("combined · serving" in str(c) for i in range(rows.row_count) for c in rows.get_row_at(i))
        await until(pilot, lambda: "mmw-signed (site), combined from" in str(page.query_one("#site-point").render()))
        combine = await _open(app, pilot, page, CombinePage, "j")
        assert combine.query_one("#combine-arches", Input).value == "amd64 arm64"
        combine.query_one("#combine-arches", Input).value = "arm64"
        combine.query_one("#btn-combine-go").press()
        await _confirm(app, pilot, "no longer served", "amd64")
        await until(pilot, lambda: recipes(home)[0]["arches"] == ["arm64"] and "combined U noble" in run_done(app))
        assert apt_sees(root) == {"main/arm64": "2"}
        combine = await _open(app, pilot, page, CombinePage, "j")
        combine.query_one("#btn-combine-again").press()
        await until(pilot, lambda: app.screen is not combine)
        combine = await _open(app, pilot, page, CombinePage, "j")
        combine.query_one("#btn-combine-stop").press()
        await _confirm(app, pilot, "serves its newest point again")
        await until(pilot, lambda: recipes(home) == [])
    drive(root, steps)


@pytest.fixture
def pypi(far, tmp_path):  # noqa: F811
    root, home = far
    apply(root, pypi_bundle(tmp_path, "oak", 1, [record("alpha", "1.0")]))
    apply(root, pypi_bundle(tmp_path, "elm", 2, [record("beta", "1.0")]))
    return root, home


def test_merge_block_unblock_start_again(pypi, tmp_path):
    root, home = pypi

    def files():
        try:
            return {n.split("-")[0] for n in pypi_sees(root)}
        except FileNotFoundError:                      # looked at in the middle of the switch
            return set()

    async def steps(app, pilot, page):
        combine = await _open(app, pilot, page, CombinePage, "j")
        combine.query_one("#btn-combine-go").press()
        await _confirm(app, pilot, "served in addition")
        await until(pilot, lambda: files() == {"alpha", "beta"} and "combined PyPI" in run_done(app))
        block = await _open(app, pilot, page, BlockPage, "B")
        block.query_one("#block-name", Input).value = "alpha"
        block.query_one("#btn-block-go").press()
        await _confirm(app, pilot, "no longer served")
        await until(pilot, lambda: recipes(home)[0]["blocked"] == ["alpha"] and files() == {"beta"})
        combine = await _open(app, pilot, page, CombinePage, "j")
        assert combine.query_one("#combine-blocked", Input).value == "alpha"
        combine.query_one("#combine-blocked", Input).value = ""
        combine.query_one("#btn-combine-go").press()
        await _confirm(app, pilot, "unblocked: alpha")
        await until(pilot, lambda: files() == {"alpha", "beta"})
        await until(pilot, lambda: "combined PyPI" in run_done(app))
        combine = await _open(app, pilot, page, CombinePage, "j")
        combine.query_one("#combine-days", Input).value = "2026-11-02"
        combine.query_one("#btn-combine-restart").press()
        await _confirm(app, pilot, "no longer served: alpha 1.0")
        await until(pilot, lambda: files() == {"beta"})
    drive(root, steps)


def test_what_cannot_be_said_on_the_page(both, tmp_path):  # noqa: F811
    root, home = both
    change(home, "U", stop=True)

    async def steps(app, pilot, page):
        combine = await _open(app, pilot, page, CombinePage, "j")
        combine.query_one("#combine-key", Input).value = "gone"
        combine.query_one("#btn-combine-go").press()
        await until(pilot, lambda: app.screen is page and "no signing key 'gone'" in str(
            page.query_one("#page-status").render()))
    drive(root, steps)


def test_a_bundle_goes_on_from_the_tui_recipe(both, tmp_path):  # noqa: F811
    root, _home = both
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}
