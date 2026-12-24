"""PypiProvider — pypi.org as an mmw provider.

Units are one universal unit (pure wheels and sdists) plus one per target
(python × platform × arch). Resolving refreshes the cached index, runs the
keep policy once per sync and holds the catalog; each unit's `fetch_all`
reads its slice of it, plus the files its history still retains.
"""
import dataclasses
import tarfile
import tempfile
import threading
import zipfile
from datetime import date
from pathlib import Path

import httpx

from mmw.core import disk_io
from mmw.core.format import failure_reason, fmt_size
from mmw.core.history import UnitHistory
from mmw.providers.base import (BaseProvider, Dimension, MetadataFile, PackageInfo, ProgressUnit,
                                ResolveContext, Site, SourceDescription, SourceField)
from mmw.providers.absent import dump as absent_json
from mmw.providers.absent import LeftOut, some, source_candidates, still
from mmw.providers.pypi import build
from mmw.providers.pypi import history as hist
from mmw.providers.pypi import index, records, simple
from mmw.providers.pypi import publish as pypub
from mmw.providers.pypi import uv as uvmod
from mmw.providers.pypi.closure import UNIVERSAL, KeepSet, Report, keep_closure
from mmw.providers.pypi.requirements import resolve_requirements
from mmw.providers.pypi.targets import ARCHES, PLATFORMS, PYTHONS, Target, targets

REPORT_PATH = ".pypi-meta/report.json"
ABSENT_PATH = ".pypi-meta/absent.json"      # `providers.absent`: kept by the flow's universal unit


class _Universe:
    """The closure's view of the cached index; metadata is fetched a wave at a time."""

    def __init__(self, cache: index.IndexCache, context: ResolveContext, say=None):
        self.cache, self.context, self.say = cache, context, say
        self.failures: list[str] = []
        self.unreadable: set[tuple[str, str]] = set()

    def names(self):
        return self.cache.names()

    def files(self, name):
        return self.cache.files(name)

    def scan(self):
        return self.cache.scan()

    def prefetch(self, files):
        self.failures += index.fetch_metadata(self.cache, files, index._client,
                                              threads=self.context.max_connections, say=self.say,
                                              stop_event=self.context.stop_event, unreadable=self.unreadable)

    def metadata(self, file):
        return self.cache.requires(file.metadata_sha256) if file.metadata_sha256 else None


class _PinnedUniverse:
    """The requirements flow's view: a project's page is fetched fresh the
    first time it is asked for in this resolve — no full-index refresh."""

    def __init__(self, cache: index.IndexCache, context: ResolveContext):
        self.cache, self.context = cache, context
        self.fresh: set[str] = set()

    def files(self, name):
        if name not in self.fresh:
            result = index.refresh_projects(self.cache, [name], index._client, threads=1,
                                            stop_event=self.context.stop_event)
            self.cache.unread.update(result.failed)
            self.fresh.add(name)
        return self.cache.files(name)

    def lacks(self, name, version):
        """Did the page list a file of this release that is left out?"""
        self.files(name)
        return any(f.project == name and f.version == version for f in self.cache.passed_over.values())


class _Catalog:
    def __init__(self, cache: index.IndexCache, keep: KeepSet | None = None, report: Report | None = None,
                 req_keep: KeepSet | None = None, req_report: Report | None = None):
        self.cache = cache
        self.pinned = None
        self.keep, self.report = keep, report
        self.req_keep, self.req_report = req_keep, req_report
        self.failed: set[str] = set()
        self.left_out = LeftOut()             # of `cache.absent`, what PyPI still lists
        self.window_days: int | None = None   # widest network retention; None = forever

    def flow(self, name: str):
        return (self.req_keep, self.req_report) if name == "req" else (self.keep, self.report)


def _has_requirements(source) -> bool:
    return bool(source.requirements or source.requirements_file)


def _build_requires(f, cache):
    """An sdist's build requirements; an unreadable sdist is reported and
    treated like one without a pyproject.toml rather than sinking the target."""
    try:
        return build.build_requires(f, cache, index._client)
    except (httpx.HTTPError, ValueError, OSError, tarfile.TarError, zipfile.BadZipFile) as e:
        return build.BuildRequires(list(build.LEGACY), f"could not read the sdist: {e}")


def _requirements_text(source) -> str:
    parts = [f"{len(source.requirements)} lines"] if source.requirements else []
    if source.requirements_file:
        parts.append(source.requirements_file)
    return " + ".join(parts) or "none"


def _selection(source) -> str:
    parts = ["all of PyPI"] if source.all else []
    if source.requirements or source.requirements_file:
        parts.append(f"requirements ({_requirements_text(source)})")
    return " + ".join(parts) or "nothing selected"


def _unit_key(unit) -> str:
    if not unit.dims:
        return UNIVERSAL
    return Target(unit.dims["python"], unit.dims["platform"], unit.dims["arch"]).key


def _package(f) -> PackageInfo:
    release = f"{f.project}=={f.version}"
    return PackageInfo(name=release, url=f.url, checksum=f.sha256, checksum_type="sha256", size=f.size,
                       repo_path=f.repo_path, filename=f.filename, item_id=release)


class PypiProvider(BaseProvider):
    def check_source(self, source, *, config_dir, cache_dir, say, progress) -> bool:
        from mmw.providers.pypi.check import check_requirements
        lines = check_requirements(source, config_dir=config_dir, cache_dir=cache_dir, progress=progress)
        for line in lines:
            say(line)
        return not any(": ✗ " in line or line.startswith("Requirements not read") for line in lines)

    name = "pypi"
    label = "PyPI"
    repository_scope = "provider"
    description = "Python packages from pypi.org: latest + dependency closure per target"
    # The universal unit has no coordinates: every target filter passes it.
    dimensions = (
        Dimension("pythons", "python", "Pythons", absent_matches=True),
        Dimension("platforms", "platform", "Platforms", absent_matches=True),
        Dimension("arches", "arch", "Arches", absent_matches=True),
    )
    publishes = True
    carries_history = True
    retries_failures = True
    site_per_base = False
    private_prefixes = (pypub.META_PREFIX,)
    drifting_prefixes = (ABSENT_PATH,)
    fields = (
        SourceField("name", "Name", "text"),
        SourceField("label", "Label", "text"),
        SourceField("pythons", "Pythons", "multi", PYTHONS, "Empty means every supported Python."),
        SourceField("platforms", "Platforms", "multi", PLATFORMS, "Empty means all platforms."),
        SourceField("arches", "Arches", "multi", ARCHES, "Empty means all arches."),
        SourceField("glibc", "Oldest glibc", "text", hint="e.g. 2.31 (Ubuntu 20.04)."),
        SourceField("musl", "Oldest musl", "text", hint="e.g. 1.2 (Alpine 3.13+)."),
        SourceField("macos", "Oldest macOS", "text", hint="e.g. 11.0."),
        SourceField("sdists", "Source distributions", "toggle",
                    hint="Mirror every kept release's sdist (needed ones are kept regardless)."),
        SourceField("all", "All of PyPI", "toggle",
                    hint="Latest + dependency closure of every project: about 0.7–1.3 TB per target set."),
        SourceField("requirements", "Requirements", "textarea",
                    hint="One per line, requirements.txt style; resolved together per target."),
        SourceField("requirements_file", "Requirements file", "text",
                    hint="A requirements.txt-style file, relative to mmw.toml; re-read every sync."),
    )


    def unit_coordinates(self, unit) -> dict:
        # A target's two flows share its dims; the flow tells them apart.
        return {**unit.dims, "flow": unit.options.get("flow", "all")}

    def claims_base(self, base: str) -> bool:
        return base.split("/", 1)[0] in pypub.HOSTS

    def __init__(self):
        self.catalog: dict[str, _Catalog] = {}
        self._lock = threading.Lock()

    # ── presentation ────────────────────────────────────────────────────────

    def group(self, source):
        return "PyPI"

    def source_summary(self, source):
        return (f"{', '.join(source.pythons) or 'all pythons'} · "
                f"{', '.join(source.platforms) or 'all platforms'} · "
                f"{', '.join(source.arches) or 'all arches'} · "
                f"{_selection(source)}")

    def describe(self, source) -> SourceDescription:
        return SourceDescription(
            fields=[("Provider", "pypi"), ("Pythons", list(source.pythons)),
                    ("Platforms", list(source.platforms)), ("Arches", list(source.arches)),
                    ("OS floors", f"glibc {source.glibc} · musl {source.musl} · macOS {source.macos}"),
                    ("Requirements", _requirements_text(source))],
            flags=[f for f in ("all", "sdists") if getattr(source, f)],
            location_label="Upstream", location=source.url)

    def unit_label(self, unit):
        flow = "requirements" if unit.options.get("flow") == "req" else "all"
        if not unit.dims:
            return f"{flow} · pure wheels · sdists", ""
        return f"{flow} · {unit.dims['python']} · {unit.dims['platform']} · {unit.dims['arch']}", ""

    def unit_describe(self, unit):
        flow = ("Flow", "requirements list" if unit.options.get("flow") == "req" else "all of PyPI")
        if not unit.dims:
            return [flow, ("Files", "pure wheels and sdists, every target")]
        return [flow, ("Python", unit.dims["python"]), ("Platform", unit.dims["platform"]),
                ("Arch", unit.dims["arch"])]

    # ── config ──────────────────────────────────────────────────────────────

    def to_toml(self, source) -> dict:
        from mmw.core.config import PypiSource
        defaults = PypiSource(provider="pypi")
        d: dict = {"provider": "pypi"}
        for key in ("name", "label", "pythons", "platforms", "arches", "glibc", "musl", "macos",
                    "sdists", "all", "requirements", "requirements_file"):
            if getattr(source, key) != getattr(defaults, key):
                d[key] = getattr(source, key)
        return d

    # ── config → units ──────────────────────────────────────────────────────

    def expand(self, source) -> list:
        """The straight mirror's units, then the requirements list's: same
        shape, `options["flow"] = "req"` telling them apart."""
        units = []
        if source.all:
            units += self._flow_units(source, "all")
        if _has_requirements(source):
            units += self._flow_units(source, "req")
        return units

    @staticmethod
    def _flow_units(source, flow: str) -> list:
        from mmw.core.config import MirrorConfig
        ts = targets(source.pythons, source.platforms, source.arches)
        common = dict(provider="pypi", source_url=source.url, source=source.identity, label=source.label)
        tag = {"flow": "req"} if flow == "req" else {}
        units = [MirrorConfig(name=f"{source.name}-{flow}-universal",
                              options={**tag, "targets": [t.key for t in ts]}, **common)]
        units += [MirrorConfig(name=f"{source.name}-{flow}-{t.key}", options=dict(tag),
                               dims={"python": t.python, "platform": t.platform, "arch": t.arch}, **common)
                  for t in ts]
        return units

    def covers(self, source, unit) -> bool:
        return source.covers(unit)

    def needs_resolving(self, source) -> bool:
        return source.all or _has_requirements(source)

    def resolve(self, source, *, progress=None, context=None):
        from mmw.core.resolve import ResolvedSource
        say = progress or (lambda _m: None)
        context = context or ResolveContext()
        notes: list[str] = []
        errors: list[str] = []
        if not source.all and not _has_requirements(source):
            notes.append(f"{source.name}: nothing selected (all / requirements)")
            return ResolvedSource(source, [], notes, errors)
        lines: list[str] = []
        lines_read = False             # a list that could not be read keeps its previous state
        if _has_requirements(source):
            try:
                lines = source.requirement_lines(context.config_dir)
                lines_read = True
            except (OSError, ValueError) as e:
                errors.append(f"{source.name}: requirements not read — {e}")
        cache = index.IndexCache(context.mirror_dir)
        catalog = _Catalog(cache)
        absent = self._absent(source, context, say)
        # Without the config (tests, previews) nothing is trimmed.
        catalog.window_days = (records.widest_window(context.cfg, source.identity)
                               if context.cfg is not None else None)
        units: list = []
        if source.all:
            if not self._resolve_all(source, cache, catalog, context, say, notes, errors, absent):
                return ResolvedSource(source, [], notes, errors)
            units += self._flow_units(source, "all")
        cache.absent = absent           # (_resolve_all sets it too: never before its refresh)
        if lines_read and not lines:
            # Emptied on purpose: the requirements units sync to empty (and
            # retention gives lockfiles their grace), never to their old set.
            catalog.pinned = _PinnedUniverse(cache, context)
            catalog.req_keep, catalog.req_report = KeepSet(), Report()
            notes.append(f"{source.name}: requirements list is empty — its units sync to nothing")
            units += self._flow_units(source, "req")
        elif lines:
            if not self._resolve_requirements(source, lines, cache, catalog, context, say, notes, errors):
                return ResolvedSource(source, [], notes, errors)
            # A failed target keeps its previous state. req-universal always
            # ships: what the failed targets had is carried (see fetch_all).
            units += [u for u in self._flow_units(source, "req")
                      if not u.dims or _unit_key(u) not in catalog.failed]
        catalog.left_out = absent.only((f.url, f.sha256) for f in cache.passed_over.values())
        notes += [f"⚠ {source.name}: {line}" for line in catalog.left_out.said(
            "PyPI", {url: f.filename for url, f in cache.passed_over.items()})]
        # Pinned wheels bypass the closure's metadata reads.
        pinned = catalog.req_keep.files.values() if catalog.req_keep else ()
        cache.expire(f.metadata_sha256 for unit in pinned for f in unit.values() if f.metadata_sha256)
        with self._lock:
            self.catalog[source.identity] = catalog
        return ResolvedSource(source, units, notes, errors)

    def _absent(self, source, context, say) -> LeftOut:
        """What the source's last sync was told isn't there, or found wrong, and still is."""
        asked = source_candidates(context.mirror_dir, [u.name for u in self.expand(source)], ABSENT_PATH)
        if not asked:
            return asked
        with index._client() as client:
            return still(client, asked, stop_event=context.stop_event, say=lambda text: say(f"{source.name}: {text}"))

    def _resolve_requirements(self, source, lines, cache, catalog, context, say, notes, errors) -> bool:
        ts = targets(source.pythons, source.platforms, source.arches)
        if context.mirror_dir:
            uv_cache = uvmod.cache_dir(context.mirror_dir)
        else:                               # no mirror (previews): a cache for this resolve only
            scratch = tempfile.TemporaryDirectory(prefix="mmw-uv-")
            self._scratch = scratch         # removed when the next resolve replaces it, or at exit
            uv_cache = Path(scratch.name)
        universe = _PinnedUniverse(cache, context)
        say(f"{source.name}: resolving the requirements list ({len(lines)} lines) for {len(ts)} target(s)…")
        result = resolve_requirements(
            lines, ts, source.floors, sdists=source.sdists, universe=universe,
            compile_fn=lambda reqs, t, exclude=(): uvmod.compile_for(
                reqs, t, source.floors, index_url=uvmod.INDEX_URL, cache_dir=uv_cache, exclude=exclude,
                cancelled=context.stop_event.is_set if context.stop_event is not None else None),
            build_fn=lambda f: _build_requires(f, cache), stop_event=context.stop_event, progress=say)
        if context.stop_event is not None and context.stop_event.is_set():
            errors.append(f"{source.name}: stopped while resolving the requirements list")
            return False
        catalog.pinned = universe
        catalog.req_keep, catalog.req_report, catalog.failed = result.keep, result.report, result.failed
        for key in sorted(result.failed):
            why = next((row[2] for row in result.report.unsatisfiable if row[0] == key), "")
            errors.append(f"{source.name}: requirements for {key} could not be resolved — {why}")
        files = {f.filename: f for unit in result.keep.files.values() for f in unit.values()}
        notes.append(f"{source.name}: requirements ({len(lines)} lines) → {len(files)} files, "
                     f"{fmt_size(sum(f.size for f in files.values()))} across "
                     f"{len(ts) - len(result.failed)} target(s); {result.report.summary()}")
        return True

    def _resolve_all(self, source, cache, catalog, context, say, notes, errors, absent) -> bool:
        say(f"{source.name}: reading the PyPI index…")
        refreshed = index.refresh(cache, index._client, threads=context.max_connections, say=say,
                                  stop_event=context.stop_event)
        if refreshed.refused:
            errors.append(f"{source.name}: {refreshed.refused}")
            return False
        if refreshed.stopped:
            errors.append(f"{source.name}: stopped while reading the PyPI index "
                          f"({len(cache.names())} projects cached; the next sync continues)")
            return False
        cache.unread.update(refreshed.failed)
        if refreshed.failed:
            errors.append(f"{source.name}: {len(refreshed.failed)} project page(s) could not be read; "
                          f"their previous state is used: {some(refreshed.failed)}")
        if refreshed.stale:
            notes.append(f"⚠ {source.name}: PyPI answered with an older page than its listing names for "
                         f"{len(refreshed.stale)} project(s); the next sync asks again: {some(refreshed.stale)}")
        if refreshed.gone:
            notes.append(f"⚠ {source.name}: {len(refreshed.gone)} project(s) PyPI lists but has no page for, taken "
                         f"as removed until it does: {some(refreshed.gone)}")
        cache.absent = absent
        if not cache.backfill_requires(say=say, stop_event=context.stop_event):
            errors.append(f"{source.name}: stopped while indexing the cached core metadata")
            return False
        universe = _Universe(cache, context, say)
        ts = targets(source.pythons, source.platforms, source.arches)
        say(f"{source.name}: resolving latest + dependencies for {len(ts)} target(s)…")
        keep, report = keep_closure(universe, ts, source.floors, sdists=source.sdists,
                                    stop_event=context.stop_event, progress=say)
        if context.stop_event is not None and context.stop_event.is_set():
            errors.append(f"{source.name}: stopped while resolving dependencies")
            return False
        if universe.unreadable:
            errors.append(f"{source.name}: {len(universe.unreadable)} release(s) left for the next sync, what they "
                          f"need could not be read: {some(f'{n}=={v}' for n, v in universe.unreadable)} — "
                          f"{failure_reason(universe.failures[0].split(': ', 1)[-1])}")
        catalog.keep, catalog.report = keep, report
        files = {f.filename: f for unit in keep.files.values() for f in unit.values()}
        notes.append(f"{source.name}: {len(cache.names())} projects → {len(files)} files, "
                     f"{fmt_size(sum(f.size for f in files.values()))} across {len(ts) + 1} units; "
                     f"{report.summary()}")
        return True

    # ── fetch ───────────────────────────────────────────────────────────────

    # ── publish ─────────────────────────────────────────────────────────────

    def publish(self, ctx, units):
        """Files at files.pythonhosted.org/… (pool rows, narrowed by the
        network's retention), then the generated pypi.org pages."""
        from mmw.core.publisher.links import publish_by_host, reconcile_extra_prefix
        rows, recs = pypub.published_rows(ctx.pool, units, ctx.network, ctx.today())
        results, hosts = publish_by_host(ctx, rows)
        if ctx.prune and "files.pythonhosted.org" not in hosts:
            # No file survives this network's retention: the host still has to
            # be emptied, which publish_by_host only does for hosts with rows.
            ctx.sink.finalize_group("files.pythonhosted.org", set(), set(), set())
        if ctx.stop_event is not None and ctx.stop_event.is_set():
            return results, set(pypub.HOSTS)
        if ctx.said is not None:
            ctx.said.update({f"{path}#yanked": str(rec.yanked) for path, rec in recs.items() if rec.yanked})
        if ctx.files_only:
            return results, {"files.pythonhosted.org"}
        files = self._pages(rows, recs)
        for rel, data in files.items():
            ctx.sink.write(rel, data)
        if ctx.prune:
            reconcile_extra_prefix(ctx.sink, "pypi-data", set(files))
        return results, {"files.pythonhosted.org"}

    @staticmethod
    def _pages(rows, recs) -> dict[str, bytes]:
        """The pages are derived (spec §5.0): only their data (the shards)
        and the renderer go through the sink; render_derived makes pypi.org/
        from them."""
        return simple.point_pages({row[0] for row in rows}, recs)

    def pages(self, ctx, units) -> dict[str, bytes]:
        rows, recs = pypub.published_rows(ctx.pool, units, ctx.network, ctx.today())
        return self._pages(rows, recs)

    def contribute(self, ctx) -> None:
        from mmw.core.publisher.links import reconcile_extra_prefix
        units = [u for u in ctx.units if u.provider == self.name]
        if units:
            ctx.sink.write("PYPI.md", pypub.pypi_md(ctx.network))
        elif ctx.prune:
            # No renderer left: render_derived removes the pages it made.
            reconcile_extra_prefix(ctx.sink, "pypi-data", set())
            ctx.sink.drop_if_empty("pypi-data")
            if getattr(ctx.sink, "root", None) is not None:
                disk_io.ops.unlink(ctx.sink.root / "PYPI.md", missing_ok=True)

    def preview(self, network, cfg, pool, mirror_dir, result) -> None:
        """Dry-run: what this network publishes only because of its retention."""
        from mmw.core.config import retention_days
        from mmw.core.resolve import network_mirrors
        units = [u for u in network_mirrors(network, cfg, mirror_dir) if u.provider == self.name]
        if not units:
            return
        days, today = retention_days(network.retention), date.today()
        sizes: dict[str, int] = {}
        for unit in units:
            left = {path for path, e in hist.load(pypub._read(pool, unit.name, hist.HISTORY_PATH)).items()
                    if e.left_at is not None and hist.in_window(e.left_at, days, today)}
            for row in pool.mirror_files([unit.name]):
                if row[0] in left:
                    sizes[row[0]] = row[2]
        if sizes:
            result.warnings.append(f"pypi: {len(sizes)} files ({fmt_size(sum(sizes.values()))}) published "
                                   f"only through retention ({network.retention})")

    def nginx_sites(self, units):
        return [Site("pypi.org", root="pypi.org", negotiated_index="/simple/", json_paths="/pypi/"),
                Site("files.pythonhosted.org", root="files.pythonhosted.org")]

    def cert_names(self, network, units) -> list[str]:
        return list(pypub.HOSTS) if units else []

    def progress_unit(self, mirror) -> ProgressUnit:
        return ProgressUnit("releases", mirror.source)

    def fetch_all(self, mirror_config, client, status_callback=None, history=None, releases=None):
        cat = self.catalog.get(mirror_config.source)
        if cat is None:
            raise RuntimeError(f"{mirror_config.name}: the PyPI selection was not resolved "
                               "in this process — sync resolves first; re-run the sync")
        keep, report = cat.flow(mirror_config.options.get("flow", "all"))
        if keep is None:
            raise RuntimeError(f"{mirror_config.name}: the PyPI selection was not resolved "
                               "in this process — sync resolves first; re-run the sync")
        history = history or UnitHistory.empty()
        key = _unit_key(mirror_config)
        kept = sorted(keep.files.get(key, {}).values(), key=lambda f: f.repo_path)
        current = [_package(f) for f in kept]
        held = {p.repo_path for p in current}
        before, never = self._obtainable(cat, hist.load(history.read(hist.HISTORY_PATH)), history, held)
        if never and status_callback:
            status_callback(f"⚠ {len(never)} file(s) removed from PyPI before they could be downloaded, "
                            f"no longer asked for: {some(never)}")
        carried = []
        if key == UNIVERSAL and mirror_config.options.get("flow") == "req" and cat.failed:
            # A failed target's pure files are not in this resolve; whatever the
            # unit held as current stays current until that target resolves again.
            carried = [p for p in hist.as_packages(e for e in before.values() if e.left_at is None)
                       if p.repo_path not in held]
            current += carried
            held |= {p.repo_path for p in carried}
        today = date.today()
        # What no network still wants leaves history and refs; prune frees it.
        advanced = {path: e for path, e in hist.advance(before, current, today.isoformat()).items()
                    if hist.in_window(e.left_at, cat.window_days, today)}
        retained = [p for p in hist.retained(advanced) if p.repo_path not in held]
        packages = current + retained
        # Every kept wheel's PEP 658 metadata, by hash and without its body: the
        # engine skips what the pool holds and fetches only the rest, so a
        # million-wheel unit never holds a million bodies. What the resolve
        # already downloaded is read back from the index cache, not refetched.
        local = cat.cache.metadata
        metadata = [MetadataFile(url=f.url + ".metadata", repo_path=f.repo_path + ".metadata",
                                 expected_sha256=f.metadata_sha256, local=local, optional=True)
                    for f in kept if f.kind == "wheel" and f.metadata_sha256]
        # A retained or carried wheel keeps its core metadata, known from the unit's own refs.
        for p in [*retained, *carried]:
            checksum = history.checksum(p.repo_path + ".metadata")
            if checksum is not None:
                metadata.append(MetadataFile(url=p.url + ".metadata", repo_path=p.repo_path + ".metadata",
                                             expected_sha256=checksum, local=local, optional=True))
        # In the cache's storage order: the engine's reads of it are one forward pass.
        order = cat.cache.metadata_order(m.expected_sha256 for m in metadata)
        metadata.sort(key=lambda m: order.get(m.expected_sha256, len(order)))
        report = report if key == UNIVERSAL else report.for_units({key})
        unit_records, removed = self._records(cat, kept, [*retained, *carried], history)
        if removed and status_callback:
            status_callback(f"{len(removed)} retained file(s) removed from PyPI")
        if key == UNIVERSAL and cat.left_out:
            metadata.append(MetadataFile(url="", repo_path=ABSENT_PATH, content=absent_json(cat.left_out)))
        metadata.append(MetadataFile(url="", repo_path=REPORT_PATH, content=report.to_json(removed)))
        metadata.append(MetadataFile(url="", repo_path=hist.HISTORY_PATH, content=hist.dump(advanced)))
        metadata.append(MetadataFile(url="", repo_path=records.RECORDS_PATH,
                                     content=records.dump(unit_records)))
        return packages, metadata

    @staticmethod
    def _universe(cat):
        return cat.cache if cat.keep is not None or cat.pinned is None else cat.pinned

    @classmethod
    def _obtainable(cls, cat, before, history, current):
        """(the history without what can't be had, its release names): history
        lists what was wanted, so a file that never came would be asked for
        until its retention ends. It stays while PyPI lists it."""
        older = {path: e for path, e in before.items() if path not in current}
        pooled = history.pooled({e.sha256 for e in older.values()})
        listed: dict[str, set[str]] = {}
        out, never = dict(before), []
        for path, e in older.items():
            project = e.item_id.split("==", 1)[0]
            if e.sha256 in pooled or project in cat.cache.unread:
                continue
            if project not in listed:
                listed[project] = {f.repo_path for f in cls._universe(cat).files(project)}
            if path not in listed[project] and project not in cat.cache.unread:     # (reading it may have failed)
                del out[path]
                if not cat.cache.absent.has(e.url, e.sha256):       # (else it is still there, and named as left out)
                    never.append(e.item_id)
        return out, never

    @classmethod
    def _records(cls, cat, kept, older, history):
        """Current files from the index; retained/carried ones from the last
        records, their yank state refreshed from the index. A unit synced
        before records existed has none: those come from the index outright.
        Each project's index entry is decoded once, however many files it has."""
        out = {f.repo_path: records.record_of(f) for f in kept}
        previous = records.load(history.read(records.RECORDS_PATH))
        by_project: dict[str, list] = {}
        for p in older:
            project = p.item_id.split("==", 1)[0]
            by_project.setdefault(project, []).append(p)
        removed = []
        universe = cls._universe(cat)
        for project, packages in by_project.items():
            now = {f.repo_path: f for f in universe.files(project)}
            for p in packages:
                rec, current = previous.get(p.repo_path), now.get(p.repo_path)
                if rec is not None:
                    if current is None and project not in cat.cache.unread:
                        removed.append(p.repo_path)
                        rec = dataclasses.replace(rec, yanked=rec.yanked or "removed from PyPI")
                    out[p.repo_path] = rec if current is None else dataclasses.replace(rec, yanked=current.yanked)
                elif current is not None:
                    out[p.repo_path] = records.record_of(current)
        return out, sorted(removed)

    def fetch_packages(self, mirror_config, client, status_callback=None):
        return self.fetch_all(mirror_config, client, status_callback)[0]

    def fetch_metadata(self, mirror_config, client, releases=None):
        return self.fetch_all(mirror_config, client)[1]

    def repair_packages(self, unit, pool, *, status_callback=None, stop_event=None):
        saved = pool.retry_plan(unit.name)
        if saved is None:
            raise RuntimeError("no saved PyPI retry plan; run a normal sync first")
        token, failures = saved
        return [PackageInfo(**f["package"]) for f in failures], token
