"""A folder repository's own .debs: what is in the folder, add some, remove
one — `mmw packages list / add / remove --into FOLDER`."""
import asyncio
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.widgets import Label, ListItem, ListView

from mmw.core import layers
from mmw.core.words import words
from mmw.tui.ui.dialog import ConfirmDialog
from mmw.tui.ui.markup import escape
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


class FolderPackagesPage(Page):
    TITLE = "Packages"
    SCROLLS = False
    HELP = ("The .deb files of a folder repository. Add copies a file, or a folder of them, in; Remove deletes\n"
            "the file from the folder. The next sync puts the change in the repository's index.")

    def __init__(self, source):
        super().__init__()
        self.source, self.subtitle = source, f"{source.name} · {source.folder}"
        self._names: list[str] = []

    def compose_body(self) -> ComposeResult:
        yield ListView(id="folder-debs")

    def compose_actions(self) -> ComposeResult:
        yield Button("Add…", id="btn-folder-add", variant="primary", compact=True)
        yield Button("Remove", id="btn-folder-remove", variant="error", compact=True)

    def on_mount(self) -> None:
        self.query_one("#folder-debs").focus()
        self.start_flow(self._list)

    async def _list(self) -> None:
        cfg = self.app.cfg
        rows = await asyncio.to_thread(layers.list_packages, cfg, cfg.settings.mirror_dir, None, self.app.cfg_dir)
        self._names = [name for where, location, name in rows if where == self.source.name and location == "folder"]
        listing = self.query_one("#folder-debs", ListView)
        await listing.clear()
        await listing.extend([ListItem(Label(escape(n))) for n in self._names])
        listing.index = 0 if self._names else None
        self.set_status(f"{len(self._names)} package file(s)")

    @on(Button.Pressed, "#btn-folder-add")
    def _add_pressed(self) -> None:
        self.start_flow(self._add)

    async def _add(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        picked = await self.app.push_screen_wait(PathPickPage(
            "Add packages", "A .deb file, or a folder of them", dirs_only=False, suffixes=(".deb",)))
        if picked is None:
            return
        cfg = self.app.cfg
        try:
            out = await asyncio.to_thread(lambda: layers.add_packages(
                cfg, cfg.settings.mirror_dir, [Path(picked)], into=self.source.name, config_dir=self.app.cfg_dir))
        except (ValueError, OSError) as e:
            self.set_status(words(e), "error")
            return
        await self._list()
        self.set_status(f"Added {len(out.copied)}" + (f", {len(out.skipped)} already there" if out.skipped else "")
                        + f" — sync {self.source.name} to publish them.", "ok")

    @on(Button.Pressed, "#btn-folder-remove")
    def _remove_pressed(self) -> None:
        self.start_flow(self._remove)

    async def _remove(self) -> None:
        index = self.query_one("#folder-debs", ListView).index
        if index is None or not 0 <= index < len(self._names):
            self.set_status("Highlight a package to remove.", "warning")
            return
        name = self._names[index]
        if not await self.app.push_screen_wait(ConfirmDialog(
                "Remove package", f"Delete [b]{escape(name)}[/b] from {escape(self.source.folder)}? The next sync drops "
                f"it from {escape(self.source.name)}.", "Remove")):
            return
        cfg = self.app.cfg
        try:
            await asyncio.to_thread(lambda: layers.remove_package(
                cfg, cfg.settings.mirror_dir, name, into=self.source.name, config_dir=self.app.cfg_dir))
        except (ValueError, OSError) as e:
            self.set_status(words(e), "error")
            return
        await self._list()
        self.set_status(f"Removed {name} — sync {self.source.name} to drop it from the index.", "ok")
