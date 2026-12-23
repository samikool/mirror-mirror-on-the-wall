"""Networks — named downselects of the mirror, and where they are published.

The logic lives in `tui/networks.py`; this page lists networks beside their
detail and turns keys into flows. Publish, dry run and bundle start in the
Publish section (`app.start_transfer`); certs is a `PublishFlows` page flow.
"""
import asyncio

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from mmw.tui.ui.markup import escape
from textual.widgets import Label, ListItem, ListView

from mmw.core import config
from mmw.core.words import words
from mmw.tui import networks
from mmw.tui.modals import DeleteProgressModal
from mmw.tui.network_screens import AddNetworkPage, EditNetworkPage
from mmw.tui.publish_flows import PublishFlows
from mmw.tui.sections.network_detail import NetworkDetail
from mmw.tui.ui.dialog import ConfirmDialog
from mmw.tui.ui.list_detail import ListDetail
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button, safe_id


class NetworksPage(Page):
    TITLE = "Networks"
    SCROLLS = False
    HELP = ("A network is what gets published, and where. Dry run counts what a publish\n"
            "would link without writing; transfer carries it to an offline network, as one\n"
            ".tar (bundle) or a folder of hardlinks (stage); certs generates the network's\n"
            "TLS key and CSR (and checks a signed cert). k: custom .debs this network adds to\n"
            "an upstream mirror it publishes, and how that mirror is signed.\n"
            "Publish, dry run and transfer run in the Publish section (4) — keep browsing meanwhile.\n"
            "Publish chooses repository points by date and where to serve them.\n"
            "Transfer chooses From, To and how; retained history belongs to repositories.\n"
            "More… has both for every network in one go (mmw publish --quiet, mmw bundle), the PyPI and\n"
            "VS Code files the last sync couldn't get, and mmw's installer on its own (mmw installer).")
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("e", "edit", "Edit"),
        Binding("d", "remove", "Remove"),
        Binding("r", "verb('dry_run')", "Dry run"),
        Binding("p", "verb('publish')", "Publish"),
        Binding("t", "verb('bundle')", "Transfer"),
        # Off the footer and the bar (they must fit 80 columns): under More….
        Binding("c", "certs", "Certs", show=False),
        Binding("k", "packages", "Packages", show=False),
        Binding("h", "history", "History", show=False),
        Binding("P", "publish_all", "Publish every network…", show=False),
        Binding("T", "transfer_all", "Transfer every network…", show=False),
        Binding("m", "retry", "Retry or count missing files…", show=False),
        Binding("i", "installer", "Write mmw's installer…", show=False),
    ]
    MORE = ("certs", "packages", "history", "publish_all", "transfer_all", "retry", "installer")

    def __init__(self):
        super().__init__()
        self._names: list[str] = []
        self._seen_cfg = None
        self._rebuild_lock = asyncio.Lock()
        self._flows = None
        self._seen_transfers = 0

    def compose_body(self) -> ComposeResult:
        yield ListDetail(ListView(id="net-list"), NetworkDetail(), id="net-panes")

    def compose_actions(self) -> ComposeResult:
        # Editing the network · moving it (the dry run before what it
        # previews) · occasional tools. One primary: see `_primary`.
        yield Button("Add", id="btn-net-add", compact=True)
        yield Button("Edit", id="btn-net-edit", compact=True)
        yield Button("Remove", id="btn-net-remove", variant="error", compact=True)
        yield Button("Dry run", id="btn-net-dry-run", compact=True)
        yield Button("Publish", id="btn-net-publish", variant="primary", compact=True)
        yield Button("Transfer…", id="btn-net-bundle", compact=True)

    async def on_mount(self) -> None:
        # A transfer finishing while this section is the one showing: re-read
        # the detail now, not only on the next visit (on_screen_resume).
        self.app.transfer_finished_signal.subscribe(self, self._transfer_finished)
        await self.refresh_rows(select=self.app.start_network)       # `mmw publish -n NAME`
        self.query_one("#net-list", ListView).focus()

    def _transfer_finished(self, _: object) -> None:
        if self.app.screen is self and self._seen_cfg is self.app.cfg:
            self._seen_transfers = self.app.transfers_finished
            self._show_detail(force=True)      # republished: re-check its figures

    def on_screen_resume(self) -> None:
        super().on_screen_resume()
        if self._seen_transfers != self.app.transfers_finished:
            # Something was published or bundled since: the detail is stale.
            self._seen_transfers = self.app.transfers_finished
            if self._seen_cfg is self.app.cfg:
                self._show_detail(force=True)
        if self._seen_cfg is not None and self._seen_cfg is not self.app.cfg:
            self.run_worker(self.refresh_rows(), group="net-rows")

    # ── list ─────────────────────────────────────────────────────────────────

    def _network(self, name: str | None) -> "config.NetworkConfig | None":
        return next((n for n in self.app.cfg.networks if n.name == name), None)

    def highlighted(self) -> "config.NetworkConfig | None":
        lst = self.query_one("#net-list", ListView)
        if lst.index is None or not (0 <= lst.index < len(self._names)):
            return None
        return self._network(self._names[lst.index])

    async def refresh_rows(self, select: str | None = None) -> None:
        async with self._rebuild_lock:
            lst = self.query_one("#net-list", ListView)
            keep = select or (self._names[lst.index] if lst.index is not None
                              and lst.index < len(self._names) else None)
            self._seen_cfg = self.app.cfg
            self._names = sorted(n.name for n in self.app.cfg.networks)
            await lst.clear()
            await lst.extend([ListItem(Label(escape(n)), id=safe_id(n, prefix="net-"))
                              for n in self._names])
            lst.index = (self._names.index(keep) if keep in self._names
                         else (0 if self._names else None))
            self._show_detail()

    def _show_detail(self, *, force: bool = False) -> None:
        net = self.highlighted()
        self.query_one(NetworkDetail).show(net, self.app.cfg, force=force)
        self._primary(net)

    def _primary(self, net) -> None:
        """The main way this network leaves: Publish when it has a publish
        root (or neither destination), Transfer when it only has a transfer
        output."""
        transfer = net is not None and net.root is None and net.bundle_dir is not None
        self.query_one("#btn-net-publish", Button).variant = "default" if transfer else "primary"
        self.query_one("#btn-net-bundle", Button).variant = "primary" if transfer else "default"

    @on(ListView.Highlighted, "#net-list")
    def _highlighted(self) -> None:
        self._show_detail()

    # ── actions ──────────────────────────────────────────────────────────────

    def action_history(self) -> None:
        from mmw.tui.history import HistoryPage
        net = self.highlighted()
        if net is None:
            self.notify("Select a network first.", severity="warning")
            return
        self.app.push_screen(HistoryPage(network=net.name))

    def action_add(self) -> None:
        self.start_flow(self._add)

    def action_edit(self) -> None:
        self.start_flow(self._edit)

    def action_remove(self) -> None:
        self.start_flow(self._remove)

    @on(Button.Pressed, "#btn-net-add")
    def _add_pressed(self) -> None:
        self.action_add()

    @on(Button.Pressed, "#btn-net-edit")
    def _edit_pressed(self) -> None:
        self.action_edit()

    @on(Button.Pressed, "#btn-net-remove")
    def _remove_pressed(self) -> None:
        self.action_remove()

    def action_verb(self, verb: str) -> None:
        net = self.highlighted()
        if net is None:
            self.notify("Select a network first.", severity="warning")
            return
        if verb == "certs":
            if self._flows is None:
                self._flows = PublishFlows(self.app, lambda: self.app.cfg)
            self.start_flow(lambda: self._flows.certs(net))
            return
        # Publish, dry run and bundle run in the Publish section, which keeps
        # them going while other sections are browsed.
        self.start_flow(lambda: self._start_transfer(verb, net))

    async def _start_transfer(self, verb: str, net: "config.NetworkConfig") -> None:
        await start_transfer(self, verb, net)

    def action_packages(self) -> None:
        net = self.highlighted()
        if net is None:
            self.notify("Select a network first.", severity="warning")
            return
        from mmw.tui.packages import NetworkPackagesPage
        self.app.push_screen(NetworkPackagesPage(net), lambda _: self._show_detail(force=True))

    @on(Button.Pressed, "#btn-net-publish")
    def _publish_pressed(self) -> None:
        self.action_verb("publish")

    @on(Button.Pressed, "#btn-net-dry-run")
    def _dry_run_pressed(self) -> None:
        self.action_verb("dry_run")

    @on(Button.Pressed, "#btn-net-bundle")
    def _bundle_pressed(self) -> None:
        self.action_verb("bundle")

    def action_certs(self) -> None:
        """A once-per-network job: under More…, and `c`."""
        self.action_verb("certs")

    # ── every network, and what is rare ──────────────────────────────────────

    def action_publish_all(self) -> None:
        self.start_flow(lambda: self._every("publish"))

    def action_transfer_all(self) -> None:
        self.start_flow(lambda: self._every("bundle"))

    async def _every(self, verb: str) -> None:
        from mmw.tui.transfer_all import PublishAllPage, TransferAllPage
        to = "root" if verb == "publish" else "bundle_dir"
        nets = [n for n in self.app.cfg.networks if getattr(n, to) is not None]
        skipped = [n for n in self.app.cfg.networks if n not in nets]
        if not nets:
            self.notify("No network has a " + ("publish root" if verb == "publish" else "transfer output")
                        + " — set one in Edit.", severity="warning")
            return
        picked = await self.app.push_screen_wait((PublishAllPage if verb == "publish" else TransferAllPage)(nets, skipped))
        if picked is not None:
            await self.app.start_transfers(picked[0], nets, choice=picked[1])

    def action_retry(self) -> None:
        from mmw.tui.retry_missing import ask_retry
        net = self.highlighted()
        self.start_flow(lambda: ask_retry(self, net.name if net is not None else None))

    def action_installer(self) -> None:
        self.start_flow(self._installer)

    async def _installer(self) -> None:
        """`mmw installer --out DIR [-n NETWORK]`."""
        import platform
        from pathlib import Path

        from mmw.commands.installer import write
        from mmw.tui.ui.form import ChoiceField, PathField
        from mmw.tui.ui.form_page import FormPage
        nets, net = self.app.cfg.networks, self.highlighted()
        picked = await self.app.push_screen_wait(FormPage(
            "Write mmw's installer",
            [ChoiceField("For", [(f"A machine like this one — {platform.machine()}", ""),
                                 *((f"{n.name} — {', '.join(n.runtime_arches)}, Python {n.runtime_python}", n.name)
                                   for n in nets)], net.name if net is not None else "", id="installer-for"),
             PathField("Write to", str(net.bundle_dir or Path.cwd()) if net is not None else str(Path.cwd()),
                       id="installer-out", required=True, new=True, browse_title="Write the installer to")],
            "Write", note="One mmw-VERSION-ARCH.tar per architecture: the far side installs mmw from it, offline, and "
                          "updates with it. The first one downloads what it is made of."))
        if picked is None:
            return
        self.set_status("Making the installer…")

        def say(text: str) -> None:
            self.app.call_from_thread(self.set_status, f"mmw installer: {text}")
        try:
            paths = await asyncio.to_thread(lambda: write(self.app.cfg, Path(picked["installer-out"]),
                                                          picked["installer-for"] or None, progress=say))
        except Exception as e:  # noqa: BLE001 — no network, no wheel, a full disk: said on the page
            self.set_status(f"mmw installer not written: {words(e)}", "error")
            return
        self.set_status("Wrote " + ", ".join(map(str, paths)), "ok")

    async def _add(self) -> None:
        cfg = self.app.cfg
        available = await asyncio.to_thread(networks.available, cfg)
        if not available:
            # Before the first sync there is nothing to publish; an empty
            # wizard would refuse with "select at least one repository",
            # which blames the user for a list they could not have filled.
            self.notify("No mirrors to publish yet — sync at least one repository first.",
                        severity="warning")
            return
        net = await self.app.push_screen_wait(
            AddNetworkPage(available, {n.name for n in cfg.networks}))
        if net is None:
            return
        try:
            await self.app.save_config(lambda c: networks.with_network(c, net))
        except Exception as e:  # noqa: BLE001 — shown on the page
            self.set_status(f"Not added: {words(e)}", "error")
            return
        await self.refresh_rows(select=net.name)

    async def _edit(self) -> None:
        net = self.highlighted()
        if net is None:
            self.notify("Select a network first.", severity="warning")
            return
        cfg = self.app.cfg
        available = await asyncio.to_thread(networks.available, cfg)
        edited = await self.app.push_screen_wait(EditNetworkPage(
            net, available, existing_names={n.name for n in cfg.networks}))
        if edited is None:
            return
        try:
            await self.app.save_config(lambda c: networks.replace_network(
                config.as_seen(c, "networks", net), net.name, edited))
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Not saved: {words(e)}", "error")
            return
        from mmw.commands.network import settle_edit, shared_note
        # A rename moves the network's certs and bundle ledger with it; only published
        # trees no kept mirror shares are offered for deletion.
        left = await asyncio.to_thread(settle_edit, cfg, self.app.cfg, net, edited)
        for problem in left.problems:
            self.notify(problem, severity="warning", timeout=12)
        await self.refresh_rows(select=edited.name)
        if left.note:
            self.notify(left.note, timeout=12)
        if left.shared:
            self.notify(shared_note(left, edited), timeout=12)
        if left.dirs:
            paths = "\n".join(f"  [dim]{escape(str(d))}[/dim]" for d in left.dirs)
            if await self.app.push_screen_wait(ConfirmDialog(
                    "Delete published files?",
                    f"Delete published files for removed mirror(s)?\n{paths}",
                    confirm_label="Yes", cancel_label="No")):
                await self.app.push_screen_wait(
                    DeleteProgressModal(f"Deleting published files — {edited.name}", left.dirs))

    async def _remove(self) -> None:
        net = self.highlighted()
        if net is None:
            return
        if not await self.app.push_screen_wait(ConfirmDialog(
                "Remove network", f"Remove network [b]{escape(net.name)}[/b]?\n"
                "Its transfer records are removed with it; repository history stays.", "Remove")):
            return
        try:
            await self.app.save_config(lambda c: networks.without_network(c, net.name))
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Not removed: {words(e)}", "error")
            return
        await self.refresh_rows()
        from mmw.commands.network import others_note, settle_removal
        left = await asyncio.to_thread(settle_removal, self.app.cfg, net)
        for problem in left.problems:
            self.notify(problem, severity="warning")
        if left.dirs:
            if await self.app.push_screen_wait(ConfirmDialog(
                    "Delete published files?",
                    f"Also delete all published files?\n  [dim]{escape(str(net.root))}[/dim]"
                    + (f"\n{escape(others_note(left))}" if left.others else ""),
                    confirm_label="Yes", cancel_label="No")):
                await self.app.push_screen_wait(
                    DeleteProgressModal(f"Deleting — {net.name}", left.dirs, left.root))


async def start_transfer(page, verb: str, net: "config.NetworkConfig", *, when: str | None = None) -> None:
    """Ask Publish's or Transfer's questions where the user is, then hand the
    run to the Publish section. `when`: a point's date, filled in as the
    publish's As of or the transfer's To (Repository history's row actions)."""
    busy = page.app.active_transfer
    if busy is not None and busy.running:
        # Before any question: picking delta/full only to be refused is
        # worse than being refused. (start_transfer checks again.)
        page.notify(f"Already working on {busy.network_name} — see the Publish section.",
                    severity="warning")
        return
    choice = None
    if verb in ("publish", "bundle"):
        # Asked here, where the user is, before the section switches.
        from mmw.tui.point_pages import BundlePickPage, PublishPickPage
        mirror_dir = page.app.cfg.settings.mirror_dir
        def read_status():
            from mmw.commands.bundle import available_transfer_dates
            from mmw.core.pool import Pool
            from mmw.core.snapshots import snapshot_status
            with Pool(mirror_dir, read_only=True) as pool:
                status = snapshot_status(pool, net.name, net.root)
            try:
                dates = available_transfer_dates(net, mirror_dir, cfg=page.app.cfg)
            except ValueError:
                dates = ()  # The form's preview explains missing points.
            from mmw.core.points import network_signature_notes
            warnings = network_signature_notes(net, page.app.cfg, mirror_dir) if verb == "publish" else []
            return status, dates, warnings
        status, dates, warnings = await asyncio.to_thread(read_status)
        repos, due = None, None
        if verb == "bundle":
            from mmw.core.repos import network_repos
            from mmw.core.runtime import installer_due
            repos = await asyncio.to_thread(network_repos, net, page.app.cfg, mirror_dir)
            try:                                     # it reads the pool: never on the screen's thread
                due = await asyncio.to_thread(installer_due, net, mirror_dir)
            except Exception:  # noqa: BLE001 — a default, never a failure
                due = status.last_bundle is None
        pick = (PublishPickPage(net, status, available_dates=dates, when=when, warnings=warnings) if verb == "publish"
                else BundlePickPage(net, status, mirror_dir, repos=repos, installer_due=due,
                                    available_dates=dates, until=when))
        choice = await page.app.push_screen_wait(pick)
        if choice is None:
            return          # cancelled — never falls back to a default silently
    await page.app.start_transfer(verb, net, choice=choice)
