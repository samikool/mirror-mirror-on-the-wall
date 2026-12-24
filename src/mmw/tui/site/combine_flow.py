"""Combine…: what `mmw site combine` does, from the Repositories page — the
recipe of an APT suite, or of merged PyPI and VS Code: start it, edit it,
reapply it, stop it; and blocking one package."""
from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.widgets import Static

from mmw.site.recipe import UNIONS
from mmw.tui.ui.markup import escape as esc
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


def _words(text: str) -> list[str]:
    return text.replace(",", " ").split()


class CombinePage(Page):
    """What a repository keeps combined. Dismissed with what to ask of
    `LocalRoot.combine` (its arguments), or None."""

    TITLE = "Combine"

    def __init__(self, repo: str, label: str, suite: str, days: list[str], keys: list[str], recipe: dict | None):
        super().__init__()
        self.subtitle = f"{label} · {suite}" if suite else label
        self._repo, self._suite, self._days, self._keys, self._recipe = repo, suite, days, keys, recipe
        self._union = repo in UNIONS
        self.AUTO_FOCUS = ("#combine-days" if recipe is None else
                           "#combine-blocked" if self._union else "#combine-arches")

    def compose_body(self) -> ComposeResult:
        from mmw.tui.ui.form import Form, TextField
        r = self._recipe
        if self._union:
            yield Static("Every package any network sends is served together, and stays so with each bundle. Of one "
                         "file two networks send, the newer point says everything: its bytes, whether it is yanked. A "
                         "package leaves when it is blocked, or when the merge is started again from the newest points.",
                         id="combine-warning")
        else:
            yield Static("Each architecture and component comes from the newest day that has it, and stays so with each "
                         "bundle. A day that lacks one is no longer signed by upstream: mmw writes its Release and signs "
                         "it with the key below, served beside the repository — clients must trust that key, and keep "
                         "upstream's for days that have them all.", id="combine-warning")
        if r is not None:
            yield Static("\n".join(esc(line) for line in r["lines"]), id="combine-now")
        fields = []
        if r is None or self._union:
            fields.append(TextField("Days" if r is None else "Start again from", " ".join(self._days) if r is None else "",
                                    id="combine-days", hint="By date: 2026-11-01 2026-11-02. Empty: each network's newest"
                                    if r is None else "By date, for Start again. Empty: each network's newest"))
        if self._union:
            if r is not None:
                fields.append(TextField("Blocked", " ".join(r["blocked"]), id="combine-blocked",
                                        hint="Never served, also when a bundle brings it: " +
                                        ("requests numpy" if self._repo == "pypi" else "ms-python.python")))
        else:
            fields += [
                TextField("Architectures", " ".join(r["arches"]) if r else "", id="combine-arches",
                          hint="To keep: amd64 arm64" + ("" if r else ". Empty: those the days have")),
                TextField("Components", " ".join(r["components"]) if r else "", id="combine-components",
                          hint="To keep: main universe" + ("" if r else ". Empty: those the days have")),
                TextField("Site key", (r or {}).get("key") or (self._keys[0] if self._keys else ""), id="combine-key",
                          hint="A signing key here (Signing keys, K)" if self._keys else
                          "Its name: a signing key on the root that serves this repository")]
        yield Form(*fields)

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-combine-cancel", compact=True)
        if self._recipe is None:
            yield Button("Combine…", id="btn-combine-go", variant="warning", compact=True)
            return
        yield Button("Save…", id="btn-combine-go", variant="primary", compact=True)
        yield Button("Reapply", id="btn-combine-again", compact=True)
        if self._union:
            yield Button("Start again…", id="btn-combine-restart", variant="warning", compact=True)
        yield Button("Stop…", id="btn-combine-stop", variant="warning", compact=True)

    def _values(self) -> dict:
        from mmw.tui.ui.form import Form
        return self.query_one(Form).values()

    @on(Button.Pressed, "#btn-combine-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-combine-again")
    def _again(self) -> None:
        self.dismiss({"track": self._suite or None, "again": True})

    @on(Button.Pressed, "#btn-combine-stop")
    def _stop(self) -> None:
        self.dismiss({"track": self._suite or None, "stop": True})

    @on(Button.Pressed, "#btn-combine-restart")
    def _restart(self) -> None:
        self.dismiss({"whens": _words(self._values()["combine-days"])})

    @on(Button.Pressed, "#btn-combine-go")
    def _go(self) -> None:
        v, r = self._values(), self._recipe
        if self._union:
            if r is None:
                self.dismiss({"whens": _words(v["combine-days"])})
                return
            blocked = _words(v["combine-blocked"])
            block, unblock = [b for b in blocked if b not in r["blocked"]], [b for b in r["blocked"] if b not in blocked]
            if not block and not unblock:
                self.set_status("Nothing changed.", "error")
                return
            self.dismiss({"block": block, "unblock": unblock})
            return
        key, arches, components = v["combine-key"].strip(), _words(v["combine-arches"]), _words(v["combine-components"])
        days = _words(v.get("combine-days", ""))
        if not key:
            self.set_status("Say which site key signs it.", "error")
        elif len(days) == 1:
            self.set_status("Name two or more days of the suite, or none.", "error")
        elif r is not None and not (arches and components):
            self.set_status("Say what to keep: at least one architecture and one component.", "error")
        else:
            self.dismiss({"track": self._suite, "whens": days, "key": key, "arches": arches, "components": components})


class BlockPage(Page):
    """One package kept out of merged PyPI or VS Code, or let in again."""

    TITLE = "Block a package"
    AUTO_FOCUS = "#block-name"

    def __init__(self, repo: str, label: str, name: str = ""):
        super().__init__()
        self.subtitle, self._repo, self._name = label, repo, name

    def compose_body(self) -> ComposeResult:
        from mmw.tui.ui.form import Form, TextField
        yield Static("It leaves the pages and the served files at once, and stays out when a bundle brings it — until it "
                     "is unblocked.", id="block-says")
        yield Form(TextField("Project" if self._repo == "pypi" else "Extension", self._name, id="block-name",
                             hint="As pip installs it: requests" if self._repo == "pypi" else "Its id: ms-python.python"))

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-block-cancel", compact=True)
        yield Button("Unblock…", id="btn-block-undo", compact=True)
        yield Button("Block…", id="btn-block-go", variant="warning", compact=True)

    @on(Button.Pressed, "#btn-block-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-block-go")
    def _block(self) -> None:
        self._ask("block")

    @on(Button.Pressed, "#btn-block-undo")
    def _unblock(self) -> None:
        self._ask("unblock")

    def _ask(self, what: str) -> None:
        from mmw.tui.ui.form import Form
        name = self.query_one(Form).values()["block-name"].strip()
        if not name:
            self.set_status("Name the package.", "error")
            return
        self.dismiss({what: [name]})
