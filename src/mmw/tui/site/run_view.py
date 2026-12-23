"""The far side's long jobs: a change running, with a bar, its rate and time
left, a line per repository, the file in hand, a Stop that leaves things
whole, and what was done once it ends. Each runs as a `RunView` in the
Activity section (`SiteApp.start_job`): you can switch sections while it runs,
and the sidebar's Activity link shows how far it has got."""
from __future__ import annotations

import threading
import time

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from mmw.tui.ui.markup import escape as escape_markup
from textual.widgets import ProgressBar, Static

from mmw.core.format import fmt_size
from mmw.tui.ui.widgets import Button


def as_here(app, text: str) -> str:
    """Words the CLI and the TUI share, as this app says them (its keys, not commands)."""
    words = getattr(app, "status_words", None)
    return words(text) if words is not None else text


class RunView(Vertical):
    """A subclass gives `job(progress, stop)` (run on a thread; its return is
    handed to `_done`), and may answer an exception in `handled`. `started()`
    runs once it is mounted and running (disable Stop there, say). `progress`
    takes:

    - `("repo", repo=)`: that repository's bytes start;
    - `("receive"|"copy", bytes=, name=)`: bytes (or files, by UNIT) done;
    - `("check")`: everything is in, being checked;
    - `("switch", repo=)`: that repository is switching;
    - `("finished", repo=)`: that repository is done;
    - `("phase", text=)`: what the job is doing now (in place of a rate);
    - `("done")`: the job ended.

    A total of None is not known beforehand: the bar runs without one.

    It is the app's job in the Activity section while it runs (`running`,
    `stop()`, `nav_suffix()`, `quit_warning()`); `finished` and `succeeded`
    say how it ended.
    """

    TITLE = ""                            # what Activity's log calls it: "Applying"
    subtitle = ""                         # what it is about: the bundle's name, the repositories
    RATE = "reading"                      # what the bytes are: "reading at 40 MB/s"
    UNIT = "bytes"                        # or "files": a switch or a tidy counts files
    STOP_NOTE = ""                        # what Stop keeps, said while it runs
    UNCHANGED = ""                        # said after a failure that changed nothing

    def __init__(self, total_bytes: int | None, rows: list[tuple[str, str]], sizes: dict[str, int] | None = None):
        super().__init__(classes="run-view")
        self._stop = threading.Event()
        self.finished = False
        self.succeeded = False
        self.running = False
        self._failed_once = False               # a failure was said: it didn't succeed
        self._on_end = None                     # set by Activity: told once, when the job ends
        self._total = total_bytes
        self._labels = dict(rows)
        self._state = {repo: "waiting" for repo, _label in rows}
        self._sizes = dict(sizes or {})
        self._got: dict[str, int] = {}
        self._read = 0
        self._started = time.monotonic()
        self._current: str | None = None        # the repository whose bytes are arriving
        self._pending_bytes = 0
        self._pending_name = ""
        self._last_report = 0.0
        self._phase = ""                        # what the job says it is doing, if it says

    def compose(self) -> ComposeResult:
        yield Static(self.heading(), id="run-title", markup=False)
        yield ProgressBar(total=None if self._total is None else max(self._total, 1), show_eta=False, id="run-bar")
        yield Static("", id="run-rate")
        yield Static(self._repo_lines(), id="run-repos")
        yield Static("", id="run-file", markup=False)
        yield Static("", id="run-done")
        yield Static("", id="run-status", markup=False)
        with Horizontal(id="run-actions"):
            yield Button("Stop", id="btn-run-stop", variant="error", compact=True)
            yield Button("Close", id="btn-run-close", variant="primary", compact=True, disabled=True)

    def heading(self) -> str:
        return f"{self.TITLE} · {self.subtitle}" if self.subtitle else self.TITLE

    def on_mount(self) -> None:
        # The one place it starts: a subclass's own start-up goes in
        # `started()` (Textual calls every class's on_mount).
        self._started = time.monotonic()
        self.running = True
        register = getattr(self.app, "register_job", None)
        if register is not None:
            register("activity", self)
        if self.STOP_NOTE:
            self.set_status(self.STOP_NOTE)
        try:
            self.started()
        except Exception as e:  # noqa: BLE001 — it ends here, failed, and leaves nothing running
            self._failed(f"didn't start: {e}")
            return
        self._run()

    def started(self) -> None:
        """Once mounted, before the job starts."""

    def on_unmount(self) -> None:
        # Its thread must not outlive it (the app quitting): asked to stop,
        # as Stop does — what a job finishes whole it still finishes.
        self._stop.set()

    def set_status(self, message: str, kind: str = "info") -> None:
        """The job's own status line (the page's belongs to Activity)."""
        status = next(iter(self.query("#run-status").results(Static)), None)
        if status is None:
            return
        status.update(message)
        for k in ("info", "ok", "error"):
            status.set_class(k == kind, f"-{k}")

    # ── as the app's job ─────────────────────────────────────────────────────

    def stop(self) -> None:
        self._stop.set()

    def nav_suffix(self) -> str:
        bars = self.query("#run-bar").results(ProgressBar)
        bar = next(iter(bars), None)
        if bar is not None and bar.total and self._total:
            return f" ▸ {min(int(100 * (bar.progress or 0) / bar.total), 100)}%"
        return " ▸ …"

    def quit_warning(self) -> str:
        stop = next(iter(self.query("#btn-run-stop").results(Button)), None)
        if stop is not None and stop.disabled:
            # A piece of work that must finish whole (adopt, clean up, verify…):
            # stopping is ignored, and the app waits for it before it ends.
            return (f"{self.TITLE} is still running and can't stop part-way — mmw quits once it has "
                    "finished; leave it to finish rather than kill it.")
        return f"{self.TITLE} is still running" + (f" — {self.STOP_NOTE}." if self.STOP_NOTE else ".")

    # ── what the job does ────────────────────────────────────────────────────

    def job(self, progress, stop: threading.Event):
        raise NotImplementedError

    def handled(self, e: Exception) -> bool:
        """True when the page answered `e` itself (asked something, say)."""
        return False

    def job_done(self, result) -> None:
        """On the app's thread, with what `job` returned."""
        self._done(result)

    def _done(self, result) -> None:
        raise NotImplementedError

    def failure_notes(self) -> str:
        """Markup said after a failure (each line begun with a newline):
        what the job warned of before it failed."""
        return ""

    # ── progress ─────────────────────────────────────────────────────────────

    def _repo_lines(self) -> str:
        """One row per repository: ✓ done, ▶ the one arriving or switching
        (bytes, %, rate, time left), ◇ arrived, · waiting."""
        elapsed = max(time.monotonic() - self._started, 0.001)
        rate = self._read / elapsed
        rows = []
        for r, state in self._state.items():
            label = escape_markup(self._labels.get(r, r))
            if state == "receiving":
                got, size = self._got.get(r, 0), self._sizes.get(r, 0)
                pct = f"  {100 * got // size}%" if size else ""
                left = f" · ~{int((size - got) / rate)}s" if rate and size > got else ""
                of = f" / {self._fmt(size)}{pct}" if size else ""
                rows.append(f"  ▶ {label:<34} {self._fmt(got)}{of}  [dim]· {self._fmt(int(rate))}/s{left}[/]")
            elif state == "switching":
                rows.append(f"  ▶ {label:<34} switching")
            elif state == "received":
                rows.append(f"  ◇ {label:<34} {self.received_note()}")
            elif state == "updated":
                rows.append(f"  [$success]✓[/] {label:<34} {self.updated_note()}")
            elif state == "waiting":
                rows.append(f"  [dim]· {label:<34} waiting[/]")
            else:
                rows.append(f"  ◐ {label:<34} {state}")
        return "\n".join(rows)

    def _fmt(self, n: int) -> str:
        if self.UNIT == "files":
            return f"{n:,} file{'' if n == 1 else 's'}"
        return fmt_size(n)

    def received_note(self) -> str:
        return "received — switches once everything is checked"

    def updated_note(self) -> str:
        return "updated"

    def _progress(self, event: str, **data) -> None:
        """From the worker. Bytes are added up and handed over at most ten
        times a second: one blocking hand-over per file cost about a
        millisecond each — minutes on a big bundle."""
        if event == "copy":
            event = "receive"
        if event == "receive":
            self._pending_bytes += data.get("bytes", 0)
            self._pending_name = data.get("name", self._pending_name)
            now = time.monotonic()
            if now - self._last_report < 0.1:
                return
            self._last_report = now
            data = {"bytes": self._pending_bytes, "name": self._pending_name}
            self._pending_bytes = 0
        elif self._pending_bytes:
            # What arrived so far belongs to the repository before this event.
            self.app.call_from_thread(self._on_progress, "receive",
                                      {"bytes": self._pending_bytes, "name": self._pending_name})
            self._pending_bytes = 0
        self.app.call_from_thread(self._on_progress, event, data)

    def _on_progress(self, event: str, data: dict) -> None:
        if not self.is_attached:
            return
        if event == "repo":
            if self._current is not None and self._state.get(self._current) == "receiving":
                self._state[self._current] = "received"
            self._current = data["repo"]
            if self._current in self._state:
                self._state[self._current] = "receiving"
            self.query_one("#run-repos", Static).update(self._repo_lines())
            return
        if event == "receive":
            self._read += data.get("bytes", 0)
            if self._current is not None:
                self._got[self._current] = self._got.get(self._current, 0) + data.get("bytes", 0)
            if data.get("name"):
                self.query_one("#run-file", Static).update(f"  {data['name']}")
            self.query_one("#run-repos", Static).update(self._repo_lines())
            self.query_one("#run-bar", ProgressBar).update(progress=self._read)
            elapsed = max(time.monotonic() - self._started, 0.001)
            rate = self._read / elapsed
            text = f"{self._phase} · " if self._phase else ""
            text += f"{self.RATE} at {self._fmt(int(rate))}/s"
            if self._total:
                left = max(self._total - self._read, 0) / rate if rate else 0
                text += f" · about {int(left // 60)} min {int(left % 60)} s left"
            else:
                text += f" · {self._fmt(self._read)} so far"
            self.query_one("#run-rate", Static).update(escape_markup(text))
        elif event == "check":
            self.query_one("#run-rate", Static).update("checking everything against the manifest…")
        elif event == "phase":
            self._phase = data.get("text", "")
            self.query_one("#run-rate", Static).update(escape_markup(f"{self._phase}…"))
        elif event == "switch":
            for repo in list(self._state):
                if self._state[repo] == "switching":
                    self._state[repo] = "updated"
                elif self._state[repo] == "receiving":
                    self._state[repo] = "received"
            self._state[data["repo"]] = "switching"
            self.query_one("#run-repos", Static).update(self._repo_lines())
            self.query_one("#run-file", Static).update("")
        elif event == "finished":
            if data.get("repo") in self._state:
                self._state[data["repo"]] = "updated"
            self.query_one("#run-repos", Static).update(self._repo_lines())
        elif event == "done":
            for repo in list(self._state):
                if self._state[repo] == "switching":
                    self._state[repo] = "updated"
            self.query_one("#run-repos", Static).update(self._repo_lines())

    # ── running, and ending ──────────────────────────────────────────────────

    @work(thread=True, exclusive=True, group="site-run", exit_on_error=False)
    def _run(self) -> None:
        try:
            result = self.job(self._progress, self._stop)
        except Exception as e:  # noqa: BLE001 — the lock, a refusal, a stop: said on the page
            if not self.handled(e):
                from mmw.site.db import error_words
                self.app.call_from_thread(self._failed, error_words(e))
            return
        self._progress("done")                     # hands over the last files counted, too
        self.app.call_from_thread(self._job_done_safely, result)

    def _job_done_safely(self, result) -> None:
        """`job_done`, never leaving the page stuck: Close always comes on."""
        try:
            self.job_done(result)
        except Exception as e:  # noqa: BLE001 — a result that can't be said is said as such
            self._failed(f"done, but its result can't be shown: {e}")

    def _finish(self) -> None:
        self.finished = True
        self.running = False
        if not self._failed_once:
            self.succeeded = True
        unregister = getattr(self.app, "unregister_job", None)
        if unregister is not None:
            unregister("activity", self)
        took = int(time.monotonic() - self._started)
        bar = self.query_one("#run-bar", ProgressBar)
        if bar.total is None:
            bar.update(total=max(self._read, 1), progress=max(self._read, 1))
        did = f" · {self._fmt(self._read)}" if self._read else ""
        self.query_one("#run-rate", Static).update(
            f"done in {took // 60} min {took % 60} s{did}" if took >= 60 else f"done in {took} s{did}")
        self.query_one("#btn-run-stop", Button).disabled = True
        close = self.query_one("#btn-run-close", Button)
        close.disabled = False
        close.focus()
        end, self._on_end = self._on_end, None
        if end is not None:
            end(self)

    def _failed(self, message: str) -> None:
        # A stop says what it left itself; any other failure happened before
        # anything changed.
        self._failed_once = True
        words, refused = getattr(self.app, "status_words", None), getattr(self.app, "refused", None)
        if refused is not None:
            self.app.call_later(refused, message)       # once this page has said it
        message = words(message) if words is not None else message
        text = f"[b $error]✗ {escape_markup(message)}[/]"
        if "stopped" not in message and self.UNCHANGED:
            text += f"\n{self.UNCHANGED}"
        text += self.failure_notes()
        self.query_one("#run-done", Static).update(text)
        self.set_status("")
        self._finish()

    @on(Button.Pressed, "#btn-run-stop")
    def _stop_pressed(self, event) -> None:
        event.stop()
        from mmw.tui.ui.dialog import ConfirmDialog

        def answer(yes: bool | None) -> None:
            if yes and not self.finished:
                self._stop.set()
                self.set_status("stopping…")
        self.app.push_screen(ConfirmDialog(f"Stop {self.TITLE.lower() or 'this job'}?",
                                           self.STOP_NOTE or "It stops as soon as it safely can.",
                                           "Stop", "Keep going"), answer)

    def close_value(self):
        """What the job hands to whoever started it, when it ends."""
        return None

    @on(Button.Pressed, "#btn-run-close")
    def _close(self, event) -> None:
        event.stop()
        closed = getattr(self.screen, "close_view", None)
        if closed is not None:
            closed(self)
