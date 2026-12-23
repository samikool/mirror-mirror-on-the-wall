"""The Networks verbs — publish, dry run, bundle, certs — as flows.

Publish, dry run and bundle run in the Publish section: each drives a
`TransferView` (preparing, then transferring) and never pushes a screen of its
own, so nothing lands on whichever section happens to be showing when it
finishes. Certs is a short page flow started from Networks.
"""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from textual.markup import escape

from mmw.core import config
from mmw.core.format import fmt_size as _fmt_bytes
from mmw.core.resolve import network_mirrors
from mmw.tui.publish_modals import CertsPage

# Verify and dry-run are per-mirror, read-only, and independent. Run a few at a
# time: the expensive parts (lzma/gzip decompress, SQLite) release the GIL, so
# they genuinely overlap, and the modal advances as each lands instead of
# sitting still for the seconds one big index takes. This bounds mirrors run
# at once, not disk operations — each mirror's disk work runs on its own job's
# lanes (`disk_read_threads`). Bounded low because every one of these reads
# the pool through its one tuned reader (more read connections measured
# slower), so more workers would just queue there.
_PREPARE_WORKERS = 4


async def _run_per_mirror(mirrors, fn, on_done, stop_event=None):
    """Run fn(mirror) off-thread, at most _PREPARE_WORKERS at once.

    Results come back in `mirrors` order; on_done(completed, mirror, result)
    fires as each finishes, in completion order, so progress keeps moving.
    Once `stop_event` is set no further mirror starts (its result stays None):
    a Stop while verifying a big network must not wait out every mirror.
    """
    sem = asyncio.Semaphore(_PREPARE_WORKERS)
    results: list = [None] * len(mirrors)
    done = 0

    async def _one(i, m):
        nonlocal done
        async with sem:
            if stop_event is not None and stop_event.is_set():
                return
            r = await asyncio.to_thread(fn, m)
        results[i] = r
        done += 1
        on_done(done, m, r)

    await asyncio.gather(*(_one(i, m) for i, m in enumerate(mirrors)))
    return results


@dataclass(frozen=True)
class PublishChoice:
    """What `p` publishes: latest points or a date, and where —
    the network's root (None) or another directory."""
    root: Path | None = None
    allow_incomplete: bool = False
    recheck: bool = False           # ignore the tree's record; recheck every file
    as_of: str | None = None        # a date: the network as recorded then
    count_only: bool = False        # a dry run that never asks to publish (every network in one go)


@dataclass(frozen=True)
class BundleChoice:
    """What `b` bundles: from where the last bundle went (`from_last`),
    a chosen date, or nothing (full); to latest points or a chosen date."""
    since: str | None = None
    until: str | None = None
    kept_dir: Path | None = None
    from_last: bool = True
    allow_incomplete: bool = False
    repos: tuple[str, ...] | None = None    # mmw far side: only these (None: all)
    stage: bool = False                     # mmw far side: a directory of hardlinks, not a tar
    installer: bool = False                 # mmw far side: mmw's installer written beside it
    history: bool | None = None             # mmw far side: every point since the last bundle (None: the network's)
    whole: tuple[str, ...] = ()             # parts the far side lacks, sent in full (`--whole`)
    out: Path | None = None                 # written here instead of the network's transfer output (`--out`)


class PublishFlows:
    def __init__(self, app, get_cfg: Callable[[], config.Config]):
        self.app = app
        self.cfg = get_cfg

    async def _run_pre_publish(
        self,
        net: "config.NetworkConfig",
        selected_mirrors: list,
        mirror_dir: "Path",
        view,
        include_dry_run: bool = False,
        include_file_counts: bool = True,
        include_verify: bool = True,
    ):
        """Run verify (+ optional dry run), reporting into `view`'s preparing stage.

        Returns (verify_results, file_counts, dry_run_result).
        file_counts: dict[mirror_name, int] — actual package file count for the first
        mirror sharing each mirror_base; 0 for subsequent mirrors in the same base
        (they skip instantly since the first one did the work).
        dry_run_result is None when include_dry_run=False.
        include_verify=False skips phase 1 — used when the caller just verified
        (dry-run → confirm → publish) to avoid re-parsing every index.
        """
        from mmw.core.verify import verify_publish_unit
        from mmw.core.pool import Pool
        from mmw.core.publisher import (
            dry_run_mirror, NetworkPublishResult, network_totals,
        )

        verify_results = []
        file_counts: dict[str, int] = {}
        dry_result = None
        stop = getattr(view, "stop_event", None)

        def stopped() -> bool:
            return stop is not None and stop.is_set()

        from mmw.core.db_warm import warm_for_job
        record = getattr(view, "record", None)
        await asyncio.to_thread(lambda: warm_for_job(
            mirror_dir, stop_event=stop,
            say=(lambda message: record("", f"db-warm:{message}")) if record else None))
        pool = await asyncio.to_thread(lambda: Pool(mirror_dir, read_only=True))
        with pool:
            # ── Phase 1: verify ───────────────────────────────────────
            if include_verify:
                view.set_phase("Verifying mirrors", len(selected_mirrors))

                def _report_verify(n, m, vr):
                    if vr.error:
                        detail, ok = vr.error, False
                    elif vr.complete:
                        detail, ok = f"complete · {vr.total:,} files", True
                    else:
                        detail, ok = vr.describe(), False
                    if vr.timings:
                        detail += f" · {vr.timing_summary()}"
                    view.mirror_done(n, m.name, detail, ok)

                def _verify(m):
                    # A VS Code unit is one "mirror" and most of the wait:
                    # its steps show beside the count.
                    say = ((lambda text: record("", f"verify:{m.name}: {text}"))
                           if record else None)
                    return verify_publish_unit(m, net, mirror_dir, pool, say=say, stop_event=stop)

                verify_results = await _run_per_mirror(
                    selected_mirrors, _verify, _report_verify, stop,
                )
                if record:
                    record("", "verify:")

                if stopped():
                    return verify_results, file_counts, dry_result

            # ── Phase 2: unique package count per base group (DB query) ──
            # Skipped during dry-run — only needed when proceeding to publish.
            if include_file_counts:
                view.set_phase("Counting packages...", len(selected_mirrors))
                from collections import defaultdict
                base_to_names: dict[str, list[str]] = defaultdict(list)
                for m in selected_mirrors:
                    base_to_names[m.mirror_base].append(m.name)

                seen_assigned: set[str] = set()
                for m in selected_mirrors:
                    if stopped():
                        return verify_results, file_counts, dry_result
                    if m.mirror_base not in seen_assigned:
                        seen_assigned.add(m.mirror_base)
                        names = base_to_names[m.mirror_base]
                        count = await asyncio.to_thread(pool.group_unique_count, names)
                        file_counts[m.name] = count
                    else:
                        file_counts[m.name] = 0

            # ── Phase 3: dry run (optional) ───────────────────────────
            if include_dry_run:
                dry_result = NetworkPublishResult(network_name=net.name, dry_run=True)
                view.set_phase("Calculating changes", len(selected_mirrors))

                def _report_dry(n, m, mr):
                    if mr.errors:
                        detail, ok = mr.errors[0], False
                    else:
                        detail = f"{mr.total_files:,} files · {_fmt_bytes(mr.total_bytes)}"
                        if mr.linked > 0:
                            detail += f"  →  {mr.linked:,} to add ({_fmt_bytes(mr.linked_bytes)})"
                        ok = True
                    view.mirror_done(n, m.name, detail, ok)

                # Filled from the worker threads: plain dict stores, each
                # atomic under the GIL, and a shared file is one key.
                published: dict[str, int] = {}
                dry_result.mirrors = await _run_per_mirror(
                    selected_mirrors,
                    lambda m: dry_run_mirror(m, net, mirror_dir, pool, published),
                    _report_dry, stop,
                )
                if stopped():
                    return verify_results, file_counts, dry_result
                dry_result.totals = await asyncio.to_thread(
                    network_totals, [m.name for m in selected_mirrors], pool, published)
                from mmw.providers import preview_all
                await asyncio.to_thread(preview_all, net, self.cfg(), pool, mirror_dir, dry_result)

        return verify_results, file_counts, dry_result

    def _incomplete_lines(self, verify_results: list) -> list[str]:
        return [
            f"  • {r.mirror_name}: {r.error}" if r.error
            else f"  • {r.mirror_name}: {r.describe()}"
            for r in verify_results if not r.complete
        ]

    def _selected_mirrors_for(self, net: "config.NetworkConfig") -> list:
        mirror_map = {
            m.name: m
            for m in network_mirrors(net, self.cfg(), self.cfg().settings.mirror_dir)
        }
        selected_names = list(mirror_map)
        return [mirror_map[n] for n in selected_names if n in mirror_map]

    def _ends_early(self, verify_results: list, view) -> bool:
        """Stopped while preparing, or a mirror is incomplete: end the
        transfer here (in that order — a Stop is never reported as a refusal).
        True if it ended."""
        if view.stop_event.is_set():
            self._stopped_early(view)
            return True
        checked = [r for r in verify_results if r is not None]
        bad = self._incomplete_lines(checked)
        if bad:
            view.incomplete = True
            view.mirror_summary = sorted(
                ((r.complete, r.mirror_name,
                  f"complete · {r.total:,} files" if r.complete else r.error or r.describe())
                 for r in checked), key=lambda row: row[0])
            view.finish_note(f"incomplete mirrors — nothing {view.VERB_PAST.lower()}",
                             ["  [$mmw-error]Cannot continue — incomplete mirrors:[/]",
                              *(f"[$mmw-error]{escape(line)}[/]" for line in bad)])
            return True
        return False

    async def _guarded(self, view, what: str, flow) -> None:
        """Any failure ends the transfer as an error on the panel — which the
        Publish section also toasts, wherever the user is. Never an app crash."""
        try:
            await flow()
        except Exception as e:  # noqa: BLE001 — reported, never fatal
            view.mark_error(f"{what} error: {str(e) or type(e).__name__}")

    async def publish(self, net: "config.NetworkConfig", view,
                      choice: PublishChoice | None = None) -> None:
        choice = choice or PublishChoice()
        if choice.root is not None:
            net = net.model_copy(update={"root": choice.root})
        if choice.as_of is not None:
            await self._guarded(view, "Publish", lambda: self._execute_as_of_publish(
                net, choice.as_of, view, recheck=choice.recheck))
            return
        async def flow():
            # A pool query — off the loop, and inside the guard: a locked pool
            # is reported like any other publish error.
            selected_mirrors = await asyncio.to_thread(self._selected_mirrors_for, net)
            mirror_dir = self.cfg().settings.mirror_dir
            verify_results, per_mirror, _ = await self._run_pre_publish(
                net, selected_mirrors, mirror_dir, view,
                include_verify=not choice.allow_incomplete)
            if choice.allow_incomplete:
                self._allow_incomplete(view)
            if self._ends_early(verify_results, view):
                return
            await self._execute_publish(net, per_mirror, view, recheck=choice.recheck)
        await self._guarded(view, "Publish", flow)

    async def dry_run(self, net: "config.NetworkConfig", view, choice: PublishChoice | None = None) -> None:
        count_only = choice is not None and choice.count_only

        async def flow():
            selected_mirrors = await asyncio.to_thread(self._selected_mirrors_for, net)
            mirror_dir = self.cfg().settings.mirror_dir
            verify_results, _, dry_result = await self._run_pre_publish(
                net, selected_mirrors, mirror_dir, view,
                include_dry_run=True, include_file_counts=False,
            )
            if self._ends_early(verify_results if not (count_only and choice.allow_incomplete) else [], view):
                return
            if count_only:
                r = dry_result
                view.finish_note(f"dry run — {r.total_files:,} files · {_fmt_bytes(r.total_bytes)}, "
                                 f"≈{_fmt_bytes(r.linked_bytes)} to add")
                return
            if not await view.ask_publish(dry_result):
                if not view.stop_event.is_set():
                    view.finish_note("dry run only — nothing published")
                    return
                return self._stopped_early(view)
            # Confirmed — count files for the progress bar, but skip
            # re-verifying every mirror (that just happened).
            _, per_mirror, _ = await self._run_pre_publish(
                net, selected_mirrors, mirror_dir, view,
                include_file_counts=True, include_verify=False,
            )
            if view.stop_event.is_set():
                return self._stopped_early(view)
            await self._execute_publish(net, per_mirror, view)
        await self._guarded(view, "Publish", flow)

    async def bundle(self, net: "config.NetworkConfig", view,
                     choice: BundleChoice | None = None) -> None:
        # Same completeness gate publish runs: a ref the pool holds no blob
        # for is invisible to `pool.mirror_files()` — which both publish and
        # bundle enumerate from — so it would land in neither a published tree
        # NOR a bundle. Skipping this let a bundle ship an index naming a .deb
        # that isn't there: the far side applies it, and the 404 only shows
        # as `apt install` failing on the far side, where nobody can debug it.
        # Explicit historical targets have their files checked by the shared
        # point-range planner rather than by the current-ref preflight.
        choice = choice or BundleChoice()

        async def flow():
            if choice.until is None:
                selected_mirrors = await asyncio.to_thread(self._selected_mirrors_for, net)
                mirror_dir = self.cfg().settings.mirror_dir
                verify_results, _, _ = await self._run_pre_publish(
                    net, selected_mirrors, mirror_dir, view, include_file_counts=False,
                    include_verify=not choice.allow_incomplete,
                )
                if choice.allow_incomplete:
                    self._allow_incomplete(view)
                if self._ends_early(verify_results, view):
                    return
            await self._execute_bundle(net, view, choice)
        await self._guarded(view, "Transfer", flow)

    @staticmethod
    def _allow_incomplete(view) -> None:
        view.incomplete_allowed = True
        view.write("  [$mmw-warn]⚠ Continuing with incomplete content by request. "
                   "Missing files will be unavailable to clients.[/]")

    @staticmethod
    def _stopped_early(view) -> None:
        """Stopped while preparing: nothing was transferred."""
        if view.running:
            view.mark_done(None)

    async def _execute_publish(self, net: "config.NetworkConfig", per_mirror: dict[str, int],
                               view, *, recheck: bool = False) -> None:
        from mmw.core import publisher

        view.begin(sum(per_mirror.values()), per_mirror)
        try:
            result = await asyncio.to_thread(lambda: publisher.publish_network(
                net, self.cfg(), self.cfg().settings.mirror_dir,
                view.record, view.stop_event, view.notify_mirror_start, recheck=recheck))
        except Exception as exc:  # noqa: BLE001 — shown on the panel
            view.mark_error(str(exc) or type(exc).__name__)
            return
        stopped = view.stop_event.is_set()     # the publish's own outcome
        if net.certs and not stopped and not result.errors:
            await self._certs_after_publish(net, view)
        view.mark_done(result, stopped=stopped)

    async def _certs_after_publish(self, net: "config.NetworkConfig", view) -> None:
        """What headless `mmw publish` does after a clean publish of a certs
        network — refresh key/CSR — reported in the panel, not a page. A certs
        failure never turns a good publish into a failed one."""
        from mmw.core.certs import collect_hostnames, generate_certs

        try:
            if not await asyncio.to_thread(collect_hostnames, net, self.cfg()):
                return                  # nothing served yet: nothing to certify
            hostnames, *paths = await asyncio.to_thread(generate_certs, net, self.cfg())
        except Exception as e:  # noqa: BLE001 — reported, publish stands
            view.write(f"  [$mmw-warn]⚠ certs: {escape(str(e) or type(e).__name__)}[/]")
            return
        view.write(f"  [dim]# certs for {escape(', '.join(hostnames))}[/]")
        for path in paths:
            view.write(f"  [dim]#   {escape(str(path))}[/]")

    async def _execute_as_of_publish(self, net: "config.NetworkConfig", when: str,
                                     view, *, recheck: bool = False) -> None:
        from mmw.core.publisher import publish_as_of, read_publish_moment

        mirror_dir = self.cfg().settings.mirror_dir

        def read():
            return read_publish_moment(net, self.cfg(), mirror_dir, when)
        try:
            moment, notes = await asyncio.to_thread(read)
            view.begin(len(moment[0]))
            result = await asyncio.to_thread(
                lambda: publish_as_of(
                    net, self.cfg(), mirror_dir, when,
                    progress=view.record, stop_event=view.stop_event,
                    mirror_start_callback=view.notify_mirror_start, recheck=recheck, moment=moment))
            result.warnings.extend(notes)
        except Exception as exc:  # noqa: BLE001 — shown on the panel
            view.mark_error(str(exc) or type(exc).__name__)
            return
        stopped = view.stop_event.is_set()
        if net.certs and not stopped and not result.errors:
            await self._certs_after_publish(net, view)
        view.mark_done(result, stopped=stopped)

    async def _execute_bundle(self, net: "config.NetworkConfig", view,
                              choice: BundleChoice | None = None) -> None:
        from mmw.commands.bundle import transfer
        from mmw.core.publisher.bundle import NothingToStandOn

        choice = choice or BundleChoice()
        ends = {}
        if choice.until is not None:
            ends["until"] = choice.until
        if choice.since is not None:
            ends["since"] = choice.since
            ends["kept_dirs"] = [choice.kept_dir] if choice.kept_dir is not None else None
        elif not choice.from_last:
            ends["full"] = True
        if choice.whole and (choice.since is not None or choice.from_last):
            ends["whole"] = list(choice.whole)
        if choice.repos is not None:
            ends["repos"] = list(choice.repos)
        if choice.installer:
            ends["installer"] = True
        if choice.history is not None:
            ends["history"] = choice.history
        ends["stage"] = choice.stage
        if choice.out is not None:
            ends["out"] = choice.out
        view.begin()

        def run(**more):
            return transfer(net, self.cfg(), self.cfg().settings.mirror_dir,
                        progress=view.record, stop_event=view.stop_event,
                        mirror_start_callback=view.notify_mirror_start, **ends, **more)
        try:
            result = await asyncio.to_thread(run)
        except NothingToStandOn as exc:
            from mmw.tui.ui.dialog import ConfirmDialog
            confirmed = await self.app.push_screen_wait(ConfirmDialog(
                "No state found", escape(str(exc)) + "\nSend everything instead?",
                confirm_label="Send everything", confirm_variant="primary"))
            if not confirmed or view.stop_event.is_set():
                view.finish_note("nothing transferred")
                return
            ends.pop("since", None)
            ends.pop("kept_dirs", None)
            ends["full"] = True
            try:
                result = await asyncio.to_thread(run)
            except Exception as retry_exc:
                view.mark_error(str(retry_exc) or type(retry_exc).__name__)
                return
        except Exception as exc:  # noqa: BLE001 — shown on the panel
            view.mark_error(str(exc) or type(exc).__name__)
            return
        view.mark_done(result)

    async def certs(self, net: "config.NetworkConfig") -> None:
        """Generate key+CSR for net (or for every network with certs on), signed
        when a CA is given: a preview page, then what was written."""
        from mmw.core.certs import collect_hostnames, generate_certs

        if not net.certs:                       # as `mmw certs -n` says: nothing would serve what it makes
            self.app.notify(f"{net.name} has TLS certs off — Edit turns them on.", severity="warning")
            return
        try:
            hostnames = await asyncio.to_thread(collect_hostnames, net, self.cfg())
        except Exception as e:
            self.app.notify(f"Certs error: {e}", severity="error", timeout=15)
            return
        if not hostnames:
            self.app.notify("No mirrors configured for this network.", severity="warning")
            return

        choice = await self.app.push_screen_wait(CertsPage(
            net.name, hostnames, every=[n.name for n in self.cfg().networks if n.certs]))
        if not choice:
            return
        if choice.every or choice.ca is not None:
            nets = [n for n in self.cfg().networks if n.certs] if choice.every else [net]
            await self._certs_of(nets, choice)
            return
        try:
            hostnames, key_path, cnf_path, csr_path, md_path = await asyncio.to_thread(
                generate_certs, net, self.cfg()
            )
            await self.app.push_screen_wait(
                CertsPage(net.name, hostnames, key_path=key_path, cnf_path=cnf_path, csr_path=csr_path, md_path=md_path)
            )
        except Exception as e:
            await self.app.push_screen_wait(CertsPage(net.name, hostnames, error=str(e)))

    async def _certs_of(self, nets, choice) -> None:
        """What `mmw certs [--ca CA --ca-key KEY --days N]` does for each of
        `nets`; the CA's passphrase is asked for once, and never kept."""
        from mmw.commands.certs import sign
        from mmw.core.certs import CAKeyEncrypted, generate_certs
        from mmw.tui.site.home import PassphrasePage
        from mmw.tui.ui.form_page import ReportPage
        password, lines = None, []
        for net in nets:
            try:
                hostnames, *paths = await asyncio.to_thread(generate_certs, net, self.cfg())
                lines += [f"{net.name}: {', '.join(hostnames)}", *(f"  {p}" for p in paths)]
                while choice.ca is not None:
                    try:
                        crt, problems = await asyncio.to_thread(lambda: sign(
                            net, self.cfg(), choice.ca, choice.ca_key, days=choice.days, password=password))
                        lines += [f"  signed {crt} ({choice.days} days)", *(f"  ⚠ {p}" for p in problems)]
                        break
                    except CAKeyEncrypted:
                        typed = await self.app.push_screen_wait(PassphrasePage())
                        if not typed:
                            lines.append("  not signed — the CA's key needs its passphrase")
                            break
                        password = typed.encode()
            except Exception as e:  # noqa: BLE001 — said; the other networks still get theirs
                lines.append(f"  ✗ {net.name}: {str(e) or type(e).__name__}")
        await self.app.push_screen_wait(ReportPage("TLS certificates", lines))
