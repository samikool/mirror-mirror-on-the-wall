"""`SectionedApp` — the frame both TUIs share (`mmw manage`, `mmw site manage`).

A subclass names its `SECTIONS` (sidebar order, one number key each) and its
`MODES`; this base gives it the number keys, switching, `?` help, the 0.5 s
sidebar progress for running jobs, and quitting that asks while one runs.
A frame change made here reaches both sides; one made in a subclass is a bug.
"""
from typing import Protocol

from textual.app import ScreenStackError
from textual.binding import Binding

from mmw.tui.navigation import Section
from mmw.tui.ui.base import ThemedApp
from mmw.tui.update_flow import UpdateOffers


class Job(Protocol):
    """A long piece of work shown in one section (a sync, a transfer, a
    far-side run). It registers itself while it runs."""
    running: bool
    # Optional: ended for the sidebar, still finishing what it can't leave (a quit asks).
    # finishing: bool

    def stop(self) -> None: ...

    def nav_suffix(self) -> str: ...        # e.g. " ▸ 3/10", after the link's label

    def quit_warning(self) -> str: ...      # what quitting now does to it


def _say(job, name: str) -> str:
    """A job's `nav_suffix()` / `quit_warning()`, or "" when it has none
    (a stand-in job in a test)."""
    method = getattr(job, name, None)
    return method() if callable(method) else ""


class SectionedApp(UpdateOffers, ThemedApp):
    SECTIONS: tuple[Section, ...] = ()
    MODES: dict = {}

    def __init_subclass__(cls, **kwargs):
        # Before Textual's own: it merges the class's bindings as it runs.
        # A subclass without SECTIONS inherits its parent's keys via the MRO.
        if "SECTIONS" in cls.__dict__:
            cls.BINDINGS = [
                *cls.__dict__.get("BINDINGS", []),
                *(Binding(s.key, f"section('{s.mode}')", s.label, show=False)
                  for s in cls.SECTIONS),
                Binding("q", "quit", "Quit", show=False),
                Binding("question_mark", "help", "Help"),
            ]
        super().__init_subclass__(**kwargs)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Running jobs by the section mode that shows them.
        self.jobs: dict[str, Job] = {}

    @property
    def HAS_SECTIONS(self) -> bool:      # noqa: N802 — the name pages read
        return bool(self.SECTIONS)

    # ── jobs ────────────────────────────────────────────────────────────────

    def register_job(self, mode: str, job: Job) -> None:
        self.jobs[mode] = job

    def unregister_job(self, mode: str, job: Job) -> None:
        """Only `job` itself leaves: a newer job in the same section stays.
        Its link drops its progress now, not at the next tick: an ended job
        must never still read as running."""
        if self.jobs.get(mode) is job:
            del self.jobs[mode]
            self.job_ended()

    def job_ended(self) -> None:
        """A job stopped running (left, or ended in place as the connected
        side's do): its link drops its progress now, not at the next tick.
        An app that is exiting has no sidebar left to tell."""
        if self.is_running:
            self._sync_label()

    def running_jobs(self) -> list[Job]:
        """What a quit asks about, in sidebar order, so it lists them the way
        the sidebar does: the running jobs, and any that has ended for the
        sidebar but is still finishing work it can't leave part-way
        (`finishing`: a sync recording its points)."""
        order = {s.mode: i for i, s in enumerate(self.SECTIONS)}
        jobs = sorted(self.jobs.items(), key=lambda kv: order.get(kv[0], len(order)))
        return [job for _mode, job in jobs if getattr(job, "running", False) or getattr(job, "finishing", False)]

    def _job_property(mode: str):    # noqa: N805 — a property factory, used below
        def get(self):
            return self.jobs.get(mode)

        def put(self, job) -> None:
            if job is None:
                self.jobs.pop(mode, None)
            else:
                self.jobs[mode] = job
        return property(get, put)

    # Connected side: the running SyncView / TransferView, as they were named.
    active_sync = _job_property("sync")
    active_transfer = _job_property("publish")
    del _job_property

    # ── sections ────────────────────────────────────────────────────────────

    def can_switch(self) -> bool:
        return True

    async def action_section(self, mode: str) -> None:
        if not self.can_switch():
            return
        await self.switch_mode(mode)

    def action_help(self) -> None:
        from mmw.tui.ui.dialog import HelpDialog

        screen = self.screen
        keys: dict[str, str] = {}
        for active in screen.active_bindings.values():
            binding = active.binding
            if binding.description and active.enabled and binding.action != "help":
                keys.setdefault(self.get_key_display(binding), binding.description)
        title = getattr(screen, "TITLE", None) or "mmw"
        self.push_screen(HelpDialog(title, list(keys.items()), getattr(screen, "HELP", "")))

    def on_mount(self) -> None:
        self.set_interval(0.5, self._sync_label)

    def _sync_label(self) -> None:
        """Each section's link carries its running job's progress."""
        labels = {}
        for s in self.SECTIONS:
            job = self.jobs.get(s.mode)
            running = job is not None and getattr(job, "running", False)
            labels[s.mode] = f"{s.key} {s.label}" + (_say(job, "nav_suffix") if running else "")
        try:
            screen = self.screen
        except ScreenStackError:
            return      # mid switch_mode: the new mode's stack is not populated yet
        for mode, label in labels.items():
            for link in screen.query(f"#nav-{mode}"):
                link.update(label)

    # ── quitting ────────────────────────────────────────────────────────────

    async def action_quit(self) -> None:
        running = self.running_jobs()
        if not running:
            self.exit()
            return
        from mmw.tui.ui.dialog import ConfirmDialog

        def answer(yes: bool | None) -> None:
            if yes:
                for job in running:
                    job.stop()
                self.exit()
        what = "\n".join(w for w in (_say(job, "quit_warning") for job in running) if w)
        self.push_screen(ConfirmDialog("Quit now?", what, "Quit", "Keep going"), answer)


def job_ended(app) -> None:
    """For a job view: it stopped running, so the sidebar drops its progress
    now. Any app without sections (a test harness) has no sidebar to tell,
    and a sidebar that can't be updated (an app tearing down) never stops
    the caller's own ending."""
    ended = getattr(app, "job_ended", None)
    if ended is None:
        return
    try:
        ended()
    except Exception:  # noqa: BLE001 — cosmetic: the next tick says it; the job's own end must go on
        pass
