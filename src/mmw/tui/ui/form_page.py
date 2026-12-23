"""`FormPage` — a few fields and one button, for what is asked before a job —
and `ReportPage`, the lines a job ended with."""
from collections.abc import Callable

from textual import on
from textual.app import ComposeResult
from textual.widgets import Static

from mmw.tui.ui.form import Field, Form
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


class FormPage(Page):
    """Dismisses with the form's values (by control id), or None. `check(values)`
    says what is wrong with them: its words, and nothing happens."""

    def __init__(self, title: str, fields: list[Field], go: str, *, subtitle: str = "", note: str = "", help: str = "",
                 check: "Callable[[dict], str | None]" = lambda values: None, variant: str = "primary"):
        super().__init__()
        self.TITLE, self.subtitle, self.HELP = title, subtitle, help
        self._fields, self._go_label, self._note, self._check = fields, go, note, check
        self._variant = variant

    def compose_body(self) -> ComposeResult:
        if self._note:
            yield Static(self._note, id="form-note", markup=False)
        yield Form(*self._fields)

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-form-cancel", compact=True)
        yield Button(self._go_label, id="btn-form-go", variant=self._variant, compact=True)

    def on_mount(self) -> None:
        # Not AUTO_FOCUS: a Select focused before it has mounted its parts fails to.
        self.call_after_refresh(lambda: self.query_one(f"#{self._fields[0].control_id}").focus())

    @on(Button.Pressed, "#btn-form-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-form-go")
    def _go(self) -> None:
        form = self.query_one(Form)
        wrong = form.errors()
        values = {} if wrong else form.values()
        if problem := (wrong[0] if wrong else self._check(values)):
            self.set_status(problem, "error")
            return
        self.dismiss(values)


class ReportPage(Page):
    """What was done, line by line."""

    def __init__(self, title: str, lines: list[str], *, subtitle: str = ""):
        super().__init__()
        self.TITLE, self.subtitle, self._lines = title, subtitle, lines
        self.AUTO_FOCUS = "#btn-report-close"

    def compose_body(self) -> ComposeResult:
        yield Static("\n".join(self._lines), id="report-lines", markup=False)

    def compose_actions(self) -> ComposeResult:
        yield Button("Close", id="btn-report-close", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-report-close")
    def _close(self) -> None:
        self.dismiss(None)
