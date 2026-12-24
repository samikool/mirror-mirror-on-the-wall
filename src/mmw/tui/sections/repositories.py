"""Sources — what mmw mirrors. List grouped by host, detail beside it.

All state lives in `RepositoryList` (tui/repositories.py); this page renders
it and turns keys into calls on it.
"""
import asyncio
from urllib.parse import urlparse

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from mmw.tui.ui.markup import escape
from textual.widgets import Input, Label, ListItem, ListView, Static

from mmw.core import config, pool as pool_mod
from mmw.core.format import fmt_size
from mmw.core.words import words
from mmw.providers import get_provider
from mmw.tui import provider_ui, repositories
from mmw.tui.modals import DeleteProgressModal
from mmw.tui.repositories import RepositoryList, Row, replace_source, without_sources
from mmw.tui.ui.dialog import ConfirmDialog
from mmw.tui.ui.list_detail import ListDetail
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button, safe_id


def _dimension(values: list[str], limit: int = 4) -> str:
    """An empty list means *all* — rendering it blank would hide the most
    important thing about a repository."""
    if not values:
        return "[i]all[/]"
    head = ", ".join(escape(v) for v in values[:limit])
    return head + (f"  [dim]+{len(values) - limit} more[/]" if len(values) > limit else "")


def source_line(model: RepositoryList, src: config.SourceConfig) -> str:
    tick = "[$mmw-selected]✓[/]" if model.is_selected(src) else " "
    arrow = "▼" if src.name in model.expanded else "▶"
    if src.name in model.expanded:
        count = ""
    elif model.unresolved(src):
        # "(0)" for a repository that mirrors everything reads as broken. It
        # is not counted yet, which is a different statement.
        count = "  [dim](all — resolved at sync)[/]"
    else:
        count = f"  [dim]({len(model.mirrors_of(src))})[/]"
    # The path, not the whole URL: the row sits under its host heading, and
    # the path is what tells /debian from /debian-security.
    provider = get_provider(src.provider)
    path = (provider.source_summary(src) if provider.fields
            else (urlparse(src.url).path or "").rstrip("/"))
    where = f"  [$mmw-path]{escape(path)}[/]" if path else ""
    return f" {tick} {arrow} [b]{escape(src.name)}[/]{count}{where}"


def _meta(label: str) -> str:
    """`label` dimmed and padded to the pane's 13-column label gutter."""
    return f"[dim]{escape(label)}[/]" + " " * max(1, 13 - len(label))


def mirror_line(model: RepositoryList, src: config.SourceConfig, m: config.MirrorConfig) -> str:
    tick = "[$mmw-selected]✓[/]" if m.name in model.selection else " "
    labelled = get_provider(m.provider).unit_label(m)
    if labelled is not None:
        main, dimmed = labelled
        label = f"{escape(main)}  [dim]{escape(dimmed)}[/]"
    elif m.name.startswith(src.name + "-"):
        label = escape(m.name[len(src.name) + 1:])
    else:
        label = escape(m.name)
    return f"     {tick} {label}"


def source_detail(model: RepositoryList, src: config.SourceConfig) -> str:
    d = get_provider(src.provider).describe(src)
    lines = [f"[b $primary]{escape(src.name)}[/]", ""]
    for label, value in d.fields:
        shown = _dimension(value) if isinstance(value, list) else escape(str(value))
        lines.append(_meta(label) + shown)
    lines.append(_meta("Mirrors") + str(len(model.mirrors_of(src))))
    for flag in d.flags:
        lines.append(_meta(flag) + "[$mmw-ok]yes[/]")
    lines += ["", f"[dim]{escape(d.location_label)}[/]", f"[$mmw-path]{escape(d.location)}[/]"]
    return "\n".join(lines)


def mirror_detail(m: config.MirrorConfig) -> str:
    lines = [f"[b $primary]{escape(m.name)}[/]", "", _meta("Provider") + escape(m.provider)]
    lines += [_meta(label) + escape(value)
              for label, value in get_provider(m.provider).unit_describe(m)]
    lines += ["", "[dim]Source[/]", f"[$mmw-path]{escape(m.source_url or '')}[/]"]
    return "\n".join(lines)


class RepositoriesPage(Page):
    TITLE = "Sources"
    SCROLLS = False
    HELP = ("Edit is the only way to [i]narrow[/i] a repository — adding can only widen it.\n"
            "s syncs the ticked repositories, or all of them when none are ticked.\n"
            "r retries missing VS Code and PyPI files using saved metadata, without a full sync.\n"
            "k adds your own .debs — to a folder repository, or to an upstream mirror per network;\n"
            "K lists a folder repository's packages; f shows its sources file for clients.\n"
            "n says what a sync would download, and downloads nothing (mmw dry-run).\n"
            "Prune drops packages no index references; wipe deletes every downloaded byte;\n"
            "c previews what each repository keep_points choice frees.\n"
            "t adds a past point: a Debian or Ubuntu repository as it was on a date, from its "
            "snapshot archive.\n"
            "m merges the highlighted repository into another URL of the same archive (http and https, "
            "or a renamed host): one history.")
    BINDINGS = [
        Binding("space", "tick", "Tick"),
        Binding("ctrl+a", "tick_all", "Tick all"),
        Binding("slash", "find", "Find"),
        Binding("a", "add", "Add"),
        Binding("e", "edit", "Edit"),
        Binding("d", "remove", "Remove"),
        Binding("p", "prune", "Prune pool", show=False),
        Binding("ctrl+w", "wipe", "Wipe pool", show=False),
        Binding("s", "sync", "Sync"),
        Binding("r", "retry_failed", "Retry missing", show=False),
        Binding("f", "sources_file", "Sources file", show=False),
        Binding("k", "add_packages", "Add packages", show=False),
        Binding("c", "keep_costs", "Keep costs", show=False),
        Binding("t", "past_point", "Add a past point…", show=False),
        Binding("h", "history", "History", show=False),
        Binding("v", "check_points", "Check points", show=False),
        Binding("V", "verify_pool", "Verify pool…", show=False),
        Binding("m", "merge_into", "Merge into…", show=False),
        Binding("n", "dry_run", "Dry run of a sync", show=False),
        Binding("R", "retry_by", "Retry or count missing files…", show=False),
        Binding("K", "folder_packages", "Folder's packages", show=False),
    ]
    MORE = ("dry_run", "retry_by", "add_packages", "folder_packages", "sources_file", "past_point", "history",
            "keep_costs", "merge_into", "check_points", "verify_pool")

    def action_check_points(self):
        from mmw.commands.verify import check_points
        from mmw.tui.check_points import CheckPointsPage
        self.app.push_screen(CheckPointsPage(lambda: check_points(self.app.cfg)))

    def action_verify_pool(self):
        from mmw.tui.verify_pool import VerifyPoolPage

        def done(result) -> None:
            if result == "sync":            # what a repair dropped: everything is re-checked
                self._start(lambda: self.app.start_sync(([], [])))
        self.app.push_screen(VerifyPoolPage(self.app.cfg), done)

    def _repo_of(self, row) -> str | None:
        """The repository a Sources row's history belongs to."""
        from mmw.core.repos import repository_key
        if row is None:
            return None
        if row.kind == 'mirror':
            return repository_key(row.mirror)
        provider = get_provider(row.source.provider)
        return provider.name if provider.repository_scope == 'provider' else row.source.identity

    def action_history(self):
        from mmw.tui.history import HistoryPage
        repo = self._repo_of(self.highlighted())
        self.app.push_screen(HistoryPage(repos=[repo] if repo else None))

    def __init__(self):
        super().__init__()
        self.model: RepositoryList | None = None
        self._rows: list[Row] = []
        self._history_lines: dict[str, str] = {}     # repository → its History line, once read
        self._history_timer = None
        # Rebuilds come from handlers and workers alike (a keypress during the
        # 3 s pool read); interleaved clear/extend pairs collide on row ids.
        self._rebuild_lock = asyncio.Lock()

    def compose_body(self) -> ComposeResult:
        yield Input(placeholder="find by name or URL — esc clears", id="repo-filter",
                    compact=True)
        yield ListDetail(ListView(id="repo-list"), Static("", id="repo-detail"),
                         id="repo-panes")

    def compose_actions(self) -> ComposeResult:
        yield Button("Add", id="btn-repo-add", compact=True)
        yield Button("Edit", id="btn-repo-edit", compact=True)
        yield Button("Remove", id="btn-repo-remove", variant="error", compact=True)
        yield Button("Retry missing", id="btn-repo-retry", compact=True)
        yield Button("Prune pool", id="btn-prune-pool", compact=True)
        yield Button("Wipe pool", id="btn-wipe-pool", variant="warning", compact=True)

    async def on_mount(self) -> None:
        self.model = RepositoryList(self.app.cfg)
        await self.refresh_rows()
        # The list, not the find box (the first focusable widget): an Input
        # swallows typed digits, so 1–4 would stop switching sections.
        self.query_one("#repo-list", ListView).focus()
        self.set_status("Reading the pool…")
        self.run_worker(self._load_pool(), exclusive=True, group="pool")

    async def _load_pool(self) -> None:
        # A pool query: 3290 ms on the live pool's first call. Until it lands
        # the list shows config expansion, which is the right first answer.
        await asyncio.to_thread(self.model.refresh)
        if not self.is_attached:
            return              # replaced while the pool was read (a settings save rebuilds the sections)
        self._history_lines.clear()       # the pool may have changed: a sync, a delete, a prune
        await self.refresh_rows()
        self._status_selection()

    # ── rendering ────────────────────────────────────────────────────────────

    def _item(self, row: Row) -> ListItem:
        if row.kind == "host":
            return ListItem(Label(f"[dim]{escape(row.host)}[/]"),
                            id=safe_id(row.key), classes="host-row", disabled=True)
        if row.kind == "empty":
            return ListItem(Label("     [dim]not listed yet — sync resolves it[/]"),
                            id=safe_id(row.key), disabled=True)
        text = (source_line(self.model, row.source) if row.kind == "source"
                else mirror_line(self.model, row.source, row.mirror))
        item = ListItem(Label(text), id=safe_id(row.key), classes=f"{row.kind}-row")
        ticked = (self.model.is_selected(row.source) if row.kind == "source"
                  else row.mirror.name in self.model.selection)
        item.set_class(ticked, "-ticked")
        return item

    async def refresh_rows(self) -> None:
        async with self._rebuild_lock:
            await self._rebuild()

    async def _rebuild(self) -> None:
        lst = next(self.query("#repo-list").results(ListView), None)
        if lst is None:
            return              # the page is going: nothing to rebuild
        keep = self.highlighted()
        self._rows = self.model.rows()
        await lst.clear()
        await lst.extend([self._item(r) for r in self._rows])
        index = next((i for i, r in enumerate(self._rows)
                      if keep is not None and r.key == keep.key), None)
        if index is None:
            index = next((i for i, r in enumerate(self._rows) if r.kind == "source"), None)
        lst.index = index
        self._show_detail()

    def highlighted(self) -> Row | None:
        """The repository or mirror under the cursor — never a heading, and
        never a row the filter has hidden."""
        lst = self.query_one("#repo-list", ListView)
        if lst.index is None or not (0 <= lst.index < len(self._rows)):
            return None
        row = self._rows[lst.index]
        return row if row.kind in ("source", "mirror") else None

    def _show_detail(self) -> None:
        row = self.highlighted()
        detail = self.query_one("#repo-detail", Static)
        if row is None:
            detail.update("[dim]Nothing highlighted.[/]")
            return
        text = source_detail(self.model, row.source) if row.kind == "source" else mirror_detail(row.mirror)
        repo = self._repo_of(row)
        history = self._history_lines.get(repo)
        detail.update(text + "\n\n" + _meta("History")
                      + (escape(history) if history is not None else "[dim]…[/]"))
        if self._history_timer is not None:
            self._history_timer.stop()
            self._history_timer = None
        if history is None and repo is not None:
            # Read once the cursor rests: one read per row passed would pile up.
            self._history_timer = self.set_timer(0.15, lambda: self._load_history_line(repo))

    @work(thread=True, exit_on_error=False, group="repo-history-line")
    def _load_history_line(self, repo: str) -> None:
        """`mmw history`'s one-line summary of `repo`, off the screen's thread."""
        from mmw.commands.history import repo_line
        try:
            line = repo_line(self.app.cfg, repo)
        except Exception as e:  # noqa: BLE001 — a pane line, never a crash
            line = f"unreadable: {e}"
        self.app.call_from_thread(self._got_history_line, repo, line)

    def _got_history_line(self, repo: str, line: str) -> None:
        if not self.is_attached:
            return
        self._history_lines[repo] = line
        if self._repo_of(self.highlighted()) == repo:
            self._show_detail()

    def on_screen_resume(self) -> None:
        super().on_screen_resume()
        # Back from History (a delete) or a sync: read the History line again.
        if self._history_lines and self.model is not None:
            self._history_lines.clear()
            self._show_detail()
        # Settings may have pointed mmw at a different pool since this page
        # last looked: re-read so the counts describe the pool now in use.
        if self.model is not None and self.model.cfg is not self.app.cfg:
            self.model.cfg = self.app.cfg
            self.run_worker(self._load_pool(), exclusive=True, group="pool")

    def _status_selection(self) -> None:
        summary = self.model.selection_summary()
        self.set_status(f"{summary} selected" if summary else "")

    @on(ListView.Highlighted, "#repo-list")
    def _highlighted(self) -> None:
        self._show_detail()
        self.refresh_bindings()      # f Sources file follows the highlighted repository

    @on(ListView.Selected, "#repo-list")
    async def _selected(self) -> None:
        row = self.highlighted()
        if row is not None and row.kind == "source":
            self.model.toggle_expanded(row.source)
            await self.refresh_rows()

    # ── ticking ──────────────────────────────────────────────────────────────

    async def action_tick(self) -> None:
        row = self.highlighted()
        if row is None:
            return
        if row.kind == "source":
            self.model.toggle_source(row.source)
        else:
            self.model.toggle_mirror(row.mirror)
        await self.refresh_rows()
        self._status_selection()

    async def action_tick_all(self) -> None:
        self.model.toggle_all()
        await self.refresh_rows()
        self._status_selection()

    # ── find ─────────────────────────────────────────────────────────────────

    def action_find(self) -> None:
        self.query_one("#repo-filter", Input).focus()

    @on(Input.Changed, "#repo-filter")
    async def _filter_changed(self, event: Input.Changed) -> None:
        self.model.filter = event.value.strip()
        self.refresh_bindings()
        await self.refresh_rows()

    @on(Input.Submitted, "#repo-filter")
    def _filter_submitted(self) -> None:
        # Enter keeps the filter and hands the keyboard back to the list.
        self.query_one("#repo-list", ListView).focus()

    def action_back(self) -> None:
        box = self.query_one("#repo-filter", Input)
        if box.value or self.focused is box:
            box.value = ""
            self.query_one("#repo-list", ListView).focus()
            return
        super().action_back()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("sources_file", "folder_packages"):
            # Only a folder repository has a sources file mmw writes.
            src = self._highlighted_source() if self.is_mounted and self.model is not None else None
            return getattr(src, "provider", None) == "apt-local"
        if action == "back" and self.is_mounted:
            box = self.query_one("#repo-filter", Input)
            if box.value or self.focused is box:
                return True      # Esc clears the filter here, even at the root
        return super().check_action(action, parameters)

    def on_descendant_focus(self, event) -> None:
        super().on_descendant_focus(event)
        self.refresh_bindings()  # Esc's meaning follows the find box

    # ── edit · remove · add ──────────────────────────────────────────────────
    # Keys and buttons start a worker: push_screen_wait needs one.

    def _start(self, flow) -> None:
        self.start_flow(flow)

    def action_add(self) -> None:
        self._start(self._add)

    def action_edit(self) -> None:
        self._start(self._edit)

    def action_remove(self) -> None:
        self._start(self._remove)

    @on(Button.Pressed, "#btn-repo-add")
    def _add_pressed(self) -> None:
        self.action_add()

    @on(Button.Pressed, "#btn-repo-edit")
    def _edit_pressed(self) -> None:
        self.action_edit()

    @on(Button.Pressed, "#btn-repo-remove")
    def _remove_pressed(self) -> None:
        self.action_remove()

    def _highlighted_source(self) -> config.SourceConfig | None:
        """A mirror row belongs to exactly one repository, so editing or
        removing from there acts on that repository."""
        row = self.highlighted()
        return None if row is None else row.source

    async def _after_write(self) -> None:
        self.model.cfg = self.app.cfg
        # Off the loop: the model re-reads the pool.
        await asyncio.to_thread(self.model.refresh)
        await self.refresh_rows()
        self._status_selection()

    async def _edit(self) -> None:
        src = self._highlighted_source()
        if src is None:
            self.notify("Highlight a repository to edit.", severity="warning")
            return
        others = self.app.cfg.sources
        page = provider_ui.edit_page(src, existing_names={s.name for s in others},
                                     existing_urls={s.identity for s in others})
        if page is None:
            from mmw.providers import get_provider
            self.notify(f"{get_provider(src.provider).label} sources are edited in mmw.toml "
                        "for now.", severity="warning")
            return
        from mmw.tui.provider_form import ProviderEditPage
        if isinstance(page, ProviderEditPage):
            async def save_source(edited):
                await self.app.save_config(lambda c: replace_source(
                    config.as_seen(c, "sources", src), src.identity, edited))
            page.save_source = save_source
        edited = await self.app.push_screen_wait(page)
        if edited is None:
            return
        try:
            if not isinstance(page, ProviderEditPage):
                await self.app.save_config(lambda c: replace_source(
                    config.as_seen(c, "sources", src), src.identity, edited))
        except Exception as e:  # noqa: BLE001 — shown on the page
            self.set_status(f"Not saved: {words(e)}", "error")
            return
        await self._after_write()
        self.notify(f"Updated {edited.name}.")

    def action_add_packages(self) -> None:
        from mmw.tui.packages import AddPackagesPage
        self.app.push_screen(AddPackagesPage())

    def action_sources_file(self) -> None:
        src = self._highlighted_source()
        if getattr(src, "provider", None) != "apt-local":
            return
        from mmw.tui.sources_file import SourcesFilePage
        self.app.push_screen(SourcesFilePage(src))

    def action_folder_packages(self) -> None:
        src = self._highlighted_source()
        if getattr(src, "provider", None) != "apt-local":
            return
        from mmw.tui.folder_packages import FolderPackagesPage
        self.app.push_screen(FolderPackagesPage(src))

    async def _remove(self) -> None:
        targets = self.model.removal_targets(self._highlighted_source())
        if not targets:
            return
        if len(targets) == 1:
            src = targets[0]
            n = len(self.model.mirrors_of(src))
            title = "Remove repository"
            message = (f"Remove [b]{escape(src.name)}[/b] ({n} mirror{'s' if n != 1 else ''})?\n"
                       f"{escape(src.url)}\nThe config entry goes; downloaded files are kept.")
        else:
            title = f"Remove {len(targets)} repositories"
            names = "\n".join(f"  • {escape(s.name)}" for s in targets)
            message = (f"Remove [b]{len(targets)} repositories[/b]?\n{names}\n"
                       "The config entries go; downloaded files are kept.")
        if not await self.app.push_screen_wait(ConfirmDialog(title, message, "Remove")):
            return
        try:
            await self.app.save_config(lambda c: without_sources(c, targets))
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Not removed: {words(e)}", "error")
            return
        self.model.forget(targets)
        await self._after_write()

    async def _add(self) -> None:
        from mmw.tui.add_source import AddSourcePage
        cfg = self.app.cfg
        new_sources = await self.app.push_screen_wait(AddSourcePage(
            existing_units=cfg.configured_units(),
            existing_urls={s.identity for s in cfg.sources}))
        if not new_sources:
            return
        counts = {"added": 0, "updated": 0}

        def merge(c: config.Config) -> config.Config:
            merged, counts["added"], counts["updated"] = repositories.merge_new_sources(
                c, new_sources)
            return merged
        try:
            await self.app.save_config(merge)
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Not added: {words(e)}", "error")
            return
        if not (counts["added"] or counts["updated"]):
            self.notify("Nothing new — everything selected is already configured.")
            return
        await self._after_write()
        self.notify(f"Sources: {repositories.added_summary(counts['added'], counts['updated'])}.")

    # ── the pool ─────────────────────────────────────────────────────────────
    # Helpers are called as `repositories.<name>` so tests can stand in a busy pool.

    def action_prune(self) -> None:
        self._start(self._prune)

    def action_wipe(self) -> None:
        self._start(self._wipe)

    @on(Button.Pressed, "#btn-prune-pool")
    def _prune_pressed(self) -> None:
        self.action_prune()

    def action_keep_costs(self) -> None:
        self._start(self._keep_costs)

    async def _keep_costs(self) -> None:
        """What each repository keep_points choice would free."""
        self.set_status("Working out what each keep_points choice frees (a pool read per choice)…")
        try:
            table = await asyncio.to_thread(repositories.keep_costs, self.app.cfg)
        except Exception as e:  # noqa: BLE001 — a pool from before points, a busy one
            self.set_status(f"Can't say yet: {e}", "warning")
            return
        if not table:
            self.set_status("No repository keeps points yet.")
            return
        from mmw.commands.prune import settings_for_costs
        nets = settings_for_costs(self.app.cfg)
        lines = []
        for name, rows in table.items():
            now = nets[name].keep_points if name in nets else None
            lines.append(f"{name}:  " + " · ".join(f"{c}: {fmt_size(b)}" + (" (now)" if c == now else "")
                                                     for c, _n, b in rows))
        self.set_status("")
        await self.app.push_screen_wait(ConfirmDialog(
            "What each keep_points choice frees",
            "\n".join(lines) + "\nAgainst keeping every point, the other retention rules as set. "
                                 "Change it in Settings or the repository (Points to keep).", "Close"))

    @on(Button.Pressed, "#btn-wipe-pool")
    def _wipe_pressed(self) -> None:
        self.action_wipe()

    async def _prune(self) -> None:
        self.set_status("Working out what a prune removes…")
        try:
            dropping, files, size = await asyncio.to_thread(repositories.prune_preview, self.app.cfg)
        except Exception as e:  # noqa: BLE001 — said, then asked anyway
            dropping, files, size = 0, 0, 0
            self.set_status(f"Could not work out what a prune removes: {e}", "warning")
        else:
            self.set_status("")
        what = (f"It removes {files:,} file(s), freeing {fmt_size(size)}"
                + (f" — {dropping:,} old point(s) past their retention rules go first." if dropping else ".")
                if files or dropping else "Nothing is orphaned now.")
        from mmw.commands.prune import history_loss_lines
        losses = await asyncio.to_thread(history_loss_lines, self.app.cfg)
        loss_note = ''.join(f'⚠ {line}\n' for line in losses)
        if not await self.app.push_screen_wait(ConfirmDialog(
                "Prune the package pool",
                "Remove pool packages no configured repository's index references?\n"
                f"{what}\n{loss_note}"
                "Refs of repositories removed from the config are cleaned up too.\n"
                "Published network trees keep their own hardlinks until republished.",
                "Prune")):
            return
        self.set_status("Pruning…")
        try:
            def progress(done: int, total: int) -> None:
                self.app.call_from_thread(
                    self.set_status, f"Pruning… {done:,} of {total:,} orphaned packages removed")
            removed, freed = await asyncio.to_thread(repositories.prune_pool, self.app.cfg, progress)
        except (pool_mod.PoolBusy, ValueError) as e:
            # A running sync's downloads are unreferenced until it reconciles,
            # and with nothing configured every blob looks unwanted: either
            # way pruning now would delete what must be kept.
            self.set_status(str(e), "error")
            return
        if removed == 0:
            self.set_status("Pool is clean — no orphaned packages.", "ok")
            return
        # The pool is the truth behind every count on screen.
        await self._after_write()
        self.set_status(f"Removed {removed:,} orphaned package(s), freed {fmt_size(freed)}.",
                        "ok")

    async def _wipe(self) -> None:
        mirror_dir = self.app.cfg.settings.mirror_dir
        pool_dir = mirror_dir / ".pool"
        # Worth the query: this is the most destructive button in the app,
        # and "delete the pool" is an abstraction until it has a size.
        got = await asyncio.to_thread(repositories.pool_scale, mirror_dir)
        scale = (f"[b]{got[0]:,}[/b] packages · [b]{fmt_size(got[1])}[/b]\n"
                 if got and got[0] else "")
        if not await self.app.push_screen_wait(ConfirmDialog(
                "⚠  Wipe the package pool",
                f"Delete [b]{escape(str(pool_dir))}[/b]?\n{scale}"
                "This is every package and metadata file mmw has downloaded — the pool IS "
                "the storage. The next sync re-downloads all of it.\n"
                "Kept: mmw.toml, keys/, certs/, and any published network tree.",
                "Wipe")):
            return
        # Refused up front if a sync holds the pool — before the progress
        # modal, not after.
        if await asyncio.to_thread(repositories.pool_busy, mirror_dir):
            self.set_status("A sync is using the pool — wiping it now would delete files it "
                            "is still writing. Stop the sync first.", "error")
            return
        await self.app.push_screen_wait(DeleteProgressModal("Wiping pool", [pool_dir]))
        # Whatever the walk could not remove (a stale lock file, say).
        try:
            await asyncio.to_thread(pool_mod.wipe, mirror_dir)
        except pool_mod.PoolBusy as e:
            self.set_status(str(e), "error")
            return
        await self._after_write()
        self.set_status("Pool wiped. The next sync rebuilds it.", "ok")

    # ── merge ────────────────────────────────────────────────────────────────

    def action_merge_into(self) -> None:
        """Fold the highlighted repository into another URL of the same archive."""
        self._start(self._merge_into)

    async def _merge_into(self) -> None:
        from mmw.commands.merge import describe, merge_into, preview
        from mmw.core.repo_merge import _merged_config, mergeable
        from mmw.tui.pick import PickPage
        from mmw.tui.ui.dialog import ConfirmDialog
        src = self._highlighted_source()
        if src is None:
            self.notify("Highlight the repository to merge first.", severity="warning")
            return
        if not mergeable(src):
            self.notify(f"{src.name}: only APT repositories can be merged — a merge joins one archive "
                        "mirrored from two URLs.", severity="warning")
            return
        others = [s for s in self.app.cfg.sources if s.identity != src.identity and mergeable(s)]
        if not others:
            self.notify("There is no other APT repository to merge it into.", severity="warning")
            return
        options = [f"{s.name} ({s.identity})" for s in others]
        choice = await self.app.push_screen_wait(PickPage(
            "Merge into…", f"{src.name}'s history joins the repository you pick, and {src.name} "
            "leaves the config", options))
        if not choice:
            return
        if len(choice) != 1:
            self.notify("Pick one repository to merge into.", severity="warning")
            return
        target = others[options.index(choice[0])]
        try:
            older, newer, plan = await asyncio.to_thread(preview, self.app.cfg, src.identity, target.identity)
        except (LookupError, ValueError) as e:
            self.notify(str(e), severity="error")
            return
        if plan.already:
            self.notify(f"{older} and {newer} are already one repository.")
            return
        if plan.proof is None:
            self.notify(f"Nothing shows {src.name} and {target.name} are one repository: no identical "
                        "Release, no suite in common.", severity="error", timeout=10)
            return
        if not await self.app.push_screen_wait(ConfirmDialog(
                "Merge repositories?", describe(plan), confirm_label="Merge")):
            return
        try:
            result = await asyncio.to_thread(merge_into, self.app.cfg, None, older, newer, confirmed=True)
            await self.app.save_config(lambda c: _merged_config(c, older, newer))
        except Exception as e:  # noqa: BLE001 — said on the page
            self.set_status(f"Not merged: {words(e)}", "error")
            return
        await self._after_write()
        self.notify(" ".join(result.lines))

    # ── past point ───────────────────────────────────────────────────────────

    def action_past_point(self) -> None:
        """Add a past point to the highlighted repository — or say why it can't."""
        from mmw.commands.past_points import has_archive
        from mmw.core.past_points import NoArchive
        src = self._highlighted_source()
        if src is None:
            self.notify("Highlight a Debian or Ubuntu repository first.", severity="warning")
            return
        if getattr(src, "provider", "apt") != "apt" or not has_archive(src.identity):
            self.notify(str(NoArchive(src.name)), severity="warning", timeout=10)
            return
        self._start(lambda: self.app.open_past_point(repo=src.identity))

    # ── sync ─────────────────────────────────────────────────────────────────

    def action_sync(self) -> None:
        """Sync the ticked repositories — or everything when nothing is ticked."""
        selection = self.model.sync_request()
        self._start(lambda: self.app.start_sync(selection))

    def action_dry_run(self) -> None:
        """What syncing the ticked repositories (or all) would download."""
        selection = self.model.sync_request()
        self._start(lambda: self.app.start_sync(selection, dry_run=True))

    def action_retry_by(self) -> None:
        from mmw.tui.retry_missing import ask_retry
        self._start(lambda: ask_retry(self, None, self.model.sync_request()))

    @on(Button.Pressed, "#btn-repo-retry")
    def action_retry_failed(self) -> None:
        """Use the same selection as sync, but read the saved VS Code index."""
        selection = self.model.sync_request()
        self._start(lambda: self.app.start_sync(selection, retry_failed=True))
