"""Local instances from the far-side TUI (Mirror → Local instances…): what
`mmw site local list` shows, and Add, Remove and Update — each through the
same `commands.site.local_*` function as `mmw site local …`."""
from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Static

from mmw.site.db import error_words
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


def local_roots(mset) -> list:
    """The mirror's roots on this machine: each keeps its own list of local
    instances (`--root` on the CLI)."""
    from mmw.site.mset import LocalRoot
    return [r for r in (mset.roots if mset is not None else []) if isinstance(r, LocalRoot)]


def pick_local_root(page, then) -> None:
    """`then(root)` with the root whose local instances these are: the one on
    this machine, or the one picked when there are several — as `--root`."""
    roots = local_roots(page.app.mset)
    if not roots:
        page.set_status("No root of this mirror is on this machine — run mmw site there for this.", "warning")
        return
    if len(roots) == 1:
        then(roots[0])
        return
    from mmw.tui.site.home import where
    from mmw.tui.ui.dialog import MoreMenu
    by_name = {r.info.name: r for r in roots}
    page.app.push_screen(
        MoreMenu("Local instances", [(n, f"{n} · {where(r.info.location)}", "", True) for n, r in by_name.items()],
                 heading="Which root? Each keeps its own local instances"),
        lambda name: name in by_name and then(by_name[name]))


def start_local_update(page, root) -> None:
    """`mmw site local update --root ROOT`, as a job in Activity. With no
    local instances, said where you are — nothing to run."""
    from pathlib import Path

    from mmw.commands.site import NO_LOCAL_UPDATE, local_instances, local_update
    from mmw.tui.site.home import ActionRun
    app, mset, at = page.app, page.app.mset, Path(root.info.path)

    def read() -> None:
        try:
            found = local_instances(at, mset=mset)
        except Exception as e:  # noqa: BLE001 — said where you are
            app.call_from_thread(page.set_status, str(e), "error")
            return
        app.call_from_thread(start, [(n, n) for n, _path in found])

    def start(rows) -> None:
        if not rows:
            page.set_status(NO_LOCAL_UPDATE, "warning")
            return

        def job(_progress):
            said, failed = [], []
            if local_update(at, mset=mset, say=said.append, err=failed.append):
                raise RuntimeError("; ".join(failed + said))
            return said
        app.start_job(ActionRun("Updating local instances", rows, job, lambda said: "\n".join(said)),
                      lambda _: _reload_where_shown(app))
    page.run_worker(read, thread=True, group="local-update-read", exit_on_error=False)


def _reload_where_shown(app) -> None:
    for screen in app.screen_stack:
        if isinstance(screen, LocalInstancesPage):
            screen.reload()


class LocalInstancesPage(Page):
    """Each local instance this site serves (`mmw site local list`), and Add,
    Remove and Update."""

    TITLE = "Local instances"
    HELP = ("Another mmw instance on this side — its folder repositories, kept current there by hand,\n"
            "cron or CI — served here without it running and without writing to it (mmw site local).\n"
            "a: add one (its directory, holding mmw.toml); d: remove the selected one (what it brought\n"
            "stays served); u: bring every one in now — it runs in Activity.")
    SCROLLS = False
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("d", "remove", "Remove"),
        Binding("u", "update", "Update"),
    ]
    _BUTTONS = {"btn-local-add": "add", "btn-local-remove": "remove", "btn-local-update": "update"}

    def __init__(self, root):
        from pathlib import Path

        from mmw.tui.site.home import where
        super().__init__()
        self.reading = True
        self._found: list[tuple[str, str]] = []
        self._root = root
        self._at = Path(root.info.path)              # `--root`: whose list this is
        self.subtitle = f"root {root.info.name} · {where(root.info.location)}"

    def compose_body(self) -> ComposeResult:
        yield Static("", id="local-none", markup=False)
        table = DataTable(id="local-table", cursor_type="row", zebra_stripes=True)
        table.add_columns("Network", "Instance")
        yield table

    def compose_actions(self) -> ComposeResult:
        yield Button("Add…", id="btn-local-add", variant="primary", compact=True)
        yield Button("Remove…", id="btn-local-remove", compact=True)
        yield Button("Update", id="btn-local-update", compact=True)

    def on_mount(self) -> None:
        self.reload()

    def on_button_pressed(self, event) -> None:
        action = self._BUTTONS.get(event.button.id or "")
        if action:
            event.stop()
            getattr(self, f"action_{action}")()

    def check_action(self, action: str, parameters) -> bool | None:
        if action in ("remove", "update") and not self._found:
            return False
        return super().check_action(action, parameters)

    # ── reading ─────────────────────────────────────────────────────────────

    def reload(self) -> None:
        self.reading = True
        self._read()

    @work(thread=True, exclusive=True, group="local-read", exit_on_error=False)
    def _read(self) -> None:
        from mmw.commands.site import local_instances
        try:
            found, why = local_instances(self._at, mset=self.app.mset), ""
        except Exception as e:  # noqa: BLE001 — no root here, a database it can't read: said
            found, why = [], error_words(e)
        self.app.call_from_thread(self._show, found, why)

    def _show(self, found: list[tuple[str, str]], why: str) -> None:
        from mmw.commands.site import NO_LOCAL
        if not self.is_attached:
            return
        self._found = found
        table = self.query_one("#local-table", DataTable)
        table.clear()
        for network, path in found:
            table.add_row(network, Text(path), key=network)
        table.display = bool(found)
        self.query_one("#local-none", Static).update(
            why or ("" if found else f"{NO_LOCAL} Add one: an mmw instance's directory, holding its mmw.toml."))
        self.query_one("#btn-local-add").display = not why
        for b in ("#btn-local-remove", "#btn-local-update"):
            self.query_one(b).display = bool(found)
        self.refresh_bindings()
        self.reading = False

    # ── add ─────────────────────────────────────────────────────────────────

    def action_add(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        self.app.push_screen(PathPickPage("Add a local instance", "its directory — the one holding its mmw.toml"),
                             lambda path: path and self.add_path(path))

    @work(thread=True, exclusive=True, group="local-add", exit_on_error=False)
    def add_path(self, path: str) -> None:
        """The instance's directory: its network (asked when it has several), then added."""
        from mmw.site.local import instance_networks
        try:
            networks = instance_networks(path)      # its mmw.toml — maybe on a share: off the UI thread
        except ValueError as e:                     # the CLI's own words: "no mmw instance at …"
            self.app.call_from_thread(self.set_status, str(e), "error")
            return
        if len(networks) == 1:
            self._add(path, networks[0])
        elif not networks:
            self.app.call_from_thread(self.set_status, f"the instance at {path} has no networks to serve", "error")
        else:
            self.app.call_from_thread(self._ask_network, path, networks)

    def _ask_network(self, path: str, networks: list[str]) -> None:
        from mmw.tui.ui.dialog import MoreMenu
        self.app.push_screen(
            MoreMenu("Add a local instance", [(n, n, "", True) for n in networks],
                     heading=f"Which network? The instance at {path} has several"),
            lambda network: network in networks and self._add_in_thread(path, network))

    @work(thread=True, exclusive=True, group="local-add", exit_on_error=False)
    def _add_in_thread(self, path: str, network: str) -> None:
        self._add(path, network)

    def _add(self, path: str, network: str) -> None:
        """**Blocking**, from a worker: `mmw site local add`."""
        from pathlib import Path

        from mmw.commands.site import local_add
        said: list[str] = []
        code = local_add(Path(path), network, self._at, mset=self.app.mset, say=said.append, err=said.append)
        text = " ".join(said).replace("bring it in with: mmw site local update", "bring it in with Update (u)")
        self.app.call_from_thread(self._said, text, "error" if code else "ok")

    def _said(self, text: str, kind: str) -> None:
        if self.is_attached:
            self.set_status(text, kind)
            self.reload()

    # ── remove ──────────────────────────────────────────────────────────────

    def _selected(self) -> str | None:
        if not self._found:
            return None
        table = self.query_one("#local-table", DataTable)
        row = min(max(table.cursor_row, 0), len(self._found) - 1)
        return self._found[row][0]

    def action_remove(self) -> None:
        from mmw.commands.site import LOCAL_REMOVE_KEEPS
        from mmw.tui.ui.dialog import ConfirmDialog
        network = self._selected()
        if network is None:
            return
        self.app.push_screen(
            ConfirmDialog(f"Remove {network}?",
                          f"mmw stops bringing {network} in — {LOCAL_REMOVE_KEEPS}.", "Remove"),
            lambda yes: yes and self._remove(network))

    @work(thread=True, exclusive=True, group="local-remove", exit_on_error=False)
    def _remove(self, network: str) -> None:
        from mmw.commands.site import local_remove
        said: list[str] = []
        code = local_remove(network, self._at, mset=self.app.mset, say=said.append, err=said.append)
        self.app.call_from_thread(self._said, " ".join(said), "error" if code else "ok")

    # ── update ──────────────────────────────────────────────────────────────

    def action_update(self) -> None:
        if self._found:
            start_local_update(self, self._root)
