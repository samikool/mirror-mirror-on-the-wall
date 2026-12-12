"""The PyPI site layer: wheels and sdists a far side adds to the PyPI
repository it serves (a wheelhouse, or files brought over by hand).

Like the APT layer (`mmw.site.layers`), it never touches a stored point:
the overlay adds the dropped files at PyPI's own paths and replaces only
the shards whose projects they join, so `version ⊕ overlay` renders with
the stock renderer and every switch — a bundle, hold, roll back or
forward — carries the drops.
"""
import gzip
import hashlib
import json
import re
import tarfile
import zipfile
from dataclasses import dataclass
from email.parser import BytesHeaderParser
from pathlib import Path

from packaging.utils import (InvalidSdistFilename, InvalidWheelFilename, canonicalize_name,
                             parse_sdist_filename, parse_wheel_filename)

from mmw.core import disk_io
from mmw.providers.pypi import simple
from mmw.providers.pypi.records import Record
from mmw.site.layers import OverlayResult, StoreBlobs, site_layer_dir

DIST_SUFFIXES = (".whl", ".tar.gz", ".zip")
PYPI_LAYER_FORMAT = 1
_CHUNK = 1 << 20
_WHEEL_METADATA = re.compile(r"[^/]+\.dist-info/METADATA")
_SDIST_PKG_INFO = re.compile(r"[^/]+/PKG-INFO")


@dataclass(frozen=True)
class DroppedDist:
    path: Path
    record: Record
    metadata: bytes | None       # a wheel's METADATA, served beside it as `.metadata`
    served: str


def is_dist(name: str) -> bool:
    return name.endswith(DIST_SUFFIXES)


def pythonhosted_path(blake2b_hex: str, filename: str) -> str:
    """Where PyPI itself serves a file: lockfiles and hashes keep working,
    and the same file synced later is the same path, stored once."""
    h = blake2b_hex
    return f"files.pythonhosted.org/packages/{h[:2]}/{h[2:4]}/{h[4:]}/{filename}"


def _requires_python(raw: bytes | None) -> str | None:
    if not raw:
        return None
    value = BytesHeaderParser().parsebytes(raw).get("Requires-Python")
    return str(value).strip() or None if value else None


def _member(names, pattern) -> str | None:
    return next((n for n in sorted(names) if pattern.fullmatch(n)), None)


def _inner(path: Path, filename: str) -> bytes | None:
    """A wheel's METADATA, or an sdist's PKG-INFO; None when it has none.
    ValueError: the archive cannot be read."""
    try:
        if filename.endswith(".tar.gz"):
            with tarfile.open(path, "r:gz") as t:
                name = _member(t.getnames(), _SDIST_PKG_INFO)
                fh = t.extractfile(name) if name else None
                return fh.read() if fh else None
        with zipfile.ZipFile(path) as z:
            name = _member(z.namelist(), _WHEEL_METADATA if filename.endswith(".whl") else _SDIST_PKG_INFO)
            return z.read(name) if name else None
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile) as e:
        raise ValueError(f"not a readable archive ({e})") from None


def scan_dist(path: Path) -> DroppedDist:
    """ValueError: not a wheel or sdist, by name or by contents."""
    path = Path(path)
    filename = path.name
    try:
        if filename.endswith(".whl"):
            name, version = parse_wheel_filename(filename)[:2]
        elif is_dist(filename):
            name, version = parse_sdist_filename(filename)
        else:
            raise ValueError("not a wheel or sdist")
    except (InvalidWheelFilename, InvalidSdistFilename) as e:
        raise ValueError(str(e)) from None
    sha, b2, size = hashlib.sha256(), hashlib.blake2b(digest_size=32), 0
    with disk_io.ops.open_rb(path) as fh:
        while chunk := fh.read(_CHUNK):
            sha.update(chunk)
            b2.update(chunk)
            size += len(chunk)
    inner = _inner(path, filename)
    metadata = inner if filename.endswith(".whl") else None
    served = pythonhosted_path(b2.hexdigest(), filename)
    record = Record(project=canonicalize_name(name), version=str(version), filename=filename,
                    url=f"https://{served}", sha256=sha.hexdigest(), size=size,
                    requires_python=_requires_python(inner), yanked=False,
                    metadata_sha256=hashlib.sha256(metadata).hexdigest() if metadata else None,
                    upload_time=None)
    return DroppedDist(path, record, metadata, served)


def _candidates(paths) -> tuple[list[Path], list[str]]:
    found, warnings = [], []
    for p in map(Path, paths):
        if disk_io.ops.is_dir(p):
            found += sorted(f for f in disk_io.ops.rglob(p, "*") if disk_io.ops.is_file(f))
        elif disk_io.ops.is_file(p):
            found.append(p)
        else:
            warnings.append(f"{p}: no such file or folder — skipped")
    return found, warnings


def collect_dists(paths) -> tuple[list[Path], list[str]]:
    """The wheels and sdists among `paths` (folders searched all the way
    down); one warning for each other file, or dist that cannot be read."""
    found, warnings = _candidates(paths)
    dists = []
    for f in found:
        try:
            scan_dist(f)
        except ValueError as e:
            warnings.append(f"{f}: {e} — skipped")
            continue
        dists.append(f)
    return dists, warnings


def layer_dists(home: Path, repo: str) -> list[Path]:
    folder = site_layer_dir(Path(home), repo)
    if not disk_io.ops.is_dir(folder):
        return []
    return sorted(f for f in disk_io.ops.rglob(folder, "*") if disk_io.ops.is_file(f) and is_dist(f.name))


def _records_of(entry: dict) -> tuple[list[Record], set[str]]:
    recs = [Record(project=entry["name"], version=f["version"], filename=f["filename"], url=f["url"],
                   sha256=f["sha256"], size=f["size"], requires_python=f.get("requires_python"),
                   yanked=f.get("yanked", False), metadata_sha256=f.get("metadata"),
                   upload_time=f.get("upload_time")) for f in entry.get("files", [])]
    return recs, {f["filename"] for f in entry.get("files", []) if f.get("metadata")}


def build_pypi_overlay(home: Path, db, store, repo: str, version_id: int) -> OverlayResult:
    """The overlay serving `version_id` of `repo` with the site's dists."""
    result = OverlayResult()
    state = db.repo_state(repo)
    label = state.label if state else repo
    dists: list[DroppedDist] = []
    seen: set[str] = set()
    for path in layer_dists(home, repo):
        try:
            d = scan_dist(path)
        except ValueError as e:
            result.warnings.append(f"{label}: {path.name}: {e} — skipped")
            continue
        if d.record.sha256 not in seen:                 # the same file twice is one file
            seen.add(d.record.sha256)
            dists.append(d)
    if not dists:
        return result
    version = db.version_by_id(version_id)
    files = db.version_files(version_id)

    shards: dict[str, dict] = {}                         # shard path → its projects, as served
    for d in dists:
        key = f"{simple.SHARD_DIR}/{simple.shard_key(d.record.project)}.json.gz"
        if key not in shards:
            cs = files.get(key)
            raw = disk_io.ops.read_bytes(store.path(cs)) if cs else None
            shards[key] = json.loads(gzip.decompress(raw))["projects"] if raw else {}

    projects: dict[str, tuple[list[Record], set[str]]] = {}
    served: list[DroppedDist] = []
    for d in dists:
        key = f"{simple.SHARD_DIR}/{simple.shard_key(d.record.project)}.json.gz"
        name = d.record.project
        if name not in projects:
            projects[name] = _records_of(shards[key].get(name, {"name": name}))
        recs, metadata = projects[name]
        same_name = next((r for r in recs if r.filename == d.record.filename), None)
        if same_name is not None and same_name.sha256 == d.record.sha256:
            result.warnings.append(f"{label}: {d.record.filename} is already served — nothing to add")
            continue
        served.append(d)
        if same_name is not None:
            result.warnings.append(
                f"{label}: {d.record.filename} differs from the file of that name already served — "
                "that one stays on the project's page; yours is stored but not listed")
            continue
        recs.append(d.record)
        if d.metadata is not None:
            metadata.add(d.record.filename)

    digest = hashlib.sha256(json.dumps({
        "format": PYPI_LAYER_FORMAT, "version": version.digest,
        "dists": sorted((d.record.filename, d.record.sha256) for d in dists),
    }, sort_keys=True).encode()).hexdigest()
    if db.has_overlay(repo, version_id, digest) and all(
            not cs or store.has(cs) for cs in db.overlay_files(repo, version_id, digest).values()):
        result.digest = digest
        return result

    blobs = StoreBlobs(store)
    overlay = []
    for d in served:
        with disk_io.ops.open_rb(d.path) as fh:          # copied, never moved
            store.add_stream(fh, expect=d.record.sha256)
        overlay.append((d.served, d.record.sha256, d.record.size))
        if d.metadata is not None:
            cs = hashlib.sha256(d.metadata).hexdigest()
            blobs.add_bytes(d.metadata, cs, d.record.filename + ".metadata")
            overlay.append((d.served + ".metadata", cs, len(d.metadata)))
    for key, current in shards.items():
        entries = dict(current)
        for name, (recs, metadata) in projects.items():
            if f"{simple.SHARD_DIR}/{simple.shard_key(name)}.json.gz" == key and recs:
                entries[name] = simple.entry_of(name, recs, metadata)
        for path, body in simple.shards(list(entries.values())).items():
            cs = hashlib.sha256(body).hexdigest()
            blobs.add_bytes(body, cs, Path(path).name)
            overlay.append((path, cs, len(body)))
    db.put_overlay(repo, version_id, digest, overlay)
    result.digest = digest
    return result


# Dated before anything: the point a wheelhouse creates the repository with
# holds no files, so the first real point (a bundle's, an adopt's) of any date
# outranks it, and the timeline serves that one with the drops on top.
EMPTY_POINT_STAMP = "19700101T000000Z"


def _create(home: Path) -> None:
    from mmw.site.provider_tree import ProviderTree, adopt_provider_tree
    adopt_provider_tree(home, ProviderTree(
        repo="pypi", source="mmw", path=Path(home), stamp=EMPTY_POINT_STAMP, files={}, expected={},
        generated=simple.point_pages(set(), {}), missing=[], warnings=[]))


def add_pypi_packages(home: Path, paths) -> list[str]:
    """Copy the wheels and sdists among `paths` into the site's PyPI layer
    and serve them — creating the PyPI repository when the site has none.
    Lines to tell: what was added, skipped or already there."""
    from mmw.site.db import SiteDB
    from mmw.site.ops import _render, _reserve, _session
    home = Path(home)
    dists, lines = collect_dists(paths)
    if not dists:
        return [*lines, "no wheels or sdists to add"]
    with SiteDB(home) as db:
        created = db.repo_state("pypi") is None
    if created:
        _create(home)
        lines.insert(0, "created the PyPI mirror")
    folder = site_layer_dir(home, "pypi")
    with _session(home) as (db, roots):
        disk_io.ops.mkdir(folder, parents=True, exist_ok=True)
        have = {p.name: p for p in layer_dists(home, "pypi")}
        for d in dists:
            there = have.get(d.name)
            if there is not None:
                if disk_io.ops.read_bytes(there) == disk_io.ops.read_bytes(d):
                    lines.append(f"already there: {d.name}")
                else:
                    lines.append(f"{d.name}: a different file of that name is already added — "
                                 "remove it first (mmw site packages remove) to replace it")
                continue
            disk_io.ops.copy_file(d, folder / d.name)        # copied, never moved: the folder is the user's
            have[d.name] = folder / d.name
            lines.append(f"added {d.name}")
        switched = _reserve(db, roots, "pypi", again=True)
        lines += list(switched.warnings)
        if switched.held:
            lines.append(f"held: {switched.held}")
        _render(roots, db)
    return lines
