"""Fetch what the last sync of PyPI or VS Code couldn't, without reading upstream's index again."""
import asyncio
import collections
from pathlib import Path

import typer

from mmw.commands.common import eprint, interruptible, load_config_or_none, stop_on_interrupt
from mmw.commands.mirror import Progress
from mmw.core.downloader import Status, failure_reason, reason_summary
from mmw.core.pool import Pool
from mmw.core.resolve import network_mirrors, pooled_mirrors
from mmw.core.http import NetworkExecutor
from mmw.core.sync_engine import retry_failed_mirror
from mmw.providers import get_provider, retry_scope


async def _retry(cfg, network: str | None, dry_run: bool, stop, selection=None) -> int:
    mirror_dir = cfg.settings.mirror_dir
    if network is not None:
        net = next((n for n in cfg.networks if n.name == network), None)
        if net is None:
            eprint(f"No network named {network!r}.")
            return 1
        mirrors = network_mirrors(net, cfg, mirror_dir)
    else:
        mirrors = pooled_mirrors(cfg, mirror_dir)
    if any(selection or ()):
        from mmw.tui.repositories import narrow_to_selection
        mirrors, _problem, _ = narrow_to_selection(mirrors, [], selection)
    skipped = [m for m in mirrors if not get_provider(m.provider).retries_failures]
    mirrors = [m for m in mirrors if get_provider(m.provider).retries_failures]
    if skipped:
        typer.echo(retry_scope(skipped))
    if not mirrors:
        eprint("Nothing to retry: no previously synced mirror of a kind that keeps a retry "
               "list. Run a normal sync first.")
        return 1
    failed, outcomes = False, []
    with Pool(mirror_dir, read_only=dry_run) as pool, NetworkExecutor(cfg.settings.max_connections) as executor:
        for mirror in mirrors:
            typer.echo(f"\nRetrying missing files: {mirror.name}")
            reasons: collections.Counter[str] = collections.Counter()
            printed = Progress()

            def progress(name, result, printed=printed, reasons=reasons):
                if result.status == Status.FAILED:
                    reasons[failure_reason(result.error)] += 1
                printed.file(name, result)
            try:
                async with printed.ticking():
                    result = await retry_failed_mirror(
                        mirror, pool=pool, max_connections=cfg.settings.max_connections,
                        executor=executor, dry_run=dry_run, stop_event=stop,
                        events=printed.events(
                            phase=lambda text: typer.echo(f"  {text}"),
                            started=lambda n: typer.echo(f"  {n:,} missing file(s)"),
                            progress=progress,
                        ),
                    )
                if stop.is_set():
                    raise KeyboardInterrupt
                failed |= not result.ok
                outcomes.append(result)
                typer.echo(f"  {result.total:,} missing; {result.downloaded:,} downloaded, "
                           f"{result.pooled + result.skipped:,} recovered from pool, "
                           f"{result.failed:,} failed" + (" (dry run)" if dry_run else ""))
                if reasons:
                    typer.echo(f"  Why: {reason_summary(reasons)}")
                for error in result.pool_write_errors:
                    eprint(f"  Pool write: {error}")
            except Exception as exc:
                if stop.is_set():
                    raise KeyboardInterrupt from None
                eprint(f"  {mirror.name}: {exc}")
                failed = True
    if not dry_run:
        from mmw.core.points import cured_by_retry, record_points_after_sync
        cured = cured_by_retry(mirror_dir, mirrors, outcomes)
        if cured:                                  # what publish and bundle ship from now on
            typer.echo("")
            done = [m for m in mirrors if any(o.mirror == m.name for o in cured)]
            unrecorded: list[str] = []
            record_points_after_sync(cfg, mirror_dir, {m.source for m in done}, outcomes=cured, attempted=done,
                                     failed=unrecorded, say=lambda line: typer.echo(line, err="⚠" in line))
            failed |= bool(unrecorded)
    return int(failed)


@interruptible
def run(cfg_dir: Path = Path("."), *, network: str | None = None,
        dry_run: bool = False, repos=None) -> int:
    from mmw.commands.mirror import selected
    cfg = load_config_or_none(cfg_dir)
    if cfg is None or (selection := selected(cfg, repos)) is None:
        return 1
    try:
        with stop_on_interrupt() as stop:
            return asyncio.run(_retry(cfg, network, dry_run, stop, selection))
    except OSError as exc:
        eprint(f"Cannot repair the pool: {exc}")
        return 1
