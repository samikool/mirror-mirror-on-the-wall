"""Repository history after successful syncs, with network-selected views.

Repository points freeze accumulated per-unit state. Network recordings link
each repository's current points (or their layer views); only the network's
own track comes from a walk. Publishing and bundling never create repository
states.
"""
from __future__ import annotations

import functools
import json
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

from mmw.core import disk_io
from mmw.core.config import Config, NetworkConfig
from mmw.core.pool import Pool, shared_pool_lock
from mmw.core.snapshots import recorded_repos, walk_tree


@dataclass
class PointsReport:
    network: str
    new: list[str] = field(default_factory=list)        # "a stable 2026-11-01"
    warnings: list[str] = field(default_factory=list)
    settings: str = "{}"                                # the walk's (what nginx is generated from)
    walked: dict[str, list[int]] = field(default_factory=dict)   # repository → its points from the walk
    notes: list[str] = field(default_factory=list)      # said plainly: "lab: nothing it serves changed — …"


def _reader(pool: Pool, rows: dict[str, str]):
    def read(path: str) -> bytes | None:
        cs = rows.get(path)
        f = pool.blob_file(cs) if cs else None
        if f is None:
            return None
        try:
            return disk_io.ops.read_bytes(f)
        except OSError:
            return None
    return read


def by_repo(rows: dict[str, str], settings: str, network: str) -> dict[str, dict[str, str]]:
    """A network's rows per repository; those of none under `network:{name}`."""
    from mmw.core.repos import attribute
    repos = recorded_repos(settings)
    out: dict[str, dict[str, str]] = {}
    for path, cs in rows.items():
        repo = attribute(path, repos)
        out.setdefault(repo if repo is not None else f"network:{network}", {})[path] = cs
    return out


def split_repo(pool: Pool, repo: str, rows: dict[str, str], settings: str, stamp: str) -> list:
    """One repository's PointDrafts (a `network:` one is a single point)."""
    from mmw.site import tracks
    if repo.startswith("network:"):
        return [tracks.PointDraft("network", tracks.content_ident(rows), stamp, {}, rows)]
    return tracks.split_tracks(rows, recorded_repos(settings)[repo], _reader(pool, rows), stamp)


def split_rows(pool: Pool, rows: dict[str, str], settings: str, network: str, stamp: str) -> list[tuple[str, object]]:
    """(repo, PointDraft) for every point in a network's rows; the rows of no
    repository are one `network` track of `network:{name}`."""
    return [(repo, d) for repo, mine in sorted(by_repo(rows, settings, network).items())
            for d in split_repo(pool, repo, mine, settings, stamp)]


def _say(repo: str, draft, cfg: Config) -> str:
    from mmw.core.repos import repository_label
    from mmw.site.tracks import track_suite
    from mmw.site.versionref import day
    label = repo.split(":", 1)[1] + " (network)" if repo.startswith("network:") else repository_label(repo, cfg)
    suite = track_suite({"name": draft.track, "suite": draft.fields.get("Suite"), "codename": draft.fields.get("Codename")})
    return f"{label} {suite} {day(draft.date)}"


def partial_sync_note(pool, repo, current, recorded, now) -> str:
    """What a sync left half done, said plainly: the architectures (or
    components) whose indexes don't match the suite's Release now, and the
    date the suite stays at until they sync — "arm64 didn't sync — jammy
    stays at 2022-04-21 until it does"."""
    import re
    from mmw.core.point_check import check_suite
    from mmw.core.repository_points import _blob_reader
    from mmw.site.versionref import day
    blob = _blob_reader(pool)
    changed = {p for p in recorded.keys() | now.keys() if recorded.get(p) != now.get(p)}
    tracks = {}
    for point in pool.points_of(current).values():
        track = pool.track_of_point(point.id)
        if track is not None and track.name and '/dists/' in track.name:
            tracks[track.name] = point
    notes, older = [], False
    for name, point in sorted(tracks.items()):
        if not any(p.startswith(name + '/') for p in changed):
            continue
        suite, date = name.rsplit('/dists/', 1)[1], day(point.date)
        if any(p in now for p in (f"{name}/Release", f"{name}/InRelease")):
            root = blob(now.get(f"{name}/Release") or now[f"{name}/InRelease"]) or b""
            from mmw.core.apt_index import release_body
            from mmw.site.tracks import release_date
            if release_date(release_body(root).decode("utf-8", "replace"), point.date)[0] < point.date:
                older = True                          # said when it was recorded (`_without_older`)
                continue
        problems = check_suite(now, name, lambda path: blob(now[path]) if path in now else None)
        behind = set()
        for problem in problems:
            arch = re.search(r'(?:binary|Contents|installer|Components)-([A-Za-z0-9_]+)', problem)
            if arch:
                behind.add(arch.group(1))
            elif problem.endswith(' is missing'):
                behind.add('packages')            # an index names a file that never arrived
            else:
                behind.add(problem.split('/', 1)[0].split(' ', 1)[0])
        if behind == {'packages'}:
            notes.append(f"{repo}: {suite}'s indexes name packages that aren't here — it stays at {date} until they are")
        elif behind:
            notes.append(f"{repo}: {', '.join(sorted(behind))} didn't sync — {suite} stays at {date} until it does")
        else:
            notes.append(f"{repo}: {suite} changed without a new point — it stays at {date} until a sync completes")
    if older and not notes:
        return ''
    return '; '.join(notes) or f"{repo}: files changed without a new point — it stays at its last point until a sync completes"


def _check_signatures(pool, cfg, repo, units, recorded, mirror_dir, say) -> None:
    """Who signed each suite just recorded, by the source's key or the
    distributions'. One that doesn't verify, or couldn't be checked with the
    key it has, is said and marked: it is mirrored all the same. Points marked
    before are checked again, so the right key clears them."""
    from mmw.core import signatures
    from mmw.core.config import normalize_url
    from mmw.core.repos import repository_label
    from mmw.site.tracks import track_suite
    from mmw.site.versionref import day
    if not units or units[0].provider not in ("apt", "apt-flat"):
        return
    source = next((s for s in cfg.sources if normalize_url(getattr(s, "url", "") or "") == repo), None)
    keys = signatures.source_keys(source, units[0], mirror_dir)
    marked = pool.point_signatures()
    new = {pid for pid, created, _ in recorded if created}
    again = [pid for pid in marked if pid not in {p for p, *_ in recorded}]
    for pid in [*(pid for pid, _, _ in recorded), *again]:
        point = pool.points_of([pid]).get(pid)
        track = pool.track_of_point(pid) if point is not None and point.held else None
        if track is None or track.repo != repo or not track.name:
            continue
        files = pool.point_files(pid)
        read = _reader(pool, files)
        found = {name: data for name in ("InRelease", "Release", "Release.gpg")
                 if f"{track.name}/{name}" in files and (data := read(f"{track.name}/{name}")) is not None}
        verdict = signatures.judge(found, keys)
        bad = signatures.is_bad(verdict)
        if bad or verdict == signatures.VERIFIED:
            pool.set_point_signature(pid, verdict if bad else None)
        elif pid in new or marked.get(pid, "").startswith("not checked"):   # never over an earlier answer
            pool.set_point_signature(pid, verdict if signatures.is_missed(verdict) else None)
        what = f"{repository_label(repo, cfg)} {track_suite(track)} {day(point.date)}"
        if bad and pid not in again:
            say(f"  ⚠ {what}: signature doesn't verify — {verdict.removeprefix('bad: ')}. Mirrored and marked; "
                "check it before you publish or bundle it. If upstream changed its key, set the new one "
                "(gpg_key_url, or Edit the source) and sync again.")
        elif pid in new and verdict.startswith("not checked"):
            if keys is None:
                hint = " — gpg_key_url on the source sets one" if "no key is set" in verdict else ""
                say(f"  {what}: signature {verdict}{hint}")
            else:                                # a key is named, so someone counts on the check
                say(f"  ⚠ {what}: signature {verdict}")


@dataclass(frozen=True)
class SignatureNote:
    """A point whose upstream signature doesn't verify, or wasn't checked."""
    repo: str
    track: str
    text: str


def signature_notes(pool, cfg, point_ids) -> list[SignatureNote]:
    """What publishing or syncing `point_ids` should say of their signatures:
    one note per point marked (`Pool.point_signatures`), in `point_ids`' order."""
    from mmw.core.repos import repository_label
    from mmw.core.signatures import problem
    from mmw.site.tracks import track_suite
    from mmw.site.versionref import day
    marked, out = pool.point_signatures(), []
    ids = [pid for pid in dict.fromkeys(point_ids) if pid in marked]
    points = pool.points_of(ids)
    for pid in ids:
        point, track = points.get(pid), pool.track_of_point(pid)
        if point is None or track is None:
            continue
        suite = track_suite(track)
        out.append(SignatureNote(track.repo, track.name,
                                 f"{repository_label(track.repo, cfg)} {suite} {day(point.date)}: "
                                 f"{problem(marked[pid])}"))
    return sorted(out, key=lambda n: n.text)


def network_signature_notes(network, cfg, mirror_dir) -> list[str]:
    """`signature_notes` of what publishing `network` now would lay out."""
    from mmw.core.pool import database_path
    from mmw.core.repos import repository_key
    from mmw.core.resolve import network_mirrors
    from mmw.core.transfer_ranges import repository_targets
    if not disk_io.ops.exists(database_path(Path(mirror_dir))):
        return []
    with Pool(mirror_dir, read_only=True) as pool:
        if not pool.point_signatures():
            return []
        units = network_mirrors(network, cfg, mirror_dir)
        suites = {f"{u.mirror_base}/dists/{u.suite}" if u.suite else u.mirror_base for u in units}
        ids = [pid for repo in sorted({repository_key(u) for u in units}) for pid in repository_targets(pool, repo)]
        return [n.text for n in signature_notes(pool, cfg, ids) if n.track in suites]


def _without_older(pool, cfg, repo, recorded, say) -> list:
    """`recorded` less each suite whose Release upstream dated before the one
    current here (a stale mirror or CDN edge): kept in history, not published."""
    from mmw.core.repos import repository_label
    from mmw.core.repository_points import current_repository_points
    from mmw.site.versionref import day
    now = {p.track: p for p in pool.points_of(current_repository_points(pool, repo)).values() if p.held}
    kept = []
    for pid, created, draft in recorded:
        mine = pool.points_of([pid])[pid]
        newer = now.get(mine.track)
        if not draft.track or newer is None or newer.id == pid or draft.date >= newer.date:
            kept.append((pid, created, draft))
            continue
        label, suite = repository_label(repo, cfg), draft.track.rsplit("/", 1)[-1]
        say(f"  ⚠ {label} {suite}: upstream served an older Release ({day(draft.date)}) than the one here "
            f"({day(newer.date)}) — kept in history, the newer one is still published. If upstream really went "
            f"back: mmw history delete {label} {day(newer.date)} --suite {suite} --yes, then sync again.")
    return kept


# ── the walk's fingerprint ──────────────────────────────────────────────────
#
# A sync that changed nothing a network serves need not walk it again. The
# fingerprint covers everything a walk reads (config, units, the slices and
# point views it lays out, layer views, keys, upstream files, images,
# dist-upgrade blobs, mmw itself) and what the last recording left; equal
# fingerprints, equal walk. Stored only after a recording completes.

WALK_FINGERPRINT = "walk-fingerprint:"      # pool meta, `{prefix}{network}`
WALK_WARNINGS = "walk-warnings:"            # the walk's own warnings, said again when skipped
_FINGERPRINT_FORMAT = 1
_EACH = "(SELECT value FROM json_each(?))"


def _code_identity() -> list:
    """mmw's version, and its package files' (path, size, mtime): a source
    checkout changes the code without changing the version."""
    from mmw.core import runtime
    try:
        version = runtime.mmw_version()
    except Exception:  # noqa: BLE001 — not installed as a distribution: the files still say
        version = None
    return [version, sys.version, _dependency_versions(), _package_files()]


@functools.lru_cache(maxsize=1)
def _dependency_versions() -> list:
    """The installed versions of mmw's direct dependencies."""
    import re
    from importlib import metadata
    out = []
    try:
        requires = metadata.requires("mmw") or []
    except Exception:  # noqa: BLE001 — not installed as a distribution
        return out
    for req in requires:
        name = re.split(r"[\s;<>=!~\[(]", req, maxsplit=1)[0]
        try:
            out.append((name, metadata.version(name)))
        except Exception:  # noqa: BLE001 — a dependency this Python doesn't need (a marker)
            out.append((name, None))
    return sorted(out)


@functools.lru_cache(maxsize=1)
def _package_files() -> list:
    import os
    import mmw
    root = Path(mmw.__file__).parent
    out = []
    for folder, dirs, files in disk_io.ops.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            st = disk_io.ops.stat(os.path.join(folder, name))
            out.append((os.path.relpath(os.path.join(folder, name), root), st.st_size, st.st_mtime_ns))
    return out


def _image(result) -> list:
    return [result.path.name if result.path is not None else None, result.checksum,
            result.error, list(result.notes)]


def walk_inputs(pool, network, cfg, mirror_dir, repository_files, point_views, layered) -> str:
    """A digest of everything a walk of `network` reads. Resolving its images
    pulls them, as the walk would (inside `resolved_once`, the walk reuses
    the answer)."""
    from mmw.core.publisher.links import _key_groups, file_checksum, upstream_files
    from mmw.core.repos import repository_key
    from mmw.core.resolve import network_mirrors
    from mmw.core.transfer_ranges import repository_targets
    from mmw.providers import get_provider
    from mmw.site.tracks import content_ident
    units = sorted((u for u in network_mirrors(network, cfg, mirror_dir) if get_provider(u.provider).publishes),
                   key=lambda u: u.name)
    repos = sorted({repository_key(u) for u in units} | set(repository_files))
    ids = sorted({pid for repo in repos for pid in repository_targets(pool, repo)})
    keys = []
    for group in sorted(_key_groups(units)):
        folder = Path(mirror_dir) / "keys" / group
        if disk_io.ops.is_dir(folder):
            keys += [(f"{group}/{f.name}", file_checksum(f)) for f in sorted(disk_io.ops.iterdir(folder))
                     if disk_io.ops.is_file(f)]
    upstream = sorted((rel, file_checksum(f)) for rel, f in upstream_files(mirror_dir, units).items())
    images = {}
    if network.nginx:
        from mmw.core.publisher.nginx_container import CACHE, nginx_image
        images["nginx"] = _image(nginx_image(Path(mirror_dir) / CACHE))
    from mmw.providers import all_providers
    for provider in all_providers():
        if any(u.provider == provider.name for u in units):
            image = provider.runtime_image(mirror_dir)        # what its `contribute` ships
            if image is not None:
                images[provider.name] = _image(image)
    dist_upgrade = []
    if network.dist_upgrade:
        dist_upgrade = [str(pool.find_blob(f"changelogs.ubuntu.com/{name}"))
                        for name in ("meta-release", "meta-release-lts")]
    each = json.dumps(ids)
    with pool._read() as c:
        point_rows = c.execute(
            "SELECT p.id, p.track, p.ident, p.files, p.date, p.stamp, p.held, p.legacy, t.repo, t.name, "
            "t.suite, t.codename FROM points p JOIN tracks t ON t.id = p.track "
            f"WHERE p.id IN {_EACH} ORDER BY p.id", (each,)).fetchall()
        scopes = c.execute(f"SELECT point, network FROM point_scopes WHERE point IN {_EACH} "
                           "ORDER BY point, network", (each,)).fetchall()
        unit_files = c.execute(
            "SELECT point, COUNT(*), TOTAL(unit), TOTAL(path), TOTAL(blob), TOTAL(hashed) "
            f"FROM point_unit_files WHERE point IN {_EACH} GROUP BY point ORDER BY point", (each,)).fetchall()
    views = {str(pid): pool.layer_views(network.name, pid) for pid in ids}
    provider_views = {repo: {"points": v.point_ids, "units": [u.model_dump(mode="json") for u in v.units],
                             "coords": v._coords, "as_of": str(v.as_of), "retention": v.retention,
                             "name": v.name}
                      for repo, v in sorted(point_views.items())}
    return _digest({
        "code": _code_identity(),
        "config": cfg.model_dump(mode="json"),
        "network": network.model_dump(mode="json"),
        "units": [u.model_dump(mode="json") for u in units],
        "files": {repo: content_ident(files) for repo, files in sorted(repository_files.items())},
        "point_views": provider_views,
        "points": point_rows, "scopes": scopes, "unit_files": unit_files,
        "layer_views": views, "view_digests": dict(sorted(layered.digests.items())),
        "keys": keys, "upstream": upstream, "images": images, "dist_upgrade": dist_upgrade,
    })


def _recorded_state(pool, network: str) -> dict:
    """What a network's recordings left: its last recording, those points'
    rows, the points it links, their slices and its settings."""
    recorded = pool.latest_recordings(network)
    each = json.dumps(sorted({pid for pids in recorded.values() for pid in pids}))
    with pool._read() as c:
        return {
            "recorded": sorted(recorded.items()),
            "points": c.execute("SELECT id, track, ident, files, date, stamp, held, legacy FROM points "
                                f"WHERE id IN {_EACH} ORDER BY id", (each,)).fetchall(),
            "linked": c.execute("SELECT point, stamp FROM network_points WHERE network = ? ORDER BY point",
                                (network,)).fetchall(),
            "slices": c.execute("SELECT point, files FROM network_slices WHERE network = ? ORDER BY point",
                                (network,)).fetchall(),
            "dates": c.execute("SELECT point, date FROM network_slice_dates WHERE network = ? ORDER BY point",
                               (network,)).fetchall(),
            "settings": c.execute("SELECT stamp, settings FROM network_settings WHERE network = ? "
                                  "ORDER BY stamp DESC LIMIT 1", (network,)).fetchall(),
        }


def _digest(data) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def walk_fingerprint(pool, network, cfg, mirror_dir, repository_files, point_views, layered, *,
                     inputs: str | None = None) -> str:
    """sha256 over what a walk of `network` reads (`walk_inputs`; computed
    when not given) and what its last recording left (`_recorded_state`):
    that recording's point ids, those points' rows — `held` included, so a
    point dropped since makes a walk — and the network's linked points,
    slices, slice dates and latest settings. Equal fingerprints, equal walks
    and recordings."""
    if inputs is None:
        inputs = walk_inputs(pool, network, cfg, mirror_dir, repository_files, point_views, layered)
    return _digest({"format": _FINGERPRINT_FORMAT, "inputs": inputs,
                    "recorded": _recorded_state(pool, network.name)})


def _may_skip(network, cfg, mirror_dir, repository_files, point_views, layered) -> bool:
    """Whether a walk could be skipped at all: every repository the network
    serves is laid out from its points (none walked from live refs, which
    move without a point), and no layer is in error."""
    from mmw.core.repos import repository_key
    from mmw.core.repository_points import provider_scoped
    from mmw.core.resolve import network_mirrors
    from mmw.providers import get_provider
    if layered.errors:
        return False
    units = network_mirrors(network, cfg, mirror_dir)
    if not units or not all(get_provider(u.provider).publishes for u in units):
        return False
    repos = {repository_key(u) for u in units}
    return all(repo in repository_files and (not provider_scoped(repo) or repo in point_views) for repo in repos)


def _last_recording_intact(pool, network: str) -> bool:
    """The network's last recording names points that are all still here,
    files and all, and its settings are kept."""
    ids = {pid for pids in pool.latest_recordings(network).values() for pid in pids}
    if not ids or pool.settings_at(network, "99999999T999999Z") is None:
        return False
    found = pool.points_of(sorted(ids))
    return set(found) == ids and all(p.held for p in found.values())


def record_network_points(network: NetworkConfig, cfg: Config, mirror_dir: Path, *, stamp: str | None = None,
                          progress=None, stop_event=None, after_sync: bool = False,
                          fresh=frozenset()) -> PointsReport:
    """Record `network`'s points; the ones new to it are said. Each
    repository's current points (a layered one's: their views, built first)
    are linked with their slice digests and the recording. A walk records
    only the network's own track (keys, PyPI's pages, the gallery) — and a
    repository no sync ever recorded a point of, whose refs are all it has.
    `fresh`: repository points the sync just recorded (their layer views
    serve from the point's date).

    After a sync (`after_sync`), a network whose `walk_fingerprint` equals
    the one its last recording stored is not walked: that recording is
    linked again, as a walk would find it. Any other recording clears the
    stored fingerprint until it completes."""
    from mmw.core.publisher.manifest import now_stamp
    stamp = stamp or now_stamp()
    report = PointsReport(network.name)
    from mmw.core.container_image import resolved_once
    from mmw.core.publisher.links import checksums_once
    with shared_pool_lock(mirror_dir), Pool(mirror_dir) as pool, resolved_once(), checksums_once():
        from mmw.core.repository_points import (
            current_repository_points, selected_point_files, current_ref_projection, shared_files,
            provider_scoped, provider_view, files_for_settings, slice_ident, wire_draft,
        )
        from mmw.core.repos import repository_key
        from mmw.core.resolve import network_mirrors
        from mmw.core.layers import build_network_layers, served_files
        from mmw.site.tracks import content_ident
        # A layer is a view of each current point: built (or found unchanged)
        # before the points are linked, so the network links what it serves.
        layered = build_network_layers(network, cfg, mirror_dir, pool, stamp=stamp, fresh=fresh)
        report.warnings += layered.warnings
        if layered.errors:
            if not after_sync:
                raise ValueError(f"points of {network.name} not recorded: " + "; ".join(layered.errors[:5]))
            report.warnings += layered.errors
        selected = network_mirrors(network, cfg, mirror_dir)
        repository_files, point_views, slices_of = {}, {}, {}
        for repo in sorted({repository_key(u) for u in selected}):
            candidates = current_repository_points(pool, repo)
            if not candidates:
                continue                          # see below: its recording, or (never synced) its refs
            # The network's slice of each point: a layer's view, a provider's publish.
            slices = {pid: selected_point_files(pool, pid, selected, network) for pid in candidates}
            if provider_scoped(repo):
                view = provider_view(pool, repo, candidates, units=selected, network=network)
                if view is not None:
                    point_views[repo] = view      # its pages are published from the point too
            else:
                plain = {path: cs for pid in candidates
                         for path, cs in selected_point_files(pool, pid, selected, network.name).items()}
                actual = current_ref_projection(pool, [u for u in selected if u.source == repo],
                                                shared_files(pool, candidates))
                if plain != actual:
                    if note := partial_sync_note(pool, repo, candidates, plain, actual):
                        report.warnings.append(note)
            repository_files[repo] = {p: cs for files in slices.values() for p, cs in files.items()}
            slices_of[repo] = slices
        for repo, files in served_files(pool, network, cfg, mirror_dir).items():
            repository_files.setdefault(repo, files)     # points none is current of yet: as their views
        # Nothing it serves changed since its last recording: that recording
        # stands, seen again — what a walk would find and record.
        key, inputs = WALK_FINGERPRINT + network.name, None
        stored = pool.get_meta(key)
        pool.set_meta(key, None)              # it stands again only once this recording completes
        unchanged = False
        if after_sync and not (stop_event is not None and stop_event.is_set()):
            try:
                if _may_skip(network, cfg, mirror_dir, repository_files, point_views, layered):
                    inputs = walk_inputs(pool, network, cfg, mirror_dir, repository_files, point_views, layered)
                    unchanged = stored is not None and _last_recording_intact(pool, network.name) \
                        and stored == walk_fingerprint(pool, network, cfg, mirror_dir, repository_files,
                                                       point_views, layered, inputs=inputs)
            except Exception:  # noqa: BLE001 — a fingerprint that can't be worked out: walk
                inputs, unchanged = None, False
        if unchanged:
            recorded = pool.latest_recordings(network.name)
            for repo, ids in sorted(recorded.items()):
                # As the walk links: a repository with a slice here, and the network's own track.
                if repo == f"network:{network.name}" or any((slices_of.get(repo) or {}).values()):
                    for pid in ids:
                        pool.link_network_point(network.name, pid, stamp)
            report.settings = pool.settings_at(network.name, "99999999T999999Z")
            report.warnings += json.loads(pool.get_meta(WALK_WARNINGS + network.name) or "[]")
            report.notes.append(f"{network.name}: nothing it serves changed — not walked again")
            pool.set_meta(key, stored)
            return report
        walk_options = {"repository_files": repository_files, "point_views": point_views} if repository_files else {}
        rows, settings, warnings = walk_tree(network, cfg, mirror_dir, pool, progress=progress,
                                             stop_event=stop_event, **walk_options)
        report.warnings += warnings
        report.settings = settings
        recorded = pool.latest_recordings(network.name)
        net_repo = f"network:{network.name}"
        repos_now = by_repo(rows, settings, network.name)
        for repo, ids in recorded.items():
            if ids and repo not in repos_now and repo not in slices_of:
                pool.record_recording(network.name, repo, stamp, [])
        for repo, slices in sorted(slices_of.items()):
            if after_sync and not any(slices.values()):
                continue
            # A point whose slice is one already recorded of its track is that point.
            previous = pool.points_of(recorded.get(repo) or [])
            for pid, files in list(slices.items()):
                if not files:
                    continue
                point = pool.points_of([pid])[pid]
                mine = slice_ident(pool, pid, files, settings)
                unchanged = next((old.id for old in previous.values() if old.held and old.track == point.track
                                  and files_for_settings(pool, old.id, settings) == files
                                  and slice_ident(pool, old.id, files, settings) == mine), None)
                if unchanged is not None and unchanged != pid:
                    del slices[pid]
                    slices[unchanged] = files
            ids = [pid for pid, files in slices.items() if files]
            for pid in ids:
                wire = wire_draft(pool, pid, slices[pid], settings, stamp)
                if pool.link_network_point(network.name, pid, stamp):
                    report.new.append(_say(repo, wire, cfg))
                pool.set_network_slice(network.name, pid, slice_ident(pool, pid, slices[pid], settings), date=wire.date)
            if sorted(recorded.get(repo) or []) != sorted(ids):
                pool.record_recording(network.name, repo, stamp, ids)
        for repo, mine in sorted(repos_now.items()):
            if repo in slices_of:
                continue
            if repo != net_repo and pool.repository_points(repo, stubs=True):
                continue                  # no current point: its recording stands, its points are read
            if after_sync and repo != net_repo and any(repository_key(u) == repo for u in selected):
                continue                  # this track has never completed a sync
            # The network's own track, and a repository no sync ever recorded
            # (its refs are all there is): what the walk laid out.
            last = recorded.get(repo) or []
            if last and content_ident({p: c for pid in last for p, c in pool.point_files(pid).items()}) \
                    == content_ident(mine):
                for pid in last:               # unchanged since the last recording: seen again
                    pool.link_network_point(network.name, pid, stamp)
                if repo != net_repo:
                    report.walked[repo] = list(last)
                continue
            ids = []
            for draft in split_repo(pool, repo, mine, settings, stamp):
                pid, _new = pool.record_point(repo, draft, stamp, scope=network.name)
                ids.append(pid)
                pool.set_network_slice(network.name, pid, content_ident(draft.files))
                if pool.link_network_point(network.name, pid, stamp) and repo != net_repo:
                    report.new.append(_say(repo, draft, cfg))
            if sorted(last) != sorted(ids):
                pool.record_recording(network.name, repo, stamp, ids)
            if repo != net_repo:
                report.walked[repo] = ids
        pool.record_settings(network.name, stamp, settings)
        if inputs is not None:
            try:
                pool.set_meta(WALK_WARNINGS + network.name, json.dumps(warnings))
                pool.set_meta(key, walk_fingerprint(pool, network, cfg, mirror_dir, repository_files,
                                                    point_views, layered, inputs=inputs))
            except Exception:  # noqa: BLE001 — the recording stands; the next sync walks
                report.warnings.append(f"couldn't remember what {network.name} serves — the next sync walks it")
                try:
                    pool.set_meta(key, None)
                except Exception:  # noqa: BLE001
                    pass
    return report


def _some(names: list[str], limit: int = 3) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _behind(pool, repo, units) -> list[str]:
    """The configured units of `repo` whose last sync failed."""
    from mmw.core.repository_points import coordinates
    failed = pool.failed_units(repo)
    return sorted(u.name for u in units
                  if json.dumps(coordinates(u), sort_keys=True, separators=(",", ":")) in failed) if failed else []


UNREAD = "unread-units"      # pool meta: units whose last sync couldn't read what upstream has


def _note_unread(pool, attempted, outcomes) -> None:
    """Which units' last sync failed before its files: a retry of missing
    files doesn't bring those up to date (`cured_by_retry`)."""
    if outcomes is None:
        return
    summaries = {o.mirror: o for o in outcomes}
    unread = set(json.loads(pool.get_meta(UNREAD) or "[]"))
    before = set(unread)
    for u in attempted:
        s = summaries.get(u.name)
        (unread.add if s is None or not getattr(s, "metadata_ok", True) else unread.discard)(u.name)
    if unread != before:
        pool.set_meta(UNREAD, json.dumps(sorted(unread)))


def cured_by_retry(mirror_dir: Path, mirrors, outcomes) -> list:
    """The outcomes of a retry of missing files that completed a unit: its
    last sync failed only for the files the retry has now fetched. Recording
    these (`record_points_after_sync`) is what lets publish and bundle ship
    them. [] when the retry completed nothing."""
    from mmw.core.repos import repository_key
    from mmw.core.repository_points import coordinates
    by_name = {m.name: m for m in mirrors}
    done = []
    with Pool(mirror_dir, read_only=True) as pool:
        unread = set(json.loads(pool.get_meta(UNREAD) or "[]"))
        for o in outcomes:
            m = by_name.get(o.mirror)
            if m is None or not o.ok or not o.total or o.mirror in unread:
                continue
            if json.dumps(coordinates(m), sort_keys=True, separators=(",", ":")) in pool.failed_units(repository_key(m)):
                done.append(o)
    return done


def record_points_after_sync(cfg: Config, mirror_dir: Path, synced_sources: set[str],
                             say=print, *, outcomes=None, attempted=None, failed=None) -> list[PointsReport]:
    """Record the points of every network that selects a source that just
    synced. A network whose walk fails is said and skipped; what wasn't
    recorded, so isn't what publish and bundle ship, is added to `failed`."""
    failed = [] if failed is None else failed
    from mmw.core.resolve import network_mirrors
    from mmw.core.resolve import available_mirrors
    from mmw.core.repos import repository_key
    from mmw.core.repository_points import (
        record_repository, set_current_repository_points, set_repository_synced, accumulated_refs, coordinates, provider_scoped,
        recorded_whole,
    )
    from mmw.core.publisher.manifest import now_stamp
    units = list({u.name: u for u in [*cfg.mirrors, *available_mirrors(cfg, mirror_dir),
                                    *(attempted or [])]}.values())
    by_repo_units = {}
    for unit in units:
        if unit.source in synced_sources:
            by_repo_units.setdefault(repository_key(unit), []).append(unit)
    successes = {o.mirror for o in outcomes if o.ok} if outcomes is not None else None
    stamp = now_stamp()
    fresh = set()                       # this sync's points: a layer's first view serves from their date
    try:
        with shared_pool_lock(mirror_dir), Pool(mirror_dir) as pool:
            requested_all = [u for u in (attempted or units)
                             if outcomes is not None and (attempted is not None or any(o.mirror == u.name for o in outcomes))]
            pool.record_unit_outcomes((repository_key(u), coordinates(u), u.name in successes) for u in requested_all)
            _note_unread(pool, requested_all, outcomes)
            for repo, mine in by_repo_units.items():
                if successes is not None and provider_scoped(repo):
                    # One point holds every unit: with one behind, it would mix
                    # two days (an app without the library it needs).
                    behind = _behind(pool, repo, mine)
                    if behind:
                        from mmw.core.repos import repository_label
                        from mmw.core.repository_points import current_repository_points
                        from mmw.site.versionref import day
                        now = [p for p in pool.points_of(current_repository_points(pool, repo)).values() if p.held]
                        label = repository_label(repo, cfg)
                        say(f"  ⚠ {label}: no point recorded — {_some(behind)} didn't sync whole; publish and bundle "
                            + (f"stay at {day(max(p.date for p in now))}" if now else "have nothing of it yet")
                            + " until every part does (mmw sync, or mmw retry-failed)")
                        failed.append(label)
                        continue
                try:
                    view, mine = accumulated_refs(pool, repo, mine, successes)
                except Exception as e:  # noqa: BLE001 — report history failure without failing the sync
                    say(f"  ⚠ {repo}: repository points not recorded: {e}")
                    failed.append(repo)
                    continue
                if not mine:
                    continue
                complete = None
                if successes is not None and not provider_scoped(repo):
                    requested = [u for u in (attempted or units) if repository_key(u) == repo
                                 and (attempted is not None or any(o.mirror == u.name for o in outcomes))]
                    complete = {u.suite for u in mine
                                if all(v.name in successes for v in requested if v.suite == u.suite)}
                    if not complete:
                        continue
                try:
                    recorded = record_repository(pool, repo, mine, mirror_dir, stamp, refs=None if view is pool else view, complete_suites=complete, say=say,
                                                 failed=failed)
                    try:
                        _check_signatures(pool, cfg, repo, mine, recorded, mirror_dir, say)
                    except Exception as e:  # noqa: BLE001 — what was synced is still published
                        say(f"  ⚠ {repo}: signatures not checked: {e}")
                    set_current_repository_points(
                        pool, repo, _without_older(pool, cfg, repo, recorded, say), replace=False,
                        whole=recorded_whole(repo, mine, recorded))
                    set_repository_synced(pool, repo, stamp)
                    fresh.update(pid for pid, _, _ in recorded)
                    new = [_say(repo, d, cfg) for _, created, d in recorded if created]
                    if new:
                        say("New repository point(s) — " + ", ".join(new))
                except Exception as e:  # noqa: BLE001 — said, and the next repository goes on
                    say(f"  ⚠ {repo}: repository points not recorded: {e}")
                    failed.append(repo)
    except Exception as e:  # noqa: BLE001 — recording cannot turn a finished sync into a failure
        say(f"  ⚠ repository points not recorded: {e}")
        failed.append("repository points")
    reports = []
    for network in cfg.networks:
        try:
            if not any(m.source in synced_sources for m in network_mirrors(network, cfg, mirror_dir)):
                continue
            report = record_network_points(network, cfg, mirror_dir, after_sync=True, fresh=frozenset(fresh))
        except Exception as e:  # noqa: BLE001 — said, and the sync goes on
            report = PointsReport(network.name, warnings=[f"points not recorded: {e}"])
            failed.append(network.name)
        for w in report.warnings:
            say(f"  ⚠ {network.name}: {w}")
        for note in report.notes:
            say(note)
        if report.new:
            say(f"{network.name}: new point(s) — {', '.join(report.new)}")
        reports.append(report)
    return reports


# ── as of a date ─────────────────────────────────────────────────────────────

AS_OF = "as-of:"          # a published record's target for a date (else 'live' or a snapshot stamp)


def resolve_when(text: str) -> str:
    """A date or stamp (`2026-11-03`, `20261103`, `3nov`, a full stamp) as
    the stamp it means: a bare day is the whole of it (UTC)."""
    from datetime import datetime, timezone
    from mmw.site.versionref import _date_prefix
    dated = _date_prefix(text.strip(), datetime.now(timezone.utc).date())
    if dated is None:
        raise ValueError(f"{text!r} isn't a date or stamp")
    prefix = dated[0]
    if len(prefix) == 8:
        return f"{prefix}T235959Z"
    day_part, time_part = prefix[:8], prefix[9:].rstrip("Z")
    return f"{day_part}T{time_part + '235959'[len(time_part):]}Z"     # the end of what it names


CONVERTING = "Converting history from an older mmw…"


def prepare_history(mirror_dir: Path, say=None) -> bool:
    """Convert every older history in the pool (the upgrade chain,
    `legacy_points.upgrade`) before anything reads it: once, at startup.
    `say` hears `CONVERTING` only when there is something to convert.
    Whether it converted anything. Never creates a pool."""
    from mmw.core.legacy_points import CHAIN_DONE, done
    from mmw.core.pool import database_path
    if not disk_io.ops.exists(database_path(mirror_dir)):
        return False
    with Pool(mirror_dir, read_only=True) as pool:
        if CHAIN_DONE <= done(pool):
            return False
    if say is not None:
        say(CONVERTING)
    with shared_pool_lock(mirror_dir), Pool(mirror_dir):
        pass  # opening it writable runs the chain
    return True


def seeded_note(pool: Pool, network: str, stamp: str) -> str | None:
    """When `stamp` falls before mmw recorded every sync (the snapshots were
    seeded as recordings at the upgrade) and so is read from the snapshot
    before it: what that means. None when the date is recorded as it was,
    or the pool can't say (a read-only pool from before this was kept)."""

    from mmw.site.versionref import day
    try:
        if not pool.recordings_seeded(network):
            return None
        at = pool.recordings_seeded_at(network)
        with pool._read() as c:
            stamps = [r[0] for r in c.execute("SELECT DISTINCT stamp FROM network_recordings "
                                              "WHERE network = ? ORDER BY stamp", (network,))]
    except sqlite3.OperationalError:
        return None
    # Seeded recordings sit at the stamps of the snapshots they came from.
    seeded = {s.stamp for s in pool.snapshots(network)
              if s.complete or pool.snapshot_point_ids(s.id)} & set(stamps)
    if at is None:                       # seeded before the moment was kept: its first sync after
        at = next((s for s in stamps if s not in seeded), None)
    if at is not None and stamp >= at:
        return None
    read_from = max((s for s in seeded if s <= stamp), default=None)
    if read_from is None:
        return None
    since = f"since {day(at)}" if at else "from its first sync after the upgrade"
    return (f"{network} on {day(stamp)} is read from its snapshot of {day(read_from)}: mmw records every "
            f"sync only {since} — what synced in between isn't known")


def moment_problem(pool: Pool, network: str, stamp: str) -> str | None:
    """Why `network`'s recordings can't give it as at `stamp`, said for a
    person: nothing recorded by then, no repository then, or its points no
    longer kept. None when they can."""
    from mmw.site.versionref import day
    held = pool.points_at(network, stamp)
    if not held:
        first = pool.first_recording(network)
        if first is not None and first <= stamp:
            return f"no repository was in {network} on {day(stamp)}"
        return (f"nothing recorded for {network} at or before {day(stamp)}"
                + (f" — the first recording is {day(first)}" if first else
                   " — nothing is recorded until it syncs"))
    ids = [pid for pids in held.values() for pid in pids]
    stubs = [p for p in pool.points_of(ids).values() if not p.held]
    if stubs:
        return (f"{len(stubs)} point(s) {network} had on {day(stamp)} are no longer kept "
                f"(retention dropped their files) — raise the repositories' keep_points "
                "(`mmw keep`) to keep older dates, or publish a later one")
    return None


# ── retention ────────────────────────────────────────────────────────────────

def _cutoff(now: str, days: int) -> str:
    from datetime import datetime, timedelta, timezone
    t = datetime.strptime(now, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) - timedelta(days=days)
    return t.strftime("%Y%m%dT%H%M%SZ")


def history_since(pool: Pool, network: str) -> tuple[dict[str, str], str | None]:
    """Where a bundle's history starts, per repository: the last bundle that
    listed it — a partial bundle moves only its own repositories on. A
    repository no bundle listed yet starts at the network's last bundle
    (None: never bundled). Returns (per repository, that fallback)."""
    bundles = pool.bundles(network)
    return pool.last_sent_by_repo(network), (bundles[0].to_stamp if bundles else None)


def keep_for(rule, track) -> int | str:
    """A repository's setting for one suite: its `keep_suites` entry (by
    suite, codename, the track's last path part or its whole path), else its
    `keep_points`. `rule` is a source with both resolved."""
    names = (track.suite, track.codename, track.name.rsplit("/", 1)[-1] if track.name else None, track.name)
    return next((rule.keep_suites[n] for n in names if n and n in rule.keep_suites), rule.keep_points)


def superseded_at(points_newest_first, now=None) -> dict[int, str]:
    """When each state stopped being current, independently for each track."""
    from mmw.core.publisher.manifest import now_stamp
    now = now or now_stamp()
    newer, ends = {}, {}
    for point in points_newest_first:
        ends[point.id] = newer.get(point.track, now)
        newer[point.track] = point.stamp
    return ends


def orphaned_histories(pool, cfg) -> list[tuple[str, int]]:
    """Removed repositories whose entire held history the prune releases."""
    from mmw.core.repos import source_repository
    configured = {source_repository(s) for s in cfg.sources}
    gone = set(retention_plan(pool, cfg.networks, cfg=cfg))
    by_repo = {}
    for point in pool.repository_points():
        repo = pool.track_of_point(point.id).repo
        by_repo.setdefault(repo, set()).add(point.id)
    return sorted((repo, len(ids)) for repo, ids in by_repo.items()
                  if repo not in configured and ids <= gone)


def unsent_points(pool: Pool, network: NetworkConfig, owned: dict[int, str] | None = None) -> set[int]:
    """The points a `history = true` network observed since its last
    transfer and has not been sent: its next bundle still needs them.
    `owned`: point → repository (every repository point when omitted)."""
    if not network.history:
        return set()
    by_repo, fallback = history_since(pool, network.name)
    if fallback is None:
        return set()
    if owned is None:
        owned = {p.id: pool.track_of_point(p.id).repo for p in pool.repository_points()}
    sent = pool.sent_point_ids(network.name)
    linked = {pid: first for pid, (first, _) in pool.network_point_stamps(network.name).items()
              if pid in owned and pid not in sent}
    # Newer than what its track was sent (a bundle `--until` an earlier date
    # leaves the later points due, though they were seen before it was made).
    newest_sent: dict[int, tuple[str, str]] = {}
    for p in pool.points_of(sorted(sent)).values():
        newest_sent[p.track] = max(newest_sent.get(p.track, ("", "")), (p.date, p.stamp))
    mine = pool.points_of(sorted(linked))
    return {pid for pid, first in linked.items()
            if first > by_repo.get(owned[pid], fallback)
            or (pid in mine and mine[pid].track in newest_sent
                and (mine[pid].date, mine[pid].stamp) > newest_sent[mine[pid].track])}


def retention_plan(pool: Pool, networks: list[NetworkConfig], *, now: str | None = None, cfg: Config) -> list[int]:
    """The held points no configured network keeps any more (none dropped).
    Every track follows a rule: a repository's points (and a network's own
    points of it, `PoolPoint.scoped`) their source's `keep_points` /
    `keep_suites`; a network's own track (`network:NAME`) the global
    `keep_points`. A removed repository or network keeps nothing."""
    from types import SimpleNamespace
    from mmw.core.publisher.manifest import now_stamp
    from mmw.core.repos import source_repository
    from mmw.core.repository_points import current_repository_points
    now = now or now_stamp()
    names = {n.name for n in networks}
    # Every held point any network saw, and every repository point.
    candidates = set(pool.linked_held_points())
    owned, by_repo_track = {}, {}
    for p in pool.repository_points():
        owned[p.id] = pool.track_of_point(p.id).repo
    candidates.update(owned)
    for pid, p in pool.points_of(sorted(candidates)).items():
        if not p.held:
            continue
        track = pool.track_of_point(pid)
        if p.scoped and not pool.point_scopes(pid) & names and not track.repo.startswith("network:"):
            continue                              # only removed networks had it
        by_repo_track.setdefault((track.repo, p.track), []).append(p)
    # A network's own points are current while its latest recording names them.
    theirs = {pid: repo for (repo, _), ps in by_repo_track.items() for p in ps
              if (pid := p.id) not in owned}
    recorded_now = {pid for n in networks for ids in pool.points_at(n.name, "99999999T999999Z").values()
                    for pid in ids if pid in theirs}
    kept: set[int] = set()
    # A history network still needs points observed since its last transfer.
    for n in networks:
        kept |= unsent_points(pool, n, {**owned, **theirs})
    kept |= pool.published_point_ids()
    # Explicit old snapshots remain compatibility roots until migrated.
    kept |= {pid for n in networks for snap in pool.snapshots(n.name) if snap.complete
             for pid in pool.snapshot_point_ids(snap.id)}
    for (repo, _), ps in by_repo_track.items():
        ps.sort(key=lambda p: (p.date, p.stamp, p.id), reverse=True)
        if repo.startswith("network:"):
            if repo.split(":", 1)[1] not in names:
                continue
            rule = SimpleNamespace(keep_points=cfg.settings.keep_points, keep_suites={})
        else:
            source = next((s for s in cfg.sources if source_repository(s) == repo), None)
            if source is None:
                continue
            own = getattr(source, "keep_points", None)
            rule = SimpleNamespace(keep_points=cfg.settings.keep_points if own is None else own,
                                   keep_suites=getattr(source, "keep_suites", {}))
        keep = keep_for(rule, pool.track_of_point(ps[0].id))
        cutoff = _cutoff(now, int(keep[:-1])) if isinstance(keep, str) and keep != "all" else None
        current = set(current_repository_points(pool, repo)) | (recorded_now & {p.id for p in ps})
        ends = superseded_at(ps, now)
        for i, p in enumerate(ps):
            if (i == 0 or p.id in current or keep == "all" or (isinstance(keep, int) and i < keep)
                    or (cutoff is not None and ends[p.id] >= cutoff)):
                kept.add(p.id)
    kept |= set(pool.point_labels())          # a named point is never pruned
    return sorted(candidates - kept)


def apply_retention(pool: Pool, networks: list[NetworkConfig], *, now: str | None = None, cfg: Config) -> int:
    """Stub every point `retention_plan` names; how many."""
    gone = retention_plan(pool, networks, now=now, cfg=cfg)
    for pid in gone:
        pool.stub_point(pid)
    return len(gone)
