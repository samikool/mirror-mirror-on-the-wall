"""Update mmw on the far side, on its own: `mmw site update FROM` and Settings →
Update mmw… — the installer next to a bundle (or the installer itself), the
same lookup and the same every-machine-or-none update the apply offer uses.
Nothing newer there: said, and nothing changes."""
import platform

import pytest
from textual.widgets import Static
from typer.testing import CliRunner

from mmw import cli
from mmw.core import update as U
from mmw.site import update as F
from test_site_apply import env  # noqa: F401
from test_site_sections import _run, adopted, mirror_folder, no_mirror  # noqa: F401
from waiting import until

ARCH = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())


@pytest.fixture(autouse=True)
def _version(monkeypatch, tmp_path):
    monkeypatch.setattr(U, "current_version", lambda: "1.2.0")
    monkeypatch.setattr(U, "installer_prefix", lambda: tmp_path / "prefix")


@pytest.fixture
def installs(monkeypatch):
    """What would be installed, in order — nothing really is."""
    done = []
    monkeypatch.setattr(F, "_install_here", lambda tar, log: (log(f"installing {tar.name}"), done.append(tar.name)))
    monkeypatch.setattr(F, "_install_remote", lambda *a: pytest.fail("no ssh root here"))
    return done


def _beside(tmp_path, *names):
    drop = tmp_path / "drive"
    drop.mkdir(exist_ok=True)
    b = drop / "oak-20261101T000000Z.tar"
    b.write_bytes(b"bundle")
    for n in names:
        (drop / n).write_bytes(b"installer")
    return b


def site_update(*args):
    return CliRunner().invoke(cli.app, ["site", "update", *args])


# ── the CLI ──────────────────────────────────────────────────────────────────

def test_cli_nothing_newer_says_so_and_changes_nothing(tmp_path, installs, no_mirror):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.1.0-{ARCH}.tar")
    r = site_update(str(b), "--yes")
    from mmw.commands.site import no_far_update
    assert r.exit_code == 0, r.output
    assert no_far_update(str(b)) in r.output and installs == []


def test_cli_updates_from_the_installer_beside_a_bundle(tmp_path, installs, no_mirror):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")
    r = site_update(str(b), "--yes")
    assert r.exit_code == 0, r.output
    assert installs == [f"mmw-1.3.0-{ARCH}.tar"] and "mmw updated to 1.3.0" in r.output


def test_cli_takes_the_installer_itself(tmp_path, installs, no_mirror):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")
    r = site_update(str(b.parent / f"mmw-1.3.0-{ARCH}.tar"), "--yes")
    assert r.exit_code == 0 and installs == [f"mmw-1.3.0-{ARCH}.tar"], r.output


def test_cli_without_a_terminal_asks_for_yes(tmp_path, installs, no_mirror):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")
    r = site_update(str(b))
    assert r.exit_code == 1 and "--yes" in r.output and installs == []


# ── Settings → Update mmw… ───────────────────────────────────────────────────

def _status(app) -> str:
    return str(app.screen.query_one("#page-status", Static).render())


async def _settings(app, pilot):
    from site_jobs import to_section
    page = await to_section(pilot, app, "settings")
    await until(pilot, lambda: page.query("#btn-set-update") and page.query_one("#btn-set-update").display)
    return page


@pytest.mark.parametrize("start", ["no_mirror", "adopted"])
def test_settings_nothing_newer_says_the_clis_words(start, request, tmp_path, installs):
    mset = request.getfixturevalue(start)
    b = _beside(tmp_path, f"mmw-1.1.0-{ARCH}.tar")

    async def check(app, pilot):
        from mmw.commands.site import no_far_update
        page = await _settings(app, pilot)
        page.query_one("#btn-set-update").press()
        await until(pilot, lambda: type(app.screen).__name__ == "PathPickPage")
        app.screen.dismiss(None)
        await until(pilot, lambda: app.screen is page)
        page.update_from(str(b))                   # what the picker hands back
        await until(pilot, lambda: no_far_update(str(b)) in _status(app))
        assert app.current_mode == "settings" and __import__("site_jobs").job_view(app) is None
    _run(mset, check)
    assert installs == []


def test_settings_update_runs_in_activity_then_restarts(adopted, tmp_path, installs):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")
    exited = []

    async def check(app, pilot):
        from site_jobs import wait_job
        from mmw.tui.update_flow import UpdateDialog
        app.exit = lambda *a, **k: exited.append(1)
        page = await _settings(app, pilot)
        page.update_from(str(b))
        await until(pilot, lambda: isinstance(app.screen, UpdateDialog))
        app.screen.dismiss(True)
        view = await wait_job(pilot, app, "UpdateRun")
        assert view.query_one("#btn-run-stop").disabled          # it finishes whole
        assert view.succeeded and exited == [1]
        assert app.relaunch_after == ("1.2.0", None)
    _run(adopted, check)
    assert installs == [f"mmw-1.3.0-{ARCH}.tar"]


def test_settings_update_no_changes_nothing(adopted, tmp_path, installs):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")

    async def check(app, pilot):
        from mmw.tui.update_flow import UpdateDialog
        page = await _settings(app, pilot)
        page.update_from(str(b))
        await until(pilot, lambda: isinstance(app.screen, UpdateDialog))
        app.screen.dismiss(False)
        await until(pilot, lambda: app.screen is page)
        assert __import__("site_jobs").job_view(app) is None
    _run(adopted, check)
    assert installs == []


def test_settings_update_is_refused_while_a_job_runs(adopted, tmp_path, installs):  # noqa: F811
    from test_site_sections import _blocking_view
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")

    async def check(app, pilot):
        from mmw.tui.update_flow import UpdateDialog
        view = _blocking_view()
        assert app.start_job(view)
        await until(pilot, lambda: view.running)
        page = await _settings(app, pilot)
        page.update_from(str(b))
        await until(pilot, lambda: isinstance(app.screen, UpdateDialog))
        app.screen.dismiss(True)
        await pilot.pause(0.3)
        assert __import__("site_jobs").job_view(app) is view
        view.stop()
    _run(adopted, check)
    assert installs == []


# ── review fixes ─────────────────────────────────────────────────────────────

def test_cli_a_mirror_it_cant_open_is_never_skipped(tmp_path, installs, monkeypatch):
    """Two mirrors opened here, say: refused — never this machine alone, its ssh roots left behind."""
    from mmw.commands import site as S

    def two(*a, **k):
        raise ValueError("this machine has opened more than one mirror")
    monkeypatch.setattr(S, "_set", two)
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")
    r = site_update(str(b), "--yes")
    assert r.exit_code == 1 and "more than one mirror" in r.output and installs == []


def test_cli_a_path_that_isnt_there_is_said(tmp_path, installs, no_mirror):  # noqa: F811
    r = site_update(str(tmp_path / "typo.tar"), "--yes")
    assert r.exit_code == 1 and "doesn't exist" in r.output and installs == []


def test_cli_a_damaged_installer_is_said_once(tmp_path, no_mirror):  # noqa: F811
    b = _beside(tmp_path, f"mmw-1.3.0-{ARCH}.tar")             # "installer": not a tar at all
    r = site_update(str(b), "--yes")
    assert r.exit_code == 1, r.output
    assert "can't be read" in r.output and r.output.count("still on 1.2.0") == 1, r.output


def test_settings_a_path_that_isnt_there_is_said(adopted, tmp_path, installs):  # noqa: F811
    async def check(app, pilot):
        page = await _settings(app, pilot)
        page.update_from(str(tmp_path / "typo.tar"))
        await until(pilot, lambda: "doesn't exist" in _status(app))
    _run(adopted, check)
