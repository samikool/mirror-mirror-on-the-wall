"""Updating mmw from the far-side TUI (Settings → Update mmw…): the installer
next to a bundle, put on every ssh root of the mirror and then here — the
same functions as `mmw site update` and the offer an apply makes — as a job
in Activity. It finishes whole (no Stop); then mmw starts again."""
from __future__ import annotations

from mmw.tui.ui.markup import escape
from textual.widgets import Static

from mmw.tui.site.run_view import RunView
from mmw.tui.ui.widgets import Button


class UpdateRun(RunView):
    TITLE = "Updating mmw"
    RATE = "updating"
    UNCHANGED = ""

    def __init__(self, far):
        super().__init__(None, [])
        self._far = far
        self.subtitle = f"{far.offer.current} → {far.offer.newest}"

    def started(self) -> None:
        self.query_one("#btn-run-stop", Button).disabled = True     # half an update is the state to avoid

    def job(self, progress, stop):
        from mmw.commands.site import install_far_update
        install_far_update(self._far, lambda line: progress("phase", text=line.strip()))

    def handled(self, e: Exception) -> bool:
        from mmw.commands.site import far_update_failed
        self.app.call_from_thread(self._failed, far_update_failed(e, self._far.offer.current))
        return True

    def _done(self, _result) -> None:
        offer = self._far.offer
        self.query_one("#run-done", Static).update(f"[b $success]✓ {escape(f'updated to {offer.newest}')} — "
                                                   "restarting…[/]")
        self._finish()
        # Restarted once the app has exited and handed the terminal back
        # (`relaunch_if_updated`), as the update offer does.
        self.app.relaunch_after = (offer.current, None)
        self.app.exit()


def warn_left_behind(app, then, otherwise=None) -> None:
    """Updating mmw with a root over ssh out of reach: said first, and you
    choose (`mmw site update` prints the same, then asks)."""
    from mmw.commands.site import far_update_left_behind
    behind = far_update_left_behind(app.mset)
    if not behind:
        then()
        return
    from mmw.tui.ui.dialog import ConfirmDialog

    def answered(yes) -> None:
        if yes:
            then()
        elif otherwise is not None:
            otherwise()
    app.push_screen(ConfirmDialog("Update without every root?", escape(behind), confirm_label="Update anyway",
                                  cancel_label="Not now", confirm_variant="warning", cancel_variant="primary"),
                    answered)
