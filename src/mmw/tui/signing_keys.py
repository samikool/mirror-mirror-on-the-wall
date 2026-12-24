"""Signing keys — the keys mmw signs repositories with (`mmw signing-key`)."""
import asyncio
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from mmw.tui.ui.markup import escape
from textual.widgets import Input, Label, ListItem, ListView, TextArea

from mmw.commands.signing_key import ending
from mmw.core import disk_io
from mmw.core.signing import Keyring, SigningError
from mmw.core.words import words
from mmw.tui.ui.dialog import ConfirmDialog
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


class SigningKeysPage(Page):
    TITLE = "Signing keys"
    HINT = ("Keys mmw signs your own repositories with. Generate one, or import an armoured "
            "private key. Export shows the public key clients install.")
    HELP = ("Export public shows the key clients install. More… has the private key, to move a key to another\n"
            "machine or back it up (mmw signing-key export --private), and saves the key shown to a file.")
    BINDINGS = [Binding("p", "export_private", "Export private…", show=False),
                Binding("s", "save_shown", "Save the key shown…", show=False)]
    MORE = ("export_private", "save_shown")

    def __init__(self, keyring_root: Path | None = None, in_use=None):
        """The config's keyring (the pool directory's), or — on the far side —
        a site's: `keyring_root` and `in_use(name) -> [what it signs]`."""
        super().__init__()
        self._key_rows = []
        self._shown: tuple[str, bool] | None = None        # the key in the box: (name, whether its private half)
        self._root, self._in_use = keyring_root, in_use

    def compose_body(self) -> ComposeResult:
        yield ListView(id="keys-list")
        yield Input(placeholder="name for a new or imported key, e.g. tools", id="key-name", compact=True)
        yield TextArea("", id="key-armor", read_only=True)

    def compose_actions(self) -> ComposeResult:
        yield Button("Generate", id="btn-key-generate", compact=True)
        yield Button("Import…", id="btn-key-import", compact=True)
        yield Button("Export public", id="btn-key-export", compact=True)
        yield Button("Delete", id="btn-key-delete", variant="warning", compact=True)

    def on_mount(self) -> None:
        # Its own worker, not a flow: a flow is one-at-a-time, and a Generate
        # pressed while the first listing finishes would be turned away.
        self.run_worker(self._reload(), group="keys-load", exit_on_error=False)

    def _keyring(self) -> Keyring:
        return Keyring(self._root if self._root is not None else self.app.cfg.settings.mirror_dir)

    def _users(self, name: str) -> list[str]:
        if self._in_use is not None:
            return list(self._in_use(name))
        return [s.name for s in self.app.cfg.sources if getattr(s, "key", None) == name]

    async def _reload(self) -> None:
        try:
            self._key_rows, weak = await asyncio.to_thread(
                lambda: (self._keyring().list(), self._keyring().weaknesses()))
        except SigningError as e:
            self.set_status(str(e), "error")
            return
        listing = self.query_one("#keys-list", ListView)
        await listing.clear()
        for k in self._key_rows:
            users = self._users(k.name)
            await listing.append(ListItem(Label(
                f"{escape(k.name)}  [dim]{k.fingerprint}  {k.created}{ending(k)}[/]"
                + (f"  signs {escape(', '.join(users))}" if users else "")
                + "".join(f"\n  [$mmw-warn]⚠ {escape(why)}[/]" for why in weak.get(k.name, ())))))
        if not self._key_rows:
            self.set_status("No signing keys yet — type a name and Generate.")

    def _selected(self):
        index = self.query_one("#keys-list", ListView).index
        return self._key_rows[index] if index is not None and 0 <= index < len(self._key_rows) else None

    def _typed_name(self) -> str:
        return self.query_one("#key-name", Input).value.strip()

    @on(Button.Pressed, "#btn-key-generate")
    def _generate(self) -> None:
        self.start_flow(self._generate_flow)

    async def _generate_flow(self) -> None:
        try:
            key = await asyncio.to_thread(self._keyring().generate, self._typed_name())
        except SigningError as e:
            self.set_status(str(e), "error")
            return
        self.query_one("#key-name", Input).value = ""
        await self._reload()
        self.set_status(f"Generated {key.name}.", "ok")

    @on(Button.Pressed, "#btn-key-import")
    def _import(self) -> None:
        self.start_flow(self._import_flow)

    async def _import_flow(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        picked = await self.app.push_screen_wait(PathPickPage(
            "Import a private key", "An armoured private key file (.asc, .key)", dirs_only=False))
        if picked is None:
            return
        name = self._typed_name() or Path(picked).stem
        try:
            text = await asyncio.to_thread(disk_io.ops.read_text, Path(picked))
            key = await asyncio.to_thread(self._keyring().import_armored, text, name)
            weak = (await asyncio.to_thread(self._keyring().weaknesses)).get(key.name)
        except UnicodeDecodeError:
            self.set_status(f"{picked} isn't an armoured private key (it is no text file)", "error")
            return
        except (OSError, SigningError) as e:
            self.set_status(words(e), "error")
            return
        await self._reload()
        if weak:
            self.set_status(f"Imported {key.name}, but {'; '.join(weak)}.", "warning")
        else:
            self.set_status(f"Imported {key.name}.", "ok")

    @on(Button.Pressed, "#btn-key-export")
    def _export(self) -> None:
        self.start_flow(self._export_flow)

    async def _export_flow(self) -> None:
        key = self._selected()
        if key is None:
            self.set_status("Highlight a key to export.", "warning")
            return
        armor = await asyncio.to_thread(self._keyring().public_armor, key.name)
        self.query_one("#key-armor", TextArea).text = armor
        self._shown = (key.name, False)
        self.set_status(f"{key.name}'s public key — clients install it to trust what it signs.")

    def action_export_private(self) -> None:
        self.start_flow(self._export_private_flow)

    async def _export_private_flow(self) -> None:
        from mmw.commands.signing_key import PRIVATE_KEY
        key = self._selected()
        if key is None:
            self.set_status("Highlight a key to export.", "warning")
            return
        if not await self.app.push_screen_wait(ConfirmDialog(
                f"Show {key.name}'s private key?", PRIVATE_KEY, "Show it", confirm_variant="warning")):
            return
        try:
            armor = await asyncio.to_thread(self._keyring().private_armor, key.name)
        except SigningError as e:
            self.set_status(str(e), "error")
            return
        self.query_one("#key-armor", TextArea).text = armor
        self._shown = (key.name, True)
        self.set_status(f"{key.name}'s PRIVATE key, below. More… saves it to a file only you can read.", "warning")

    def action_save_shown(self) -> None:
        self.start_flow(self._save_shown_flow)

    async def _save_shown_flow(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        if self._shown is None:
            self.set_status("Export a key first — what is shown is what is saved.", "warning")
            return
        name, private = self._shown
        picked = await self.app.push_screen_wait(PathPickPage(
            "Save the key", f"the folder to write {name}'s {'PRIVATE' if private else 'public'} key in"))
        if picked is None:
            return
        dest = Path(picked) / f"{name}{'-private' if private else ''}.asc"
        text = self.query_one("#key-armor", TextArea).text
        try:
            if await asyncio.to_thread(disk_io.ops.exists, dest):
                raise FileExistsError(f"{dest} is there already — nothing was written")
            if private:
                from mmw.core.certs import write_private_key
                await asyncio.to_thread(write_private_key, dest, text.encode())
            else:
                await asyncio.to_thread(disk_io.ops.write_text, dest, text)
        except OSError as e:
            self.set_status(f"Not saved: {words(e)}", "error")
            return
        self.set_status(f"Saved {dest}.", "ok")

    @on(Button.Pressed, "#btn-key-delete")
    def _delete(self) -> None:
        self.start_flow(self._delete_flow)

    async def _delete_flow(self) -> None:
        key = self._selected()
        if key is None:
            self.set_status("Highlight a key to delete.", "warning")
            return
        users = self._users(key.name)
        if users:
            self.set_status(f"{key.name!r} signs {', '.join(users)} — change that source first.", "error")
            return
        if not await self.app.push_screen_wait(ConfirmDialog(
                "Delete signing key",
                f"Delete [b]{escape(key.name)}[/b]? Anything it signed can no longer be re-signed "
                "with it.", "Delete")):
            return
        await asyncio.to_thread(self._keyring().remove, key.name)
        await self._reload()
        self.set_status(f"Deleted {key.name}.", "ok")
