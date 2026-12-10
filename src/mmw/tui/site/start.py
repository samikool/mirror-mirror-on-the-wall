"""The far-side TUI's first screen when this machine has opened no mirror:
apply a bundle (the first apply makes its roots), or open a root."""
from textual import on, work
from textual.app import ComposeResult
from textual.widgets import Static

from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


class StartPage(Page):
    TITLE = "mmw · far side"
    HELP = ("Apply a bundle: pick the .tar (or stage folder), then choose where each hostname goes —\n"
            "an empty folder becomes a new root. Open a mirror: a folder that already holds one.\n"
            "Adopt a mirror you have: make a mirror folder you have (apply.py, a published tree,\n"
            "apt-mirror, debmirror, rsync…) an mmw mirror in place — no bundle needed.")

    def __init__(self):
        super().__init__()
        self._suggested: list[str] = []          # empty folders offered as roots for the first apply

    def compose_body(self) -> ComposeResult:
        from mmw.site import recents
        yield Static("No mirror opened on this machine yet.", id="start-none")
        yield Button("Apply a bundle…", id="start-apply", variant="primary")
        yield Static("[dim]  first time: pick the bundle, then choose the folder(s) it goes in[/]")
        yield Button("Open a mirror…", id="start-open")
        yield Static("[dim]  a folder that already holds a mirror[/]")
        yield Button("Adopt a mirror you have…", id="start-upgrade")
        yield Static("[dim]  a mirror folder you already have — any APT mirror; its files stay where they are[/]")
        yield Static("", id="start-note")
        recent = recents.known()
        yield Static("Recent: " + (", ".join(recent) if recent else "none"), id="start-recent", markup=False)

    def status_text(self) -> str:
        return str(self.query_one("#page-status", Static).render())

    @on(Button.Pressed, "#start-upgrade")
    def _upgrade(self) -> None:
        from mmw.tui.site.adopt_flow import AdoptPage, AdoptRunPage

        def chosen(choice):
            if choice is None:
                return
            page = AdoptRunPage(None, choice)
            self.app.push_screen(page, lambda _: page.succeeded and self.open_path(choice.path))
        self.app.push_screen(AdoptPage(None), chosen)

    @on(Button.Pressed, "#start-apply")
    def _pick_bundle(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        from mmw.tui.site.apply_flow import recent_paths
        recent = recent_paths()
        self.app.push_screen(PathPickPage("Apply a bundle", "a bundle .tar, or a stage directory",
                                          recent[0] if recent else "", dirs_only=False, suffixes=(".tar",)),
                             lambda path: path and self.apply_path(path))

    @on(Button.Pressed, "#start-open")
    def _pick_root(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        self.app.push_screen(PathPickPage("Open a mirror", "a root: a folder mmw serves from, "
                                          "or type host:/path for one over ssh", remote=True),
                             lambda path: path and self.open_path(path))

    def open_path(self, path: str) -> None:
        self._note(f"opening {path}…")
        self._open(path)

    @work(thread=True, exclusive=True, group="start-open", exit_on_error=False)
    def _open(self, path: str) -> None:
        from mmw.site import mset as _mset
        from mmw.site.ssh import RemoteMmw, SshError
        try:
            found = _mset.root_at(path)              # a folder, or host:/path over ssh: off the screen
        except RemoteMmw as e:
            if not e.installable:
                self.app.call_from_thread(self._note, str(e))
                return
            from mmw.tui.site.install_flow import offer_install
            self.app.call_from_thread(offer_install, self, path, e, lambda: self.open_path(path),
                                      lambda text, _kind: self._note(text))
            return
        except (SshError, ValueError, LookupError) as e:
            self.app.call_from_thread(self._note, str(e))   # key auth, host key, mmw missing there: said plainly
            return
        self.app.call_from_thread(self._opened_root, path, found)

    def _opened_root(self, path: str, found) -> None:
        from mmw.site import mset as _mset
        from mmw.site import recents
        info = found.info if found is not None else None
        if info is None:
            # Not a mirror yet — most likely where one should go: offered as
            # the root when a bundle is applied, never an error to puzzle over.
            if path not in self._suggested:
                self._suggested.append(path)
            self._note(f"{path} holds no mirror yet. For an apply.py mirror or copied published tree, "
                       "or one another tool keeps, choose Adopt a mirror you have…; for an empty folder, Apply a bundle….")
            return
        recents.remember(path)
        self.app.mset = _mset.open_set(set_id=info.set_id)
        self.app._titles()
        from mmw.tui.site.home import SiteHomePage
        self.app.push_screen(SiteHomePage())

    def _note(self, text: str) -> None:
        self.query_one("#start-note", Static).update(text)

    def _busy(self, on: bool) -> None:
        for b in ("#start-apply", "#start-open", "#start-upgrade"):
            self.query_one(b, Button).disabled = on

    def apply_path(self, path: str) -> None:
        """A newer mmw next to the bundle is offered first; then the bundle is read."""
        self.app.offer_far_update(path, lambda: self._read_bundle(path))

    def resume_bundle(self, path: str) -> None:
        self._read_bundle(path)                    # just updated: carry on with the same bundle

    def _read_bundle(self, path: str) -> None:
        from pathlib import Path
        self._busy(True)
        self._note(f"Reading {Path(path).name}… — its list of files and hostnames. A big bundle made before "
                   "sizes were recorded takes a minute or two (its headers are read); newer ones are instant.")
        self._plan_bundle(path)

    @work(thread=True, exclusive=True, group="start-plan", exit_on_error=False)
    def _plan_bundle(self, path: str) -> None:
        from mmw.site import apply as A
        try:
            plan = A.plan_set_apply(None, path)
        except Exception as e:  # noqa: BLE001 — not a bundle, and the like
            self.app.call_from_thread(self._failed, str(e))
            return
        self.app.call_from_thread(self._place, plan, path)

    def _failed(self, message: str) -> None:
        self._busy(False)
        self._note("")
        self.set_status(message, "error")

    def _place(self, plan, path: str) -> None:
        from mmw.tui.site.apply_flow import remember
        from mmw.tui.site.place import PlacePage
        remember(path)
        self.set_status("")
        self._busy(False)
        self._note("")
        page = PlacePage(plan, path, None, suggest=self._suggested)
        self.app.push_screen(page, self._placed)

    def _placed(self, choice) -> None:
        if choice is None:
            return
        from mmw.tui.site.apply_flow import ApplyRunPage
        self.app.push_screen(ApplyRunPage(choice), lambda _: self._opened())

    def _opened(self) -> None:
        """After a first apply: the mirror it made is this machine's now."""
        from mmw.site.mset import open_set
        try:
            self.app.mset = open_set()
        except (LookupError, ValueError):
            return                                   # it failed before making a root
        self.app._titles()
        from mmw.tui.site.home import SiteHomePage
        self.app.push_screen(SiteHomePage())
