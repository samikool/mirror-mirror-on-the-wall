"""`MmwApp` — the one TUI. Sections are modes; see docs/history/tui-overhaul.md."""
import asyncio
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

from textual.binding import Binding
from textual.signal import Signal
from textual.theme import Theme

from mmw.core import config
from mmw.core.words import words
from mmw.tui.navigation import SECTION_MODES, SECTIONS
from mmw.tui.sections.networks import NetworksPage
from mmw.tui.sections.publish import PublishSection
from mmw.tui.sections.repositories import RepositoriesPage
from mmw.tui.sections.settings import SettingsPage
from mmw.tui.sections.setup import SetupPage
from mmw.tui.sections.sync import SyncSection
from mmw.tui.ui.sectioned import SectionedApp


class MmwApp(SectionedApp):
    TITLE = "mmw"
    SECTIONS = SECTIONS
    BUSY_NOTE = "a sync or transfer is running — update once it's done"
    MODES = {
        "repositories": RepositoriesPage,
        "networks": NetworksPage,
        "sync": SyncSection,
        "publish": PublishSection,
        "settings": SettingsPage,
        "setup": SetupPage,
    }
    BINDINGS = [
        Binding("u", "update", "Update mmw", show=False),
    ]

    def __init__(self, cfg: "config.Config | None", cfg_dir: Path, *,
                 initial_section: str = "repositories", mirror_dir: Path | None = None,
                 max_connections: int | None = None,
                 start_sync_with: "tuple[list[config.MirrorConfig], bool] | None" = None,
                 start_sync_selection: "tuple[object, bool] | None" = None,
                 start_past: "tuple[str | None, str | None, str | None] | None" = None,
                 start_network: str | None = None):
        if initial_section not in (*SECTION_MODES, "setup"):
            raise ValueError(f"unknown section {initial_section!r} "
                             f"(one of: {', '.join(SECTION_MODES)})")
        super().__init__()
        # No config yet: the app opens on Setup and carries on from there.
        self._initial_section = "setup" if cfg is None else initial_section
        # `mmw sync`: mirrors already resolved (and reported) by the CLI, and
        # whether it is a dry run. Started once the Sync section is showing.
        self._start_sync_with = start_sync_with
        self._start_sync_selection = start_sync_selection
        # `mmw sync --as-of/--from-url` without --quiet: (as_of, from_url, repo),
        # opened on the Add a past point page, already looking.
        self._start_past = start_past
        self.start_network = start_network      # `mmw publish -n NAME`: the network Networks opens on
        self._resolving = False
        self._resolve_gen = 0
        self._resolve_stop: threading.Event | None = None
        self._resolve_section = None
        self.setup_defaults = {"mirror_dir": mirror_dir or Path("./mirror"),
                               "max_connections": max_connections}
        # Every mmw.toml write goes through this, and each builds its config
        # from the current one inside it — otherwise a Save and a theme
        # change in flight together overwrite each other's field.
        self._save_lock = asyncio.Lock()
        # Bumped as each publish / bundle finishes: Networks re-reads its
        # detail pane when it sees a new value, so the stats are current.
        self.transfers_finished = 0
        self.transfer_finished_signal: Signal[None] = Signal(self, "transfer-finished")
        self.cfg = cfg
        self.cfg_dir = cfg_dir
        self._startup_notes = self.apply_config_theme(cfg, cfg_dir) if cfg is not None else []

    @property
    def HAS_SECTIONS(self) -> bool:      # noqa: N802 — same name the pages read on ThemedApp
        """The sidebar exists once there is a config, and not during Setup."""
        return self.cfg is not None and self._current_mode != "setup"

    async def on_mount(self) -> None:
        await self.switch_mode(self._initial_section)
        if self._start_sync_with is not None and self.cfg is not None:
            mirrors, dry_run = self._start_sync_with
            await self.screen.start(self.cfg, mirrors, dry_run=dry_run)
        elif self._start_sync_selection is not None and self.cfg is not None:
            selection, dry_run = self._start_sync_selection
            self.run_worker(self.start_sync(selection, dry_run=dry_run), group="source-resolution")
        elif self._start_past is not None and self.cfg is not None:
            await self.open_past_point(*self._start_past)
        for note in self._startup_notes:
            self.notify(note, severity="warning", timeout=10)
        if self.cfg is not None:
            self.run_worker(self._prepare_history(), group="history-upgrade")
        # Subscribed only now: the theme applied in __init__ — including a
        # fallback — is not a choice the user made, so it is never saved.
        self.theme_changed_signal.subscribe(self, self._theme_changed)
        # A newer mmw on PyPI: offered now, in front of everything.
        from mmw.core import update as U
        self._start_update_offers(None if U.checks_disabled(self.cfg) else U.Checker().start())

    async def _prepare_history(self) -> None:
        """History from an older mmw, converted before anything reads it —
        the CLI does the same before every command."""
        from mmw.core.points import prepare_history
        mirror_dir = self.cfg.settings.mirror_dir

        def say(line: str) -> None:
            self.call_from_thread(self.notify, line, timeout=10)
        try:
            converted = await asyncio.to_thread(prepare_history, mirror_dir, say)
        except Exception as e:  # noqa: BLE001 — said; the app stays usable
            self.notify(f"History could not be converted: {e}", severity="error", timeout=15)
            return
        if converted:
            self.notify("History converted — every network's older history is now points.", timeout=10)

    def _update_mirror_dir(self):
        return self.cfg.settings.mirror_dir if self.cfg is not None else None

    async def action_update(self) -> None:
        """Settings' Update mmw…, and `u`: the newer mmw found at the start,
        or looked for now (`mmw update`)."""
        if self._update_offer is not None:
            super().action_update()
            return
        self.notify("Looking for a newer mmw…")
        self.run_worker(self._look_for_update(), group="update-look", exclusive=True)

    async def _look_for_update(self) -> None:
        from mmw.core import update as U
        newest = await asyncio.to_thread(U.newest_release)
        offer = U.offer(newest)
        if offer is not None:
            self.offer_update(offer)
        elif newest is None:
            self.notify("Couldn't reach PyPI to check for a newer mmw.", severity="warning")
        else:
            self.notify(f"mmw {U.current_version()} is the newest.")

    def _theme_changed(self, theme: Theme) -> None:
        # Not exclusive: cancelling a worker does not stop a write already
        # handed to a thread, so queue behind the lock instead.
        self.run_worker(self._persist_theme(), group="theme")

    async def _persist_theme(self) -> None:
        try:
            # `self.theme` is read inside the lock: after quick successive
            # changes the last one is what lands, whichever worker runs first.
            await self._serialised(lambda: self._write_settings(theme=self.theme))
        except Exception as e:  # noqa: BLE001 — shown, not raised: the theme still applies
            self.notify(f"Theme applied but not saved: {e}", severity="error")

    async def save_settings(self, **changes: object) -> None:
        """Write these `[settings]` fields to mmw.toml, then adopt them.

        Only the named fields change; everything else is taken from the
        current config at write time. On failure nothing changes."""
        await self._serialised(lambda: self._write_settings(**changes))

    async def save_config(self, change: Callable[[config.Config], config.Config]) -> None:
        """The one way MmwApp writes mmw.toml. `change` maps the config the
        file holds *now* to the new one, inside the lock, so writers here, the
        CLI and a hand edit compose instead of overwriting each other. On
        failure — a file that can't be read included — nothing changes."""
        await self._serialised(lambda: self._write_config(change))

    async def _serialised(self, write: Callable[[], Awaitable[None]]) -> None:
        """Run `write` holding the save lock, shielded from cancellation.

        A cancelled caller must not leave the file written and `self.cfg`
        stale — the next write would build from the stale copy and silently
        undo this one — nor release the lock while a thread is still writing.
        So the whole lock-write-adopt step finishes regardless."""
        async def run() -> None:
            async with self._save_lock:
                await write()
        await asyncio.shield(run())

    def _saved_config(self) -> config.Config:
        """mmw.toml as it is now (what this app holds, when there is no file)."""
        from mmw.core import disk_io
        if not disk_io.ops.exists(config.config_path(self.cfg_dir)):
            return self.cfg
        try:
            return config.load(self.cfg_dir)
        except (OSError, ValueError) as e:       # TOML and validation errors are ValueErrors
            raise ValueError(f"{config.CONFIG_FILENAME} was changed outside this app and can't be read — "
                             f"nothing was written; fix it first: {words(e)}") from None

    async def _write_config(self, change: Callable[[config.Config], config.Config]) -> None:
        """Caller holds `_save_lock`."""
        current = await asyncio.to_thread(self._saved_config)
        candidate = change(current)
        if candidate == current:
            self.cfg = current
            return
        await asyncio.to_thread(config.save, candidate, self.cfg_dir)
        self.cfg = candidate
        from mmw.core import disk_io
        from mmw.core.pool import register_database
        register_database(candidate.settings.mirror_dir, candidate.settings.database)
        disk_io.configure(candidate.settings)

    async def _write_settings(self, **changes: object) -> None:
        """Caller holds `_save_lock`. A field still as this app read it isn't
        a change: what the file says of it now stays."""
        changes = {k: v for k, v in changes.items() if v != getattr(self.cfg.settings, k)}

        from mmw.commands.settings import changed
        await self._write_config(lambda c: changed(c, **changes))

    def can_switch(self) -> bool:
        return self.cfg is not None     # nothing to show until Setup has written a config

    # ── setup / re-initialise ───────────────────────────────────────────────

    async def _fresh_modes(self, *modes: str) -> None:
        """Rebuild these sections from scratch on next visit (they hold state
        derived from the previous config)."""
        for mode in modes:
            if mode == self.current_mode:
                continue
            if mode in self._modes:
                await self.remove_mode(mode)
            self.add_mode(mode, self.MODES[mode])

    async def finish_setup(self, cfg: config.Config) -> None:
        self.cfg = cfg
        await self._fresh_modes("repositories", "networks", "settings")
        # Not refreshing "setup" here: this runs inside SetupPage's own
        # handler, and awaiting that screen's removal would deadlock.
        # reinitialise() rebuilds Setup fresh before showing it.
        await self.switch_mode("repositories")

    async def reinitialise(self) -> None:
        """Delete mmw.toml and run Setup. Downloaded packages are kept."""
        if self.active_sync is not None and (self.active_sync.running
                                             or self.active_sync.draining):
            self.notify("Stop the running sync before re-initialising.", severity="warning")
            return
        if (self.active_transfer is not None and self.active_transfer.running) or self._transfers_queued():
            self.notify("Stop the running publish before re-initialising.", severity="warning")
            return
        if any(w.group == "page-flow" and w.is_running for w in self.workers):
            # Re-init tears every section down; a prune or a resolving sync
            # on one of them would be cut off mid-way with no one to report it.
            self.notify("Another action is still running — let it finish, then re-initialise.",
                        severity="warning")
            return
        try:
            await asyncio.to_thread(config.delete, self.cfg_dir)
        except OSError as e:
            self.notify(f"Could not delete mmw.toml: {e}", severity="error", timeout=15)
            return
        # Setup proposes the pool already in use: `./mirror` there would point
        # mmw at an empty pool and download everything again.
        self.setup_defaults = {"mirror_dir": self.cfg.settings.mirror_dir,
                               "max_connections": self.cfg.settings.max_connections}
        self.cancel_resolution()
        self.cfg = None
        await self._fresh_modes("setup")
        await self.switch_mode("setup")
        await self._fresh_modes("repositories", "networks", "settings")

    # ── sync ────────────────────────────────────────────────────────────────

    async def start_transfer(self, verb: str, net: config.NetworkConfig, *,
                             choice=None) -> None:
        """Publish, dry-run or bundle `net` in the Publish section. One at a
        time — a sync may run beside it. `choice`: a `PublishChoice` or
        `BundleChoice` from the pickers (default: live into the root / from
        the last bundle to now)."""
        if self.active_transfer is not None and self.active_transfer.running:
            self.notify(f"Already working on {self.active_transfer.network_name} — see the "
                        "Publish section.", severity="warning")
            return
        if self._transfers_queued():
            return
        await self.switch_mode("publish")
        await self.screen.start(verb, net, choice=choice)

    def _transfers_queued(self) -> bool:
        """A run over every network is under way (said): between two of them no
        transfer runs, and another must not slip in."""
        stack = self._screen_stacks.get("publish") or []
        if stack and getattr(stack[0], "queued", False):
            self.notify("Every network is being worked through — see the Publish section.", severity="warning")
            return True
        return False

    async def start_transfers(self, verb: str, nets, *, choice) -> None:
        """Publish, dry-run or bundle each of `nets` in turn, in the Publish section."""
        if self.active_transfer is not None and self.active_transfer.running:
            self.notify(f"Already working on {self.active_transfer.network_name} — see the "
                        "Publish section.", severity="warning")
            return
        if self._transfers_queued():
            return
        await self.switch_mode("publish")
        section = self.screen
        section.run_worker(section.start_all(verb, nets, choice), group="publish-all", exit_on_error=False)

    def cancel_resolution(self) -> None:
        # The resolver stops at its next check (a PyPI resolve can run for hours).
        if self._resolve_stop is not None:
            self._resolve_stop.set()
        self._resolve_gen += 1
        if self._resolve_section is not None:
            self._resolve_section.end_resolution("Resolution cancelled.")

    def on_unmount(self) -> None:
        # Quitting must not wait for a resolve still running in its thread.
        if self._resolve_stop is not None:
            self._resolve_stop.set()

    def _resolution_phase(self, gen, text):
        if gen == self._resolve_gen and self._resolve_section is not None:
            self._resolve_section.resolution_progress(text)

    async def start_sync(self, selection, *, dry_run=False, retry_failed=False) -> None:
        """Resolve `selection` (off the loop — it lists upstream), then run it
        in the Sync section. One session at a time; a selection that resolves
        to nothing is reported, never widened to everything."""
        from mmw.tui.repositories import resolve_selection, resolve_retry_selection

        if self._resolving:
            self.notify("Already resolving sources — see Sync.", severity="warning")
            return

        if self.active_sync is not None and self.active_sync.running:
            self.notify("A sync is already running — see the Sync section.", severity="warning")
            return
        if self.active_sync is not None and self.active_sync.finishing:
            # Its points are being recorded from the pool as it was synced.
            self.notify("The last sync is still recording its points — try again in a moment.",
                        severity="warning")
            return
        if self.active_sync is not None and self.active_sync.draining:
            # Stopped, but its downloads in flight are still finishing and the
            # pool is not closed yet: a second session would open the same
            # database beside workers still writing through the first.
            self.notify("The last sync is still finishing its downloads — try again in a "
                        "moment.", severity="warning")
            return
        if self.cfg is None or not self.cfg.sources:
            self.notify("No sources configured — press a in Sources to add one.",
                        severity="warning")
            return
        from mmw.core import http
        http.COOLDOWNS.forgive()        # a new run asks every host again
        cfg = self.cfg
        self._resolving = True
        self._resolve_stop = threading.Event()
        self._resolve_gen += 1
        gen = self._resolve_gen
        try:
            await self.switch_mode("sync")
            section = self.screen
            self._resolve_section = section
            section.begin_resolution()
            from mmw.core.sync_engine import SyncEvents
            events = SyncEvents(phase=lambda text: self.call_from_thread(self._resolution_phase, gen, text))
            resolver = resolve_retry_selection if retry_failed else resolve_selection
            # The TUI keeps edited sources without reloading mmw.toml, so they
            # do not know its directory: the resolve is told.
            mirrors, messages = await asyncio.to_thread(resolver, cfg, selection, progress=events.phase,
                                                        stop_event=self._resolve_stop, config_dir=self.cfg_dir)
            if self.cfg is None or gen != self._resolve_gen:
                if gen == self._resolve_gen:
                    section.end_resolution("Resolution cancelled; configuration was reset.")
                return
            for message in messages:
                self.notify(message, timeout=10)
            if not mirrors:
                section.end_resolution("No sync units resolved. " + " ".join(messages))
                return
            section.end_resolution("\n".join(message for message in messages if message.startswith("⚠")))
            await section.start(cfg, mirrors, dry_run=dry_run, resolution_gen=gen,
                                retry_failed=retry_failed)
        except Exception as exc:
            if gen == self._resolve_gen and self._resolve_section is not None:
                self._resolve_section.end_resolution(f"Resolution failed: {exc}")
            return
        finally:
            self._resolving = False

    async def open_past_point(self, as_of: str | None = None, from_url: str | None = None,
                              repo: str | None = None) -> None:
        """The Add a past point page, for `repo` (a key or a name) or any."""
        from mmw.tui.past_points import PastPointPage
        key, label = repo, ""
        if repo is not None:
            from mmw.commands.past_points import apt_repos, resolve_repo
            from mmw.core.repos import repository_label
            try:
                repos = await asyncio.to_thread(apt_repos, self.cfg, self.cfg.settings.mirror_dir)
                key = resolve_repo(self.cfg, repos, repo)
                label = repository_label(key, self.cfg)
            except LookupError as e:
                self.notify(str(e), severity="error", timeout=10)
                return
        await self.push_screen(PastPointPage(key, as_of or from_url or "", label=label))

    async def start_past(self, targets) -> None:
        """Fetch `targets`' past states on the Sync page, then record them."""
        from mmw.commands.past_points import plan_run
        if self._resolving or (self.active_sync is not None and (self.active_sync.running
                                                                 or self.active_sync.draining)):
            self.notify("A sync is running — add the past point when it has finished.",
                        severity="warning")
            return
        if self.active_sync is not None and self.active_sync.finishing:
            # Its points are being recorded: a past fetch would replace the view still doing it.
            self.notify("The last sync is still recording its points — add the past point in a moment.",
                        severity="warning")
            return
        cfg = self.cfg
        self._resolving = True
        self._resolve_section = None
        self._resolve_stop = None
        self._resolve_gen += 1
        gen = self._resolve_gen
        try:
            try:
                run = await asyncio.to_thread(plan_run, cfg, cfg.settings.mirror_dir, targets)
            except (LookupError, RuntimeError) as e:          # RuntimeError: the archive failed
                self.notify(str(e), severity="error", timeout=10)
                return
            if gen != self._resolve_gen or self.cfg is not cfg:
                return
            for note in run.skipped:
                self.notify(f"Skipped: {note}", severity="warning", timeout=10)
            mirrors = run.mirrors()
            if not mirrors:
                notes = [n for _t, plan in run.runs for n in plan.notes]
                self.notify("Nothing to fetch. " + " ".join(notes), severity="warning", timeout=15)
                return
            await self.switch_mode("sync")
            await self.screen.start(cfg, mirrors, past=run, resolution_gen=gen)
        finally:
            self._resolving = False
