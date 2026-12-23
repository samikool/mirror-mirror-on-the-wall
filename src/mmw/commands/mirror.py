import asyncio
import contextlib
import re
import signal
import sys
import threading
import time
from pathlib import Path

import typer

from mmw.core import disk_io
from mmw.commands.common import eprint, interruptible, load_config_or_none, stop_on_interrupt
from mmw.core import config
from mmw.core.downloader import DownloadResult, MirrorSummary, Status
from mmw.core.download_coordinator import DownloadCoordinator
from mmw.core.format import Speed, fmt_duration, fmt_size as _fmt_size, fmt_speed
from mmw.core.http import NetworkExecutor
from mmw.core.pool import Pool
from mmw.core.resolve import resolve_sources
from mmw.core.sync_engine import KeySyncCoordinator, SyncEvents, sync_mirror


class Progress:
    """What a sync prints of one unit: a line per file that ends and, while
    nothing ends, one now and then on how it goes: a large file on a slow
    link is an hour without a word otherwise."""
    ICONS = {Status.DOWNLOADED: "↓", Status.POOLED: "=", Status.SKIPPED: " ", Status.FAILED: "✗"}

    def __init__(self, echo=typer.echo):
        self._echo = echo
        self._lock = threading.Lock()
        self._speed, self._fresh = Speed(), 0
        self._files = self._bytes = self._ended = self._came = 0
        self._sized = False
        self._unasked: dict[str, int] = {}
        self._said = time.monotonic()
        self._every = 10.0 if sys.stdout.isatty() else 60.0

    def file(self, name: str, result: DownloadResult) -> None:
        if result.status == Status.FAILED:
            self._ended += 1
            if result.unasked:              # one line for all of them: there may be 60,000
                self._unasked[result.error] = self._unasked.get(result.error, 0) + 1
                if self._unasked[result.error] > 1:
                    return
        elif result.status == Status.DOWNLOADED:
            self._ended += 1
        else:
            return
        size = f" ({_fmt_size(result.bytes_transferred)})" if result.status == Status.DOWNLOADED else f": {result.error}"
        self._say(f"  [{self.ICONS[result.status]}] {name}{size}")

    def _say(self, line: str) -> None:
        self._said = time.monotonic()
        self._echo(line)

    def planned(self, files: int, size: int, sized: bool) -> None:
        self._files, self._bytes, self._sized = files, size, sized

    def chunk(self, count: int) -> None:
        with self._lock:                    # from the download threads
            self._fresh += count
            self._came += count

    def tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            fresh, self._fresh = self._fresh, 0
            came = self._came
        self._speed.add(fresh, now)
        if not self._files or self._ended >= self._files or now - self._said < self._every:
            return
        speed = self._speed.at(now)
        of = f" of {_fmt_size(self._bytes)}" if self._sized else ""
        left = f", {fmt_duration((self._bytes - came) / speed)} left" if self._sized and speed and self._bytes > came else ""
        self._say(f"  … {self._ended:,} of {self._files:,} files, {_fmt_size(came)}{of}, {fmt_speed(speed)}{left}")

    def finish(self) -> None:
        for why, count in self._unasked.items():
            if count > 1:
                self._echo(f"  [✗] {count - 1:,} more: {why}")

    @contextlib.asynccontextmanager
    async def ticking(self):
        async def run():
            while True:
                await asyncio.sleep(1)
                self.tick()
        task = asyncio.create_task(run())
        try:
            yield self
        finally:
            task.cancel()
            self.finish()

    def events(self, **more) -> SyncEvents:
        return SyncEvents(**{"progress": self.file, "chunk": self.chunk, "planned": self.planned, **more})


def _throttled(echo, every: float = 10.0):
    """Resolve progress for a terminal or a cron log: each new phase at once,
    repeats of the same phase (a counter ticking) at most every `every` s."""
    last = {"phase": None, "at": 0.0}

    def say(message: str) -> None:
        phase = re.sub(r"[\d.,/]+", "#", message)     # a ticking counter is one phase
        now = time.monotonic()
        if phase != last["phase"] or now - last["at"] >= every:
            last["phase"], last["at"] = phase, now
            echo(f"  … {message}")
    return say


def selected(cfg: config.Config, repos) -> tuple | None:
    """`--repo`'s selection; ([], []) — everything — without any; None once it said what isn't there."""
    from mmw.tui.repositories import selection_of
    try:
        return selection_of(cfg, repos or [])
    except LookupError as e:
        eprint(str(e).strip("'\""))
        return None


def resolve_and_report(cfg: config.Config, echo=typer.echo, warnings: list[str] | None = None, *, stop=None,
                       selection=None):
    """Expand any "all" dimensions, telling the user what they expanded to.

    A blank suites/components/arches list means "everything upstream serves";
    it must never quietly become a hundred mirrors, so what it resolved to is
    printed before anything is fetched. Notes that warn are added to `warnings`.
    `selection`: only what it names (`--repo`). `stop` (default: Ctrl-C) ends it, as KeyboardInterrupt: a first PyPI resolve
    runs for hours.
    """
    from mmw.providers.base import ResolveContext
    from mmw.tui.repositories import narrow_to_selection, touched_sources
    with stop_on_interrupt() if stop is None else contextlib.nullcontext(stop) as stop:
        mirrors, notes, errors = resolve_sources(
            touched_sources(cfg, selection), progress=_throttled(echo), context=ResolveContext.from_config(cfg, stop))
    if stop.is_set():
        raise KeyboardInterrupt
    for note in notes:
        echo(f"  {note}")
        if warnings is not None and note.startswith("⚠"):
            warnings.append(note.removeprefix("⚠").strip())
    for err in errors:
        echo(f"  ⚠  {err}")
    if any(selection or ()):
        mirrors, problem, _ = narrow_to_selection(mirrors, errors, selection)
        if problem and not errors:
            errors = [problem]
            echo(f"  ⚠  {problem}")
    return mirrors, errors


async def _mirror_all(cfg: config.Config, stop: threading.Event | None = None, selection=None) -> int:
    """Sync every resolved mirror. Returns a process exit code."""
    stop = stop or threading.Event()
    mirror_dir = cfg.settings.mirror_dir

    summaries: list[MirrorSummary] = []
    # Mirrors whose sync raised. Counted, never merely printed: an exception
    # appends no summary, so before this a run where EVERY mirror raised had
    # `total_failed == 0`, `metadata_failed == []` and `resolve_errors == []`
    # at the gate and exited 0 — a nightly cron that downloaded nothing
    # reporting success, the exact mode this project documents itself against.
    mirror_errors: list[str] = []
    executor = NetworkExecutor(cfg.settings.max_connections)
    try:
        return await _mirror_all_inner(cfg, mirror_dir, summaries, mirror_errors, executor, stop, selection)
    finally:
        # In a `finally`, not after the loop: an exception (or a Ctrl-C) on the
        # way out used to leave the executor's workers running, which is how a
        # stopped sync produced "Exception ignored on threading shutdown".
        executor.shutdown(wait=False, cancel_futures=True)


async def _mirror_all_inner(cfg, mirror_dir, summaries, mirror_errors, executor, stop, selection=None) -> int:
    try:
        disk_io.ops.mkdir(mirror_dir, parents=True, exist_ok=True)
    except OSError as e:
        # The single most likely real-world misconfiguration (NFS not mounted,
        # wrong uid). It already exited 1; it did so via a 121-line traceback.
        eprint(f"Cannot use mirror_dir {mirror_dir}: {e.strerror or e}")
        return 1

    from mmw.core.release_snapshots import ReleaseSnapshots
    releases = ReleaseSnapshots()
    keys_coord = KeySyncCoordinator(mirror_dir)

    left_out: list[str] = []        # said again at the end: not a failure, and easily missed above
    mirrors, resolve_errors = resolve_and_report(cfg, warnings=left_out, stop=stop, selection=selection)
    from mmw.core.item_progress import ItemProgressSession
    items = ItemProgressSession(mirrors)

    from mmw.core.db_warm import warm_for_job
    warm_for_job(mirror_dir, say=lambda message: typer.echo(f"  {message}"), stop_event=stop)
    try:
        pool_cm = Pool(mirror_dir)
    except OSError as e:
        eprint(f"Cannot open the pool in {mirror_dir}: {e.strerror or e}")
        return 1

    with pool_cm as pool:
        downloads = DownloadCoordinator()
        for mirror in mirrors:
            typer.echo(f"\nMirroring {mirror.name} ...")
            typer.echo("  fetching metadata...")
            t0 = time.monotonic()
            progress = Progress()
            events = progress.events(
                started=lambda n, t0=t0: typer.echo(f"  {n:,} packages  ({time.monotonic() - t0:.1f}s)"),
                items_started=lambda inventory, t0=t0: typer.echo(
                    f"  {len(inventory.ids):,} {inventory.label}  ({time.monotonic() - t0:.1f}s)"),
            )
            try:
                async with progress.ticking():
                    summary = await sync_mirror(
                        mirror,
                        pool=pool,
                        mirror_dir=mirror_dir,
                        max_connections=cfg.settings.max_connections,
                        executor=executor,
                        events=events,
                        stop_event=stop,
                        keys=keys_coord,
                        releases=releases,
                        items_session=items,
                        downloads=downloads,
                    )
            except Exception as e:
                if stop.is_set():
                    raise KeyboardInterrupt from None
                typer.echo(f"  ERROR: {e}", err=True)
                mirror_errors.append(f"{mirror.name}: {e}")
                continue
            if stop.is_set():
                raise KeyboardInterrupt
            summaries.append(summary)
            counts = summary.items or summary

            typer.echo(
                f"  Done — ↓{counts.downloaded} downloaded  "
                f"={counts.pooled} from pool  "
                f"✗{counts.failed} failed"
            )
            if summary.timings:
                typer.echo(f"  Timings: {summary.timing_summary()}")
            if summary.metadata_missing:
                typer.echo(f"  note: {summary.metadata_missing} index-listed metadata file(s) absent upstream (404)")
            if summary.metadata_resnapshotted and summary.metadata_ok:
                typer.echo("  note: upstream republished during sync — re-read the index and used the newer one")
            for err in summary.metadata_errors:
                typer.echo(f"  ⚠ metadata: {err}", err=True)
            if not summary.metadata_ok:
                typer.echo("  ⚠ metadata NOT updated — mirror serves the previous index", err=True)
            for err in summary.key_errors:
                typer.echo(f"  ⚠ GPG key: {err}", err=True)
            for warning in summary.warnings:
                typer.echo(f"  ⚠ {warning}", err=True)
                left_out.append(f"{mirror.name}: {warning}")

    if keys_coord.results:
        typer.echo("\nGPG keys:")
        for name, kr in sorted(keys_coord.results.items()):
            typer.echo(f"  {name}: {kr.fetched} fetched, {kr.skipped} already present → {kr.dest_dir}")

    typer.echo("\n" + "─" * 50)
    typer.echo("Summary")
    typer.echo("─" * 50)
    total_bytes = total_failed = total_key_errors = total_kept = 0
    metadata_failed: list[str] = []
    for s in summaries:
        total_bytes += s.bytes_transferred
        total_failed += s.failed
        total_key_errors += len(s.key_errors)
        total_kept += len(s.metadata_errors) if s.metadata_ok else 0
        meta_flag = "" if s.metadata_ok else "  ⚠ metadata stale"
        counts = s.items or s
        typer.echo(
            f"  {s.mirror:<35} "
            f"↓{counts.downloaded:>5}  ={counts.pooled:>5}  ✗{counts.failed:>3}{meta_flag}"
        )
        if not s.metadata_ok:
            metadata_failed.append(s.mirror)

    for counts in items.snapshot():
        typer.echo(f"  {counts.total:,} {counts.label}: ↓{counts.downloaded:,} downloaded  "
                   f"={counts.pooled:,} from pool  ✗{counts.failed:,} failed")
    typer.echo(f"\n  Transferred: {_fmt_size(total_bytes)}")

    if left_out:
        typer.echo("\n" + "\n".join(f"  ⚠ {line}" for line in left_out), err=True)
    if total_key_errors:
        typer.echo(
            f"\n  ⚠ {total_key_errors} GPG key fetch failure(s) — airgapped clients may be unable to verify.",
            err=True,
        )
    if total_kept:
        typer.echo(f"\n  ⚠ {total_kept} metadata file(s) couldn't be fetched (above); everything else is up to date.",
                   err=True)
    if metadata_failed:
        typer.echo(
            f"\n  Metadata NOT updated for {len(metadata_failed)} mirror(s): "
            + ", ".join(metadata_failed),
            err=True,
        )
    if resolve_errors:
        typer.echo(
            f"\n  {len(resolve_errors)} problem(s) reading what repositories hold (⚠ above, before the "
            "sync) — what couldn't be listed wasn't synced.",
            err=True,
        )
    if mirror_errors:
        typer.echo(
            f"\n  {len(mirror_errors)} mirror(s) failed outright: "
            + ", ".join(mirror_errors),
            err=True,
        )
    # Every sync is a point: each network using what synced records its own.
    synced = {m.source for m in mirrors if any(s.mirror == m.name and s.metadata_ok for s in summaries)}
    unrecorded: list[str] = []
    if synced:
        from mmw.core.points import record_points_after_sync
        typer.echo("")
        # This step doesn't look at `stop`: take Ctrl-C back for it, and catch it here.
        main = threading.current_thread() is threading.main_thread()
        previous = signal.signal(signal.SIGINT, signal.default_int_handler) if main else None
        try:
            record_points_after_sync(cfg, mirror_dir, synced, say=lambda line: typer.echo(line, err="⚠" in line),
                                     outcomes=summaries, attempted=mirrors, failed=unrecorded)
        except KeyboardInterrupt:            # the sync itself finished: it stays a sync that worked
            typer.echo("\n  Interrupted while recording points — the sync is complete; "
                       "the next sync records them.", err=True)
        finally:
            if main:
                signal.signal(signal.SIGINT, previous)
    if unrecorded:
        typer.echo(f"\n  {len(unrecorded)} not recorded: {', '.join(unrecorded)} — publish and bundle still "
                   "ship what was recorded before.", err=True)
    if total_failed or metadata_failed or resolve_errors or mirror_errors or unrecorded or total_key_errors or total_kept:
        if total_failed:
            typer.echo(f"\n  {total_failed} package failure(s). See output above.", err=True)
        return 1
    return 0


@interruptible
def run(cfg_dir: Path = Path("."), repos=None) -> int:
    """Sync configured mirrors (only `repos`, when given) to local storage. Returns a process exit code."""
    cfg = load_config_or_none(cfg_dir)
    if cfg is None or (selection := selected(cfg, repos)) is None:
        return 1

    with stop_on_interrupt() as stop:
        return asyncio.run(_mirror_all(cfg, stop, selection))
