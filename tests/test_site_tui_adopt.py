"""Adopting from the far-side TUI: A, a folder, where it is served, Look,
Adopt — the same steps as `mmw site adopt`."""
import asyncio

from textual.widgets import Input

from mmw.site import home as H
from mmw.site import recents

from apt_tree import make_tree
from waiting import until
from site_jobs import close_job, job_named, job_view, stop_job, to_section  # noqa: F401


def test_adopt_from_the_tui(tmp_path, monkeypatch):
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    recents.remember(str(root))
    src = make_tree(tmp_path / "old")

    async def go():
        app = SiteApp(open_set())
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")
            await to_section(pilot, app, "mirror")
            await pilot.press("A")
            await until(pilot, lambda: type(app.screen).__name__ == "AdoptPage" and app.screen.query("#adopt-path"))
            app.screen.query_one("#adopt-path", Input).value = str(src)
            app.screen.query_one("#adopt-as", Input).value = "deb.debian.org/debian"
            assert not app.screen.query("#adopt-unverified")
            app.screen.query_one("#btn-adopt-look").press()
            await until(pilot, lambda: "Found 1 tree" in str(app.screen.query_one("#adopt-report").render()))
            app.screen.query_one("#btn-adopt-go").press()
            await until(pilot, lambda: job_named(app, "AdoptRun") and job_view(app).finished)
            assert "adopted" in str(job_view(app).query_one("#run-done").render())
    asyncio.run(go())
    assert (root.resolve() / "deb.debian.org/debian/dists/bookworm/Release").exists()




def test_tui_look_then_adopt_a_tree_with_a_differing_file(tmp_path, monkeypatch):
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    recents.remember(str(root))
    src = make_tree(tmp_path / "old", packages={"hello_1.0_amd64.deb": b"h" * 40})
    (src / "pool/main/h/hello/hello_1.0_amd64.deb").write_bytes(b"damaged")

    async def go():
        app = SiteApp(open_set())
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")
            await to_section(pilot, app, "mirror")
            await pilot.press("A")
            await until(pilot, lambda: type(app.screen).__name__ == "AdoptPage" and app.screen.query("#adopt-path"))
            app.screen.query_one("#adopt-path", Input).value = str(src)
            app.screen.query_one("#adopt-as", Input).value = "deb.debian.org/debian"
            assert not app.screen.query("#adopt-unverified")
            app.screen.query_one("#btn-adopt-look").press()
            await until(pilot, lambda: "differs from their Release" in str(app.screen.query_one("#adopt-report").render()))
            app.screen.query_one("#btn-adopt-go").press()
            await until(pilot, lambda: job_named(app, "AdoptRun") and job_view(app).finished)
            assert "adopted" in str(job_view(app).query_one("#run-done").render())
    asyncio.run(go())
    assert (root.resolve() / "deb.debian.org/debian/dists/bookworm/Release").exists()


def test_tui_repository_details_show_the_marks(tmp_path, monkeypatch):
    from textual.widgets import DataTable, Static

    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from test_site_adopt_cli import run
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    recents.remember(str(root))
    src = make_tree(tmp_path / "old", packages={"hello_1.0_amd64.deb": b"h" * 40})
    (src / "pool/main/h/hello/hello_1.0_amd64.deb").write_bytes(b"damaged")
    assert run("adopt", str(src), "--root", str(root), "--as", "deb.debian.org/debian", "--yes").exit_code == 0

    async def go():
        app = SiteApp(open_set())
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage"
                        and app.screen.query_one("#site-repos", DataTable).row_count)
            app.screen.query_one("#site-repos", DataTable).move_cursor(row=0)
            await until(pilot, lambda: "differs from its Release"
                        in str(app.screen.query_one("#site-detail", Static).render()))
            assert "signature not checked" in str(app.screen.query_one("#site-detail", Static).render())
    asyncio.run(go())


# The old apply.py format predates `mmw site` (released through v1.2).
from test_site_adopt_apply import far  # noqa: E402, F401
from test_bundle_snapshots import states  # noqa: E402, F401


def test_first_launch_converts_apply_py_in_place_without_a_transfer(far, tmp_path, monkeypatch):  # noqa: F811
    from test_bundle_snapshots import _tree
    from mmw.commands import site as command
    from mmw.site.db import SiteDB
    from mmw.tui.site.app import SiteApp
    *_rest, dest = far
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'fresh-state'))
    before = {p: ((dest / p).stat().st_ino, (dest / p).read_bytes()) for p in _tree(dest)}
    calls = []
    real = command.adopt
    def spy(path, root=None, *args, **kwargs):
        calls.append((path, root, args[4] if len(args) > 4 else kwargs.get('dry_run')))
        return real(path, root, *args, **kwargs)
    monkeypatch.setattr(command, 'adopt', spy)
    async def run():
        app = SiteApp(None)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: app.screen.query('#start-upgrade')
                        and app.screen.query_one('#start-upgrade').is_mounted)
            app.screen.query_one('#start-upgrade').press()
            await until(pilot, lambda: type(app.screen).__name__ == 'AdoptPage' and app.screen.query('#adopt-path'))
            app.screen.query_one('#adopt-path', Input).value = str(dest)
            app.screen.query_one('#btn-adopt-look').press()
            await until(pilot, lambda: '→ in place' in str(app.screen.query_one('#adopt-report').render()))
            assert not (dest / '.mmw/site/site.db').exists()  # Look is read-only
            app.screen.query_one('#btn-adopt-go').press()
            await until(pilot, lambda: job_named(app, "AdoptRun") and job_view(app).finished)
            assert job_view(app).succeeded, str(job_view(app).query_one('#run-done').render())
            await close_job(pilot, app)
            await until(pilot, lambda: type(app.screen).__name__ == 'SiteHomePage'
                        and app.screen.query('#site-repos') and app.screen.query_one('#site-repos').row_count)
    asyncio.run(run())
    assert len(calls) == 2 and all(root is None for _, root, _ in calls)
    assert [dry_run for _, _, dry_run in calls] == [True, False]
    assert {p: ((dest / p).stat().st_ino, (dest / p).read_bytes()) for p in before} == before
    with SiteDB(H.root_home(dest)) as db:
        assert db.tracks('adopted:archive.ubuntu.com/ubuntu')
        assert db.get_meta('timeline') == '1'


def test_tui_adopt_lists_and_adopts_provider_trees(tmp_path, monkeypatch):
    from textual.widgets import DataTable

    from bandersnatch_tree import make_tree as make_bs
    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from test_site_adopt_cli import PROJECTS, _vscodeoffline
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    recents.remember(str(root))
    both = tmp_path / "both"
    make_bs(both, PROJECTS)
    _vscodeoffline(both)

    def repos(app) -> str:
        if not app.screen.query("#site-repos"):
            return ""
        table = app.screen.query_one("#site-repos", DataTable)
        return " ".join(str(c) for i in range(table.row_count) for c in table.get_row_at(i))

    async def go():
        app = SiteApp(open_set())
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage")
            await to_section(pilot, app, "mirror")
            await pilot.press("A")
            await until(pilot, lambda: type(app.screen).__name__ == "AdoptPage" and app.screen.query("#adopt-path"))
            app.screen.query_one("#adopt-path", Input).value = str(both)
            app.screen.query_one("#btn-adopt-look").press()
            await until(pilot, lambda: "VS Code (vscodeoffline)" in str(app.screen.query_one("#adopt-report").render()))
            assert "PyPI (bandersnatch)" in str(app.screen.query_one("#adopt-report").render())
            app.screen.query_one("#btn-adopt-go").press()
            await until(pilot, lambda: job_named(app, "AdoptRun") and job_view(app).finished)
            assert "adopted" in str(job_view(app).query_one("#run-done").render())
            await close_job(pilot, app)
            await until(pilot, lambda: "PyPI" in repos(app) and "VS Code" in repos(app))
    asyncio.run(go())
    assert (root.resolve() / "pypi.org/simple/demo/index.html").exists()
