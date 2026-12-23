"""The ways in, when this machine has opened no mirror: Repositories shows
them in place of its list. Adopt the mirror folder you have, apply a bundle
(the first apply makes its roots), or open a root."""
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Vertical
from mmw.tui.ui.markup import escape
from textual.widgets import Static

from mmw.site.db import error_words
from mmw.tui.ui.widgets import Button


HELP = ("Adopt a mirror you have: make a mirror folder you have (apply.py, a published tree,\n"
        "apt-mirror, debmirror, rsync…) an mmw mirror in place — no bundle needed.\n"
        "Apply a bundle: pick the .tar (or stage folder), then choose where each hostname goes —\n"
        "an empty folder becomes a new root. New PyPI mirror from a folder: a wheelhouse alone, no bundle —\n"
        "pick the wheels, then an empty folder. Open a mirror: a folder that already holds one.")


class WaysIn(Vertical):
    """No mirror yet: the ways to have one. `apply=False` leaves out Apply
    (the Mirror section offers only Adopt and Open)."""

    def __init__(self, *, apply: bool = True, id: str | None = "ways-in"):
        super().__init__(id=id)
        self._apply = apply
        self._suggested: list[str] = []          # empty folders offered as roots for the first apply

    def set_status(self, message: str, kind: str = "info") -> None:
        self.screen.set_status(message, kind)

    def compose(self) -> ComposeResult:
        from mmw.site import recents
        yield Static(self.app.open_problem or "No mirror on this machine yet.", id="start-none", markup=False)
        yield Button("Adopt a mirror you have…", id="start-upgrade", variant="primary")
        yield Static("[dim]  a mirror folder you already have — any APT mirror; its files stay where they are[/]")
        if self._apply:
            yield Button("Apply a bundle…", id="start-apply")
            yield Static("[dim]  first time: pick the bundle, then choose the folder(s) it goes in[/]")
        yield Button("New PyPI mirror from a folder…", id="start-pypi")
        yield Static("[dim]  a wheelhouse — wheels and sdists you brought — served as pypi.org; no bundle needed[/]")
        yield Button("Open a mirror…", id="start-open")
        yield Static("[dim]  a folder that already holds a mirror[/]")
        yield Static("", id="start-note", markup=False)
        recent = recents.known()
        yield Static("Recent: " + (", ".join(recent) if recent else "none"), id="start-recent", markup=False)

    def status_text(self) -> str:
        return str(self.screen.query_one("#page-status", Static).render())

    @on(Button.Pressed, "#start-upgrade")
    def adopt(self) -> None:
        from mmw.tui.site.adopt_flow import AdoptPage, AdoptRun

        def chosen(choice):
            if choice is None:
                return
            run = AdoptRun(None, choice)
            self.app.start_job(run, lambda _: run.succeeded and self.open_path(choice.path))
        self.app.push_screen(AdoptPage(None), chosen)

    @on(Button.Pressed, "#start-apply")
    def pick_bundle(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        from mmw.tui.site.apply_flow import recent_paths
        recent = recent_paths()
        self.app.push_screen(PathPickPage("Apply a bundle", "a bundle .tar, or a stage directory",
                                          recent[0] if recent else "", dirs_only=False, suffixes=(".tar",)),
                             lambda path: path and self.apply_path(path))

    @on(Button.Pressed, "#start-pypi")
    def pick_wheelhouse(self) -> None:
        from mmw.site.pypi_layer import DIST_SUFFIXES
        from mmw.tui.path_pick import PathPickPage

        def picked(wheels) -> None:
            if wheels:
                self.app.push_screen(PathPickPage("Where the mirror goes", "an empty folder, or a new one",
                                                  self._suggested[-1] if self._suggested else "", new=True),
                                     lambda at: at and self.make_pypi(str(wheels), str(at)))
        self.app.push_screen(PathPickPage("New PyPI mirror from a folder", "A wheelhouse: a folder of wheels and "
                                          "sdists, or one file", dirs_only=False, suffixes=DIST_SUFFIXES), picked)

    def make_pypi(self, wheels: str, at: str, anyway: bool = False) -> None:
        self._busy(True)
        self._note(f"Making a mirror at {at} from {wheels}…")
        self._make_pypi(wheels, at, anyway)

    @work(thread=True, exclusive=True, group="start-pypi", exit_on_error=False)
    def _make_pypi(self, wheels: str, at: str, anyway: bool) -> None:
        from pathlib import Path

        from mmw.commands.site_packages import make_pypi_mirror
        from mmw.site.apply import MaybeUnmounted
        try:
            lines = make_pypi_mirror(Path(at), [Path(wheels)], anyway=anyway)
        except MaybeUnmounted as e:
            self.app.call_from_thread(self._ask_unmounted, str(e), wheels, at)
            return
        except Exception as e:  # noqa: BLE001 — said on the page, whatever it is
            self.app.call_from_thread(self._failed, error_words(e))
            return
        self.app.call_from_thread(self._made_pypi, at, lines)

    def _ask_unmounted(self, why: str, wheels: str, at: str) -> None:
        from mmw.tui.ui.dialog import ConfirmDialog
        self._busy(False)
        self._note("")
        self.app.push_screen(ConfirmDialog("Make a new mirror there?", escape(why), confirm_label="Make it anyway",
                                           confirm_variant="warning", cancel_variant="default"),
                             lambda ok: ok and self.make_pypi(wheels, at, anyway=True))

    def _made_pypi(self, at: str, lines: list[str]) -> None:
        from mmw.tui.site.packages import tell_lines
        self._busy(False)
        tell_lines(self.app, "New PyPI mirror", lines)
        self.open_path(at)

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
                self.app.call_from_thread(self._note, error_words(e))
                return
            from mmw.tui.site.install_flow import offer_install
            self.app.call_from_thread(offer_install, self, path, e, lambda: self.open_path(path),
                                      lambda text, _kind: self._note(text))
            return
        except (SshError, ValueError, LookupError) as e:
            self.app.call_from_thread(self._note, error_words(e))   # key auth, host key, mmw missing there: said plainly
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
        self.app.mirror_changed()

    def _note(self, text: str) -> None:
        self.query_one("#start-note", Static).update(text)

    def _busy(self, on: bool) -> None:
        for b in self.query(Button):
            b.disabled = on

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
            self.app.call_from_thread(self._failed, error_words(e))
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
        from mmw.tui.site.apply_flow import ApplyRun
        # After a first apply, the mirror it made is this machine's now
        # (none, if it failed before making a root).
        self.app.start_job(ApplyRun(choice), lambda _: self.app.mirror_changed())
