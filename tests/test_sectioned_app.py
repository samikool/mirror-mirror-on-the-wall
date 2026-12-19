"""`SectionedApp`: the frame both TUIs share — section keys, the sidebar,
running jobs on their links, and quitting with a job running."""
import asyncio

from textual.widgets import Static

from mmw.tui.navigation import Section
from mmw.tui.ui.page import Page


class _A(Page):
    TITLE = "Alpha"


class _B(Page):
    TITLE = "Beta"


class FakeJob:
    def __init__(self, running=True, suffix=" ▸ 3/10", warning="Fake job still going."):
        self.running = running
        self.suffix = suffix
        self.warning = warning
        self.stopped = False

    def stop(self):
        self.stopped = True
        self.running = False

    def nav_suffix(self):
        return self.suffix

    def quit_warning(self):
        return self.warning


def _toy():
    from mmw.tui.ui.sectioned import SectionedApp

    class Toy(SectionedApp):
        SECTIONS = (Section("a", "Alpha", "1"), Section("b", "Beta", "2"))
        MODES = {"a": _A, "b": _B}

        async def on_mount(self):
            await self.switch_mode("a")

    return Toy()


async def _settle(pilot, n=3):
    for _ in range(n):
        await pilot.pause()


def _run(check, size=(120, 40)):
    async def go():
        app = _toy()
        async with app.run_test(size=size) as pilot:
            await _settle(pilot)
            await check(app, pilot)
        return app
    return asyncio.run(go())


def _text(app, selector):
    return str(app.screen.query_one(selector, Static).render())


def test_number_keys_switch_sections():
    async def check(app, pilot):
        await pilot.press("2")
        await _settle(pilot)
        assert app.current_mode == "b"
        await pilot.press("1")
        await _settle(pilot)
        assert app.current_mode == "a"
    _run(check)


def test_sidebar_lists_the_apps_own_sections():
    async def check(app, pilot):
        assert _text(app, "#nav-a") == "1 Alpha"
        assert _text(app, "#nav-b") == "2 Beta"
        assert not app.screen.query("#nav-sync")
    _run(check)


def test_running_job_shows_on_its_link():
    async def check(app, pilot):
        job = FakeJob()
        app.register_job("b", job)
        await pilot.pause(0.7)
        assert _text(app, "#nav-b") == "2 Beta ▸ 3/10"
        app.unregister_job("b", job)
        await pilot.pause(0.7)
        assert _text(app, "#nav-b") == "2 Beta"
    _run(check)


def test_a_job_ending_as_the_app_exits_never_touches_the_sidebar():
    """A job can finish while the app is exiting: there is no sidebar left,
    and saying so must never stop the job reaching its done line."""
    from mmw.tui.ui.sectioned import job_ended

    async def check(app, pilot):
        pass
    app = _run(check)
    assert not app.is_running
    app._sync_label = lambda: (_ for _ in ()).throw(AssertionError("touched the sidebar"))
    app.job_ended()
    job_ended(app)
    job_ended(object())                       # an app without sections: nothing to tell


def test_unregistering_someone_elses_job_is_a_no_op():
    async def check(app, pilot):
        job = FakeJob()
        app.register_job("b", job)
        app.unregister_job("b", FakeJob())
        assert app.jobs["b"] is job
    _run(check)


def test_quit_with_a_running_job_asks_with_its_warning():
    from mmw.tui.ui.dialog import ConfirmDialog
    job = FakeJob(warning="Fake job still going.")
    exited = []

    async def check(app, pilot):
        app.register_job("b", job)
        await pilot.press("q")
        await _settle(pilot)
        assert isinstance(app.screen, ConfirmDialog)
        body = " ".join(str(w.render()) for w in app.screen.query(Static))
        assert "Fake job still going." in body
        assert not job.stopped
        app.screen.dismiss(True)
        await _settle(pilot)
        exited.append(app.return_code is not None or not app.is_running)
    _run(check)
    assert job.stopped
    assert exited == [True]


def test_quit_with_nothing_running_exits():
    async def check(app, pilot):
        app.register_job("b", FakeJob(running=False))
        await pilot.press("q")
        await _settle(pilot)
        assert not app.is_running or app.return_code is not None
    _run(check)


def test_active_sync_is_jobs_sync():
    async def check(app, pilot):
        j = FakeJob()
        app.active_sync = j
        assert app.jobs["sync"] is j and app.active_sync is j
        app.active_sync = None
        assert "sync" not in app.jobs and app.active_sync is None
        app.active_transfer = j
        assert app.jobs["publish"] is j and app.active_transfer is j
        app.active_transfer = None
        assert "publish" not in app.jobs
    _run(check)


def test_mmw_app_sections_unchanged():
    from mmw.tui import navigation
    from mmw.tui.app import MmwApp
    from mmw.tui.ui.sectioned import SectionedApp

    assert issubclass(MmwApp, SectionedApp)
    assert MmwApp.SECTIONS == navigation.SECTIONS
    actions = {}
    for key, bindings in MmwApp._merged_bindings.key_to_bindings.items():
        for b in bindings:
            actions.setdefault(key, b.action)
    for s in navigation.SECTIONS:
        assert actions.get(s.key) == f"section('{s.mode}')"
    assert actions.get("u") == "update" and actions.get("q") == "quit"
