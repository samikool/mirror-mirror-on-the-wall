"""Adopting from the far-side TUI: a folder of APT trees mmw didn't make,
PyPI and VS Code mirrors (bandersnatch, vscodeoffline), or a tree apply.py
manages, looked at and checked first — what was found,
where it goes, what isn't adopted — then adopted. The same steps as
`mmw site adopt`; the trees themselves are never changed."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.widgets import Input, Label, Select, Static

from mmw.site.db import error_words
from mmw.tui.ui.form import ChoiceField, Form, TextField, ToggleField
from mmw.tui.site.run_view import RunView
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


@dataclass(frozen=True)
class AdoptChoice:
    path: str
    as_base: str | None
    key: str | None
    break_lock: bool = False
    root: str | None = None                 # the root of the mirror it goes into (None: the one asked for)
    repo: str | None = None                 # into this repository (None: by what its Release says)


def _run_adopt(root: str | None, c: AdoptChoice, dry_run: bool, said=None) -> tuple[int, list[str]]:
    """**Blocking.** `mmw site adopt`, its lines kept. `said(text)`: how far
    hashing has got, now and then (never more than a few times a second)."""
    import time

    from mmw.commands.site import adopt
    from mmw.core.format import fmt_size
    lines: list[str] = []

    def hashing(where):
        seen, last = [0, 0], [0.0]

        def tick(_rel: str, size: int) -> None:
            seen[0] += 1
            seen[1] += size
            now = time.monotonic()
            if said is not None and now - last[0] > 0.25:
                last[0] = now
                said(f"{where}: {seen[0]:,} files done ({fmt_size(seen[1])})")
        return tick
    from mmw.site.ssh import parse_location
    far = root is not None and parse_location(root)[0] == "ssh"  # never this one's ~
    code = adopt(Path(c.path) if far else Path(c.path).expanduser(), Path(root) if root else None, c.repo, c.as_base or None,
                 Path(c.key).expanduser() if c.key else None, False, dry_run, True,
                 break_lock=c.break_lock,
                 say=lines.append, err=lines.append, hashing=hashing, said=said)
    return code, lines


class AdoptPage(Page):
    """Step 1: what to adopt, and how — Look shows what was found and checked."""

    TITLE = "Adopt existing trees"
    AUTO_FOCUS = "#adopt-path"
    HELP = ("Takes over APT trees mmw didn't make: each is checked against its Release and\n"
            "indexes and linked into this mirror, its newest suite served. A suite this mirror\n"
            "already has joins it; a new one needs where it is served (deb.debian.org/debian).\n"
            "Files that differ, bad signatures and strays are adopted as they are and marked;\n"
            "`mmw site verify --points` checks them (`check-signatures` too, once a key is here).\n"
            "A bandersnatch (PyPI) or vscodeoffline (VS Code) mirror becomes a point of that\n"
            "repository, its files checked against its index; no Served at needed.\n"
            "A mirror over ssh adopts there: the folder is on its host, the key file on this one.")

    def __init__(self, root: str | None, roots: list[tuple[str, str]] = (), repos: list[tuple[str, str]] = ()):
        """`roots`: (name, location) of the mirror's, offered when there are
        several; `repos`: (label, key) a tree can be adopted into."""
        super().__init__()
        from mmw.site.ssh import parse_location
        self._roots, self._repos = list(roots), list(repos)
        self._root = root
        self._host = parse_location(root)[1] if root else None
        self._looked: AdoptChoice | None = None
        if root is None:
            self.subtitle = "Make the mirror folder you have an mmw mirror, in place"
            self.HELP = ("Choose the existing mirror folder: an apply.py mirror, a copied published tree,\n"
                         "or one another tool keeps (apt-mirror, debmirror, rsync, bandersnatch, vscodeoffline). It becomes this machine's\n"
                         "mirror: the files stay where they are, served as they are — no bundle needed.\n"
                         "A tree under its host (…/deb.debian.org/debian) is served there; else say where.\n"
                         "Stop what writes to it first. Look checks the files; Adopt converts them.")

    def compose_body(self) -> ComposeResult:
        yield Form(
            *([ChoiceField("Into root", [(f"{name} — {at}", at) for name, at in self._roots], self._root, id="adopt-root",
                           hint="The files are linked into it: the folder has to be on the same machine, best on its disk.")]
              if len(self._roots) > 1 else []),
            TextField(f"Folder on {self._host}" if self._host else "Folder", "", id="adopt-path",
                      placeholder="where the trees are: /srv/www"),
            TextField("Served at", "", id="adopt-as",
                      placeholder="HOST/PATH, for a repository new here (a tree under its host: there)"),
            TextField("Key file", "", id="adopt-key", placeholder="upstream's public key (else this mirror's keys)"),
            *([ChoiceField("Repository", [("By what its Release says", ""), *((label, key) for label, key in self._repos)],
                           "", id="adopt-repo", hint="Name it when the trees belong to one already here that they don't match.")]
              if self._repos else []),
            *([] if self._root is not None else [ToggleField('Clear a stale lock', False, id='adopt-break-lock',
                  hint='Only if the previous mmw process is gone. Look never clears the lock.')]))
        yield Static("", id="adopt-report")

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-adopt-cancel", compact=True)
        yield Button("Look", id="btn-adopt-look", compact=True)
        yield Button("Adopt", id="btn-adopt-go", variant="primary", compact=True)

    def choice(self) -> AdoptChoice:
        values = self.query_one(Form).values()
        return AdoptChoice(values["adopt-path"].strip(), values.get("adopt-as", "").strip() or None,
                           values.get("adopt-key", "").strip() or None,
                           bool(values.get('adopt-break-lock', False)), values.get("adopt-root") or None,
                           values.get("adopt-repo") or None)

    @on(Input.Changed)
    @on(Select.Changed)
    def _changed(self, _event=None) -> None:
        self._looked = None

    @on(Select.Changed, "#adopt-root")
    def _root_changed(self, event: Select.Changed) -> None:
        from mmw.site.ssh import parse_location
        self._root = event.value
        self._host = parse_location(event.value)[1]
        self.query_one("#field-adopt-path .field-label", Label).update(f"Folder on {self._host}" if self._host else "Folder")

    @on(Button.Pressed, "#btn-adopt-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-adopt-look")
    def _look_pressed(self) -> None:
        c = self.choice()
        if not c.path:
            self.set_status("Say which folder.", "error")
            return
        self._looked = None                     # looking again: its progress shows, its answer replaces
        self.query_one("#adopt-report", Static).update("looking and checking…")
        self._look(c)

    @work(thread=True, exclusive=True, group="adopt-look", exit_on_error=False)
    def _look(self, c: AdoptChoice) -> None:
        try:
            code, lines = _run_adopt(self._root, c, dry_run=True, said=self._said)
        except Exception as e:  # noqa: BLE001 — shown on the page
            code, lines = 1, [error_words(e)]
        self.app.call_from_thread(self._show, c, code, lines)

    def _said(self, text: str) -> None:
        """From the worker: how far looking has got."""
        def show() -> None:
            if self.is_attached and self._looked is None:
                self.query_one("#adopt-report", Static).update(Text(f"looking and checking… {text}"))
        self.app.call_from_thread(show)

    def _show(self, c: AdoptChoice, code: int, lines: list[str]) -> None:
        if not self.is_attached:
            return
        self._looked = c if code == 0 else None
        self.query_one("#adopt-report", Static).update(Text("\n".join(lines), style=None if code == 0 else "yellow"))
        self.set_status("" if code == 0 else "Not yet — see above.", "info" if code == 0 else "error")

    @on(Button.Pressed, "#btn-adopt-go")
    def _go(self) -> None:
        c = self.choice()
        if self._looked != c:
            self.set_status("Look first: adopting goes ahead with what Look found.", "error")
            return
        self.dismiss(c)


class AdoptRun(RunView):
    """Step 2: adopting — hashing and linking take a while on a big tree.
    It can't be stopped part-way: Stop is off."""

    TITLE = "Adopting"
    UNIT = "files"

    def __init__(self, root: str | None, choice: AdoptChoice):
        super().__init__(None, [])
        self._root, self._choice = root, choice
        self.subtitle = choice.path

    def started(self) -> None:
        self.query_one("#btn-run-stop", Button).disabled = True
        self.query_one("#run-rate", Static).update("adopting — each file is read and linked into the store…")

    def job(self, progress, stop):
        return _run_adopt(self._root, self._choice, dry_run=False,
                          said=lambda text: progress("phase", text=f"adopting — {text}"))

    def _done(self, outcome) -> None:
        code, lines = outcome
        self.query_one("#run-done", Static).update(Text("\n".join(lines), style=None if code == 0 else "yellow"))
        if code != 0:
            self._failed_once = True
            self.app.refused("\n".join(lines))         # a lock a dead run left: offered to be broken
        self.set_status("adopted" if code == 0 else "nothing adopted", "info" if code == 0 else "error")
        self._finish()
