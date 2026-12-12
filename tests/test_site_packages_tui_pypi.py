"""The far-side TUI with wheels: the packages page for PyPI, and a PyPI
mirror made from a folder (More…)."""
import asyncio

from dists import make_wheel
from test_add_source import _Harness
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_apply import env  # noqa: F401
from test_site_ops import _three
from test_site_pypi_layer import _upstream_tree
from test_site_tui import _rows, _run
from textual.widgets import ListView
from waiting import until

from mmw.site import home as H
from mmw.site.provider_tree import adopt_provider_tree

NEW_PYPI = "New PyPI mirror from a folder…"


def test_tui_add_wheelhouse_to_pypi(tmp_path):
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.tui.site.packages import SitePackagesPage
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261102T120000Z"))
    roots = Roots(load_site(home))
    house = tmp_path / "house"
    wheel = make_wheel(house, "extra", "1.0")

    async def scenario():
        app = _Harness(lambda: SitePackagesPage(home, roots.store(roots.primary), "pypi"))
        async with app.run_test(size=(120, 40)) as pilot:
            page = app.screen
            await until(pilot, lambda: page.query("#spkg-debs"))
            for absent in ("#spkg-suite", "#spkg-component", "#spkg-signing", "#spkg-key",
                           "#spkg-contents", "#spkg-drop-vu", "#btn-spkg-sources", "#btn-spkg-save"):
                assert not page.query(absent), absent
            assert page.query("#btn-spkg-add") and page.query("#btn-spkg-remove")
            page.start_flow(lambda: page.add_dists([house]))
            def listed():
                items = page.query_one("#spkg-debs", ListView).children
                return len(items) == 1 and items[0].query("Label") and \
                    wheel.name in str(items[0].query_one("Label").render())
            await until(pilot, listed)                    # the item and its label, mounted
            await until(pilot, lambda: "1 added" in str(page.query_one("#page-status").render()))
    asyncio.run(scenario())
    assert wheel.name in (tmp_path / "srv").resolve().joinpath("pypi.org/simple/extra/index.html").read_text()


def test_tui_new_pypi_from_folder_in_more_menu(env, tmp_path):  # noqa: F811
    cfg, home, root, trees = _three(env, tmp_path)
    house = tmp_path / "house"
    make_wheel(house, "extra", "1.0")

    def entries(app):
        return {label: available for _a, label, _k, available in app.screen.more_entries()}

    async def check(app, pilot):
        await until(pilot, lambda: _rows(app, "site-repos"))
        assert entries(app).get(NEW_PYPI) is True
        app.screen.start_flow(lambda: app.screen.pypi_from_paths([house]))
        await until(pilot, lambda: any(r[0] == "PyPI" for r in _rows(app, "site-repos")))
        assert NEW_PYPI not in entries(app)
    _run(home, check)


def test_tui_new_pypi_action_asks_for_a_folder(env, tmp_path):  # noqa: F811
    cfg, home, root, trees = _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: _rows(app, "site-repos"))
        await app.screen.run_action("pypi_from_folder")
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage")
    _run(home, check)


def test_tui_add_shows_every_warning(tmp_path):
    """The CLI prints each skipped or clashing file; the TUI must too."""
    from mmw.site.home import load_site
    from mmw.site.roots import Roots
    from mmw.tui.site.packages import SitePackagesPage
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261102T120000Z"))
    roots = Roots(load_site(home))
    house = tmp_path / "house"
    make_wheel(house, "extra", "1.0")
    (house / "README").write_text("hi")
    (house / "notes.txt").write_text("hi")

    async def scenario():
        app = _Harness(lambda: SitePackagesPage(home, roots.store(roots.primary), "pypi"))
        async with app.run_test(size=(120, 40)) as pilot:
            page = app.screen
            await until(pilot, lambda: page.query("#spkg-debs"))
            page.start_flow(lambda: page.add_dists([house]))
            await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog" and app.screen.query("Static"))
            text = " ".join(str(s.render()) for s in app.screen.query("Static"))
            assert "README" in text and "notes.txt" in text
    asyncio.run(scenario())
