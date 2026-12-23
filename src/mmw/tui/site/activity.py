"""Activity: the far side's long jobs run here — the one running, or the
last one with its result, and what finished this session. You can switch
sections while one runs; Activity's sidebar link shows how far it has got."""
import time

from textual.app import ComposeResult
from mmw.tui.ui.markup import escape
from textual.widgets import Static

from mmw.tui.site.section import SiteSection


def _now() -> str:
    return time.strftime("%H:%M")


IDLE = ("No far-side job running. Apply, adopt, verify, move, tidy and clean up run here — "
        "you can switch sections while one runs.")


class ActivitySection(SiteSection):
    TITLE = "Activity"
    HELP = ("The far side's long jobs run here, one at a time. Switch sections while one runs —\n"
            "the sidebar's Activity link shows how far it has got. Stop asks first and says what\n"
            "it keeps; quitting while one runs asks too. Close shows the jobs done this session.")

    def __init__(self):
        super().__init__()
        self.view = None                                    # the running job, or the last one
        self.done_log: list[tuple[str, str, bool]] = []     # (title, HH:MM, succeeded), this session

    def compose_body(self) -> ComposeResult:
        yield Static(IDLE, id="activity-idle")
        yield Static("", id="activity-log")

    def reload(self) -> None:
        self._render_log()

    async def show(self, view, on_done=None) -> None:
        """Run `view` here, in place of the last one. `on_done(close_value)`
        is called once, when the job ends."""
        if self.view is not None and self.view.is_mounted:
            await self.view.remove()
        self.view = view

        def ended(v) -> None:
            self.done_log.append((v.heading(), _now(), v.succeeded))
            self._render_log()
            if on_done is not None:
                on_done(v.close_value())
        view._on_end = ended
        self.query_one("#activity-idle").display = False
        await self.query_one("#page-body").mount(view, before=self.query_one("#activity-log"))

    async def start_failed(self, view, message: str) -> None:
        """`view` never got going: logged as failed, said, and gone."""
        if view.is_mounted:
            await view.remove()
        if self.view is view:
            self.view = None
        self.done_log.append((view.heading(), _now(), False))
        self._render_log()
        self.query_one("#activity-idle").display = True
        self.set_status(f"{view.heading()} didn't start: {message}", "error")

    def close_view(self, view) -> None:
        """Close: the finished job goes; the idle line and the log stay."""
        if view is self.view and view.finished:
            view.display = False
            self.query_one("#activity-idle").display = True

    def _render_log(self) -> None:
        lines = [f"{when}  {'✓' if ok else '[$error]✗[/]'} {escape(title)}" for title, when, ok in reversed(self.done_log)]
        self.query_one("#activity-log", Static).update(
            "[b]Done this session[/]\n" + "\n".join(lines) if lines else "")
