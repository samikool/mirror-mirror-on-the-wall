"""`SiteSection` — what every far-side section page shares: it is a mode
root of `SiteApp`, re-reads (`reload()`) when switched to or when the mirror
changes, and runs its long changes as jobs in Activity."""
from textual import work
from textual.worker import WorkerState

from mmw.tui.ui.page import Page


class SiteSection(Page):
    """A far-side section root. `reload()` re-reads what it shows."""

    NO_MIRROR = "No mirror on this machine yet — adopt the mirror you have, or apply a bundle, in Repositories."
    OPEN_HOW = "mount it, then open it in Mirror (r)"     # a root missing for no known reason
    NO_ROOT = "No root of this mirror can be reached:"
    ROOTLESS = ("No root of this mirror can be reached — Mirror (3) says why; mount it, then open it there "
                "(r), or start afresh in Repositories (1).")

    def _is_root(self) -> bool:
        return True                     # a section root: nothing to go back to (q quits)

    _BUTTONS: dict[str, str] = {}               # button id → the action it runs

    def on_mount(self) -> None:
        self.first_load()

    def on_button_pressed(self, event) -> None:
        action = self._BUTTONS.get(event.button.id or "")
        if action:
            event.stop()
            if self.check_action(action, ()) is not False:
                getattr(self, f"action_{action}")()

    def _acting(self) -> bool:
        return any(w.group == "site-act" and w.state in (WorkerState.PENDING, WorkerState.RUNNING)
                   for w in self.workers)

    def check_action(self, action: str, parameters) -> bool | None:
        # One change to the mirror at a time: a second would cancel the first
        # in Textual's eyes while its thread carries on, and their messages race.
        if action in self._BUTTONS.values() and self._acting():
            return False
        return super().check_action(action, parameters)

    def on_worker_state_changed(self, event) -> None:
        if event.worker.group == "site-act":
            busy = self._acting()
            for button_id in self._BUTTONS:
                for button in self.query(f"#{button_id}"):
                    button.disabled = busy
            self.refresh_bindings()

    def first_load(self) -> None:
        self.reload()

    # ── a root gone ─────────────────────────────────────────────────────────

    def no_mirror_text(self) -> str:
        """Why there is nothing to show with no mirror open: none yet, or the
        one opened here before isn't there now (never said to be none)."""
        return self.app.open_problem if self.app.gone else self.NO_MIRROR

    def missing_lines(self) -> list[str]:
        """One line per root of the mirror that isn't here, and why — the
        words Mirror's list and `mmw site roots` use."""
        m = self.app.mset
        return [f"{name} MISSING — {m.missing_hint(name, self.OPEN_HOW)}" for name in m.missing] if m else []

    def no_roots(self) -> bool:
        """A mirror is open, but none of its roots can be reached now."""
        return self.app.mset is not None and not self.app.mset.roots

    def _rootless(self) -> bool:
        """For an action that needs a root: none reachable is said, and it stops."""
        if self.no_roots():
            self.set_status(self.ROOTLESS, "error")
            return True
        return False

    def no_root_text(self) -> str:
        return "\n".join([self.NO_ROOT, *self.missing_lines()])

    # ── reading, and actions that need what it reads ────────────────────────

    _gen = 0                    # each read's number: only the newest is shown
    _reading = False
    _then = None                # an action pressed while reading: run once it's read

    def _begin_read(self) -> int:
        self._reading = True
        self._gen += 1
        return self._gen

    def _no_read(self) -> None:
        """Nothing to read (no mirror): a read still in flight is never shown,
        and nothing waits on it."""
        self._gen += 1
        self._reading, self._then = False, None

    def _landed(self, gen: int):
        """A read is back. None: an older one, landed after a newer began —
        never shown. Else the action that waited for it (or a no-op), to run
        once the read is shown."""
        if gen != self._gen:
            return None
        self._reading = False
        then, self._then = self._then, None
        if then is not None and self.app.screen is not self:
            then = None         # pressed here, but you've gone elsewhere since: it would open over that
        return then or (lambda: None)

    def _when_read(self, action) -> None:
        """Run `action` now, or once the read in flight is back (it needs
        what the read finds)."""
        if self._reading:
            self._then = action
        else:
            action()

    def reload(self) -> None:
        """On the first visit, on each switch back to it, and when the mirror changes."""

    def _reread_set(self) -> None:
        """**Blocking** — from a section's read worker, as Repositories' load
        does: an apply, an added root or a move changes the set on disk
        (roots, hostnames), not the one in memory. One that can't be read
        again keeps the last; the read itself then says what's wrong."""
        try:
            self.app.reopen()
        except Exception:  # noqa: BLE001 — said by the read that follows
            pass

    # ── changes, run as jobs or in the background ───────────────────────────

    def after(self, done: str, kind: str = "ok") -> None:
        """An action ended: re-read, and say how it went."""
        self.reload()
        self.set_status(done, kind)

    def _switch(self, steps, title: str, total: int | None = None) -> None:
        """Serve other points: a job, in Activity."""
        from mmw.tui.site.home import SwitchRun
        self.app.start_job(SwitchRun(steps, title, total), lambda _: self.reload())

    def _run_action(self, title: str, rows, job, said, wrong=None) -> None:
        """A change that may take a while: a job, in Activity."""
        from mmw.tui.site.home import ActionRun
        self.app.start_job(ActionRun(title, rows, job, said, wrong), lambda _: self.reload())

    @work(thread=True, exclusive=True, group="site-act", exit_on_error=False)
    def _act(self, done: str, fn, *args) -> None:
        self.app.call_from_thread(self.set_status, "working…")
        try:
            result = fn(*args)
        except Exception as e:  # noqa: BLE001 — a refusal, the lock: said on the page
            # Re-read all the same: part of it may have happened (several
            # repositories, one root's lock held part-way).
            from mmw.site.db import error_words
            self.app.call_from_thread(self.after, error_words(e), "error")
            return
        notes = getattr(result, "tls_notes", [])
        self.app.call_from_thread(self.after, "; ".join([done, *notes]))

    def _local_root(self, repo: str | None = None):
        """A root on this machine (the repository's, or any): local packages
        and keys need its files; an ssh root has none here."""
        if repo is not None:
            shown = self._shown_root(repo)
            if shown is None:
                return None
            roots = [shown]
        else:
            roots = list(self.app.mset.roots)
        root = next((r for r in roots if hasattr(r, "packages_target")), None)
        if root is None:
            self.set_status("That is on a root reached over ssh — run mmw site there for this.", "warning")
        return root
