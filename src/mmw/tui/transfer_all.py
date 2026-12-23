"""Publish or transfer every network, one after the other: what `mmw publish
--quiet` and `mmw bundle` do without -n."""
from textual import on
from textual.widgets import Select

from mmw.tui.publish_flows import BundleChoice, PublishChoice
from mmw.tui.ui.form import ChoiceField, TextField, ToggleField
from mmw.tui.ui.form_page import FormPage


def _incomplete() -> ToggleField:
    return ToggleField("Incomplete content", False, id="all-incomplete",
                       hint="Go on where the pool lacks files the indexes promise; they are then unavailable.")


def _note(nets, skipped, why: str) -> str:
    return (f"{', '.join(n.name for n in nets)} — one after the other."
            + (f"\nLeft out, {why}: {', '.join(n.name for n in skipped)}." if skipped else ""))


class PublishAllPage(FormPage):
    """Dismisses with (verb, PublishChoice), or None."""

    def __init__(self, nets, skipped):
        super().__init__(
            "Publish every network",
            [ChoiceField("Do", [("Publish", "publish"), ("Dry run — count what it would link", "dry_run")], "publish",
                         id="all-do"),
             ToggleField("Recheck every file", False, id="all-recheck",
                         hint="Ignore the record of the last publish — slow; for trees edited by hand."),
             _incomplete()],
            "Start", note=_note(nets, skipped, "no publish root"))

    def dismiss(self, values=None):
        return super().dismiss(None if values is None else (values["all-do"], PublishChoice(
            recheck=values["all-recheck"], allow_incomplete=values["all-incomplete"],
            count_only=values["all-do"] == "dry_run")))


class TransferAllPage(FormPage):
    """Dismisses with ("bundle", BundleChoice), or None."""

    def __init__(self, nets, skipped):
        super().__init__(
            "Transfer every network",
            [ChoiceField("From", [("Where each one's last transfer went", "last"), ("Nothing — send everything", "none"),
                                  ("A date — what the far sides had then", "date")], "last", id="all-from"),
             TextField("Date", "", id="all-since", hint="YYYY-MM-DD (end of day UTC) or YYYYMMDDTHHMMSSZ."),
             ChoiceField("To", [("Latest recorded points", "now"), ("A date — newest point by then, per suite", "date")],
                         "now", id="all-to"),
             TextField("Through date", "", id="all-until", hint="Newest retained point at or before this date, per suite."),
             ChoiceField("Points", [("As each network is set (History)", "own"), ("Each suite's newest", "newest"),
                                    ("All retained points in the range", "history")], "own", id="all-points"),
             ToggleField("mmw installer", False, id="all-installer", hint="Written beside each bundle, once per folder."),
             _incomplete()],
            "Start", note=_note(nets, skipped, "no transfer output"), check=self._wrong)

    def on_mount(self) -> None:
        super().on_mount()
        self._show_dates()

    @on(Select.Changed)
    def _show_dates(self) -> None:
        for choice, field in (("all-from", "all-since"), ("all-to", "all-until")):
            self.query_one(f"#field-{field}").display = self.query_one(f"#{choice}", Select).value == "date"

    @staticmethod
    def _ends(v) -> tuple[str | None, str | None]:
        return (v["all-since"] if v["all-from"] == "date" else None, v["all-until"] if v["all-to"] == "date" else None)

    def _wrong(self, v) -> str | None:
        from mmw.core.points import resolve_when
        from mmw.core.transfer_ranges import validate_dates
        since, until = self._ends(v)
        try:
            for when in (since, until):
                if when is not None:
                    resolve_when(when)
            validate_dates(since, until)
        except ValueError as e:
            return f"Date: {e}"
        return None

    def dismiss(self, values=None):
        if values is None:
            return super().dismiss(None)
        since, until = self._ends(values)
        return super().dismiss(("bundle", BundleChoice(
            since=since, until=until, from_last=values["all-from"] != "none", installer=values["all-installer"],
            history={"own": None, "newest": False, "history": True}[values["all-points"]],
            allow_incomplete=values["all-incomplete"])))
