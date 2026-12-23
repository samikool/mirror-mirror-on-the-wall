"""A vscodeoffline (LOLINTERNETZ/vscodeoffline) artifacts directory read as a
VS Code tree: extension assets at the gallery CDN paths their original
`assetUri` names, builds where mmw serves them, the malicious list, and the
gallery data built with the code the connected side uses — from the
provider's own description JSON, synthesized here and never served."""
from __future__ import annotations

import copy
import json
import pathlib
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from mmw.core import disk_io
from mmw.site.provider_tree import ProviderTree, link_lines

UNIT = "vscodeoffline"
# What vscodeoffline adds to a marketplace extension object
# (VSCExtensionDefinition) and to an update-API answer (VSCUpdateDefinition).
_EXTENSION_EXTRAS = ("identity", "recommended")
_UPDATE_EXTRAS = ("identity", "platform", "architecture", "buildtype", "quality", "updateurl", "checkedForUpdate")
_BUILD_REQUIRED = ("url", "version", "sha256hash")


class RowsPool:
    """The slice of the connected pool that `catalog_files` and `updates`
    read, over one unit: `rows` (served path → file) and `meta` (the
    provider's private JSON, path → bytes, written to a scratch directory
    so it can be read as files). Use it as a context manager."""

    def __init__(self, unit: str, rows: dict[str, Path], meta: dict[str, bytes]):
        import hashlib
        self.unit = unit
        self._tmp = tempfile.TemporaryDirectory(prefix="mmw-vscodeoffline-")
        self.dir = Path(self._tmp.name)
        self._paths: dict[str, Path] = dict(rows)
        self._sums: dict[str, str] = {}
        disk_io.ops.mkdir(self.dir / "meta")
        for i, (rel, data) in enumerate(sorted(meta.items())):
            path = self.dir / "meta" / f"{i}.json"
            disk_io.ops.write_bytes(path, data)
            self._paths[rel], self._sums[rel] = path, hashlib.sha256(data).hexdigest()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self._tmp.cleanup()

    def _checksum(self, rel: str) -> str:
        if rel not in self._sums:       # a tree file: hashed only when asked for
            self._sums[rel] = disk_io.hash_file(self._paths[rel])
        return self._sums[rel]

    def mirror_files(self, names: list[str], kinds=None, prefix: str = "") -> list[tuple]:
        """(path, file, size, kind, checksum) per row under `prefix`, as Pool's."""
        from mmw.core.pool import KIND_META, KIND_PKG
        if self.unit not in names:
            return []
        out = []
        for rel in sorted(r for r in self._paths if r.startswith(prefix)):
            kind = KIND_META if rel.startswith(".vscode-meta/") else KIND_PKG
            if kinds is None or kind in kinds:
                out.append((rel, str(self._paths[rel]), disk_io.ops.stat(self._paths[rel]).st_size, kind, self._checksum(rel)))
        return out

    def ref_map(self, unit_name: str) -> dict[str, str]:
        """The private JSON's paths and checksums (the tree files are not
        hashed for this: `updates` reads only the former)."""
        return {rel: cs for rel, cs in self._sums.items() if rel.startswith(".vscode-meta/")} \
            if unit_name == self.unit else {}

    def resolve(self, unit_name: str, rel: str) -> Path | None:
        return self._paths.get(rel) if unit_name == self.unit else None


@dataclass
class _Reading:
    root: Path
    files: dict[str, Path] = field(default_factory=dict)
    expected: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    meta: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    linked: set[Path] = field(default_factory=set)
    unfetched: int = 0                    # versions a description lists that are not on disk
    statistics: dict = field(default_factory=dict)
    unfetched_in: set[str] = field(default_factory=set)
    malicious: set[str] = field(default_factory=set)      # what the mirrors' own lists name

    def name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def symlink(self, path: Path) -> bool:
        """Whether `path` is a symlink — never followed: warned about once."""
        if not disk_io.ops.is_symlink(path):
            return False
        if path not in self.linked:
            self.linked.add(path)
            self.warnings.append(f"{self.name(path)}: a symlink — not adopted")
        return True

    def load(self, path: Path):
        """The JSON object in `path`, or None with a warning naming it."""
        try:
            obj = json.loads(disk_io.ops.read_text(path))
        except (OSError, ValueError) as exc:
            self.warnings.append(f"{self.name(path)} is unreadable ({exc}) — skipped; "
                                 "re-run vscodeoffline's sync to rewrite it")
            return None
        if not isinstance(obj, dict):
            self.warnings.append(f"{self.name(path)} is not a JSON object — skipped")
            return None
        return obj


def _segment(value) -> bool:
    """One safe path component: a non-empty string with no separator that
    is not `.` or `..`."""
    return isinstance(value, str) and value not in ("", ".", "..") \
        and not any(c in value for c in ("/", "\\", "\0"))


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True).encode()


def _version_files(r: _Reading, d: Path, v) -> tuple[Path, list[tuple[str, str]]] | None:
    """(asset directory, [(served path, assetType)]) of one version entry, or
    None with a warning when any name in it would leave the tree or its host."""
    from mmw.providers.vscode.provider import asset_repo_path
    ver = v.get("version") if isinstance(v, dict) else None
    platform = v.get("targetPlatform") if isinstance(v, dict) else None
    files = v.get("files") if isinstance(v, dict) else None
    why = None
    if not _segment(ver):
        why = f"its version {ver!r} is not a plain name"
    elif "targetPlatform" in v and not _segment(platform):
        why = f"its targetPlatform {platform!r} is not a plain name"
    elif not isinstance(files, list) or not files:
        why = "it lists no files"
    else:
        mapped = []
        for f in files:
            asset = f.get("assetType") if isinstance(f, dict) else None
            # The file's own source where it names one, as the connected side
            # stores it; else where the gallery serves it from, assetUri/assetType.
            url = f.get("source") if isinstance(f, dict) and f.get("source") else f"{v.get('assetUri')}/{asset}"
            served = asset_repo_path(url) if _segment(asset) and isinstance(url, str) else None
            if served is None:
                why = f"its asset {asset!r} at {url!r} has no safe served path"
                break
            mapped.append((served, asset))
    if why:
        r.warnings.append(f"{r.name(d)}: skipped a version entry — {why}")
        return None
    where = d / ver / platform if "targetPlatform" in v else d / ver
    return where, mapped


def _read_extension(r: _Reading, d: Path, statistics: dict) -> None:
    from mmw.providers.vscode import marketplace as mp
    from mmw.providers.vscode.publish import _version_key
    subs = sorted(p for p in disk_io.ops.iterdir(d) if disk_io.ops.is_dir(p) and not r.symlink(p))
    sources = [d / "latest.json"] if disk_io.ops.is_file(d / "latest.json") and not r.symlink(d / "latest.json") else []
    sources += sorted((p / "extension.json" for p in subs
                       if disk_io.ops.is_file(p / "extension.json") and not r.symlink(p / "extension.json")),
                      key=lambda p: _version_key({"version": p.parent.name}), reverse=True)
    objects = []
    for src in sources:
        obj = r.load(src)
        if obj is None:
            continue
        try:
            ident = mp.ext_id(obj)
            if not isinstance(obj.get("versions"), list):
                raise TypeError("no versions list")
        except (KeyError, TypeError, AttributeError) as exc:
            r.warnings.append(f"{r.name(src)} is not a marketplace extension object ({exc}) — skipped")
            continue
        if not _segment(ident):
            r.warnings.append(f"{r.name(src)}: extension id {ident!r} is not a plain name — skipped")
            continue
        if objects and ident != objects[0][0]:
            r.warnings.append(f"{r.name(src)} describes {ident}, not {objects[0][0]} — skipped")
            continue
        objects.append((ident, obj))
    if not objects:
        if sources:
            r.warnings.append(f"{r.name(d)}: no readable description — not adopted")
        return
    ident, top = objects[0]
    if ident in r.malicious:            # fetched before it was listed
        r.warnings.append(f"{ident}: this mirror's own list calls it malicious — not adopted")
        return
    kept: dict[tuple, dict] = {}
    named: set[str] = set()             # version folders some description names
    tried: set[tuple] = set()
    for _ident, obj in objects:
        for v in obj["versions"]:
            key = (v.get("version"), v.get("targetPlatform")) if isinstance(v, dict) else None
            if key is None or key in tried:
                continue
            found = _version_files(r, d, v)
            if found is None:
                continue
            tried.add(key)
            where, mapped = found
            if r.symlink(d / key[0]) or r.symlink(where):
                continue
            if not disk_io.ops.is_dir(where):       # listed upstream, never downloaded: counted, said once
                r.unfetched += 1
                r.unfetched_in.add(ident)
                continue
            named.add(key[0])
            # A version lacking an asset is left out whole: its catalog entry
            # would offer what clients can't fetch.
            lacking = [asset for _served, asset in mapped
                       if r.symlink(where / asset) or not disk_io.ops.is_file(where / asset)]
            if lacking:
                on = f" ({key[1]})" if "targetPlatform" in v else ""
                r.warnings.append(f"{ident}@{key[0]}{on}: missing {', '.join(lacking)} — this version not adopted")
                continue
            kept[key] = v
            for served, asset in mapped:
                r.files[served] = where / asset
    for sub in (p for p in subs if p.name not in named):
        r.warnings.append(f"{r.name(sub)}: no description names this version — not adopted")
    if not kept:
        return
    stored = {k: val for k, val in copy.deepcopy(top).items() if k not in _EXTENSION_EXTRAS}
    if "statistics" in stored:
        statistics[ident] = stored.pop("statistics")
    by_platform: dict[str, list[dict]] = {}
    for v in kept.values():
        platform = v.get("targetPlatform")
        by_platform.setdefault("universal" if platform in (None, "universal") else platform, []).append(v)
    for platform, versions in by_platform.items():
        key = f".vscode-meta/extensions/{platform}/{ident}.json"
        if key in r.meta:               # the same extension in another mirror read with this one: both's versions
            have = json.loads(r.meta[key])
            seen = {(v.get("version"), v.get("targetPlatform")) for v in have["versions"]}
            versions = have["versions"] + [v for v in versions
                                           if (v.get("version"), v.get("targetPlatform")) not in seen]
            stored = {k: v for k, v in have.items() if k != "versions"}
        r.meta[key] = _json_bytes({**stored, "versions": versions})


def _read_extensions(r: _Reading, ext_dir: Path) -> None:
    from mmw.providers.vscode.publish import STATISTICS
    r.unfetched, r.unfetched_in = 0, set()
    for d in sorted(p for p in disk_io.ops.iterdir(ext_dir) if disk_io.ops.is_dir(p) and not r.symlink(p)):
        _read_extension(r, d, r.statistics)
    if r.unfetched:
        n, m = r.unfetched, len(r.unfetched_in)
        r.warnings.append(f"{n} version{'s' if n != 1 else ''} their descriptions list "
                          f"{'are' if n != 1 else 'is'} not on disk ({m} extension{'s' if m != 1 else ''}) — "
                          "vscodeoffline downloads only some; those are not adopted")
    r.meta[f"{STATISTICS}universal.json"] = _json_bytes(r.statistics)


def _installer_name(url: str, name) -> str | None:
    """`vscode-<name><suffix>`, as VSCUpdateDefinition.download_update names it."""
    suffix = pathlib.Path(url).suffix
    if ".gz" in suffix:
        suffix = "".join(pathlib.Path(url).suffixes)
    filename = f"vscode-{name}{suffix}"
    return filename if name is not None and _segment(filename) else None


def _read_installers(r: _Reading, inst_dir: Path) -> None:
    from mmw.providers.vscode.provider import asset_repo_path
    from mmw.providers.vscode.updates import meta_path
    for q in sorted(p for d in disk_io.ops.iterdir(inst_dir) if disk_io.ops.is_dir(d) and not r.symlink(d)
                    for p in disk_io.ops.iterdir(d) if disk_io.ops.is_dir(p) and not r.symlink(p)):
        ident, quality = q.parent.name, q.name
        builds = []
        for src in [q / "latest.json", *sorted(p for p in disk_io.ops.glob(q, "*.json") if p.name != "latest.json")]:
            if not disk_io.ops.is_file(src) or r.symlink(src):
                continue
            raw = r.load(src)
            if raw is None:
                continue
            b = {k: v for k, v in raw.items() if k not in _UPDATE_EXTRAS}
            b["url"] = raw.get("url") or raw.get("updateurl")
            if b.get("supportsFastUpdate") is None:
                b.pop("supportsFastUpdate", None)
            lacking = [k for k in _BUILD_REQUIRED if not b.get(k)]
            served = asset_repo_path(b["url"]) if isinstance(b["url"], str) else None
            filename = _installer_name(b["url"], b.get("name")) if served else None
            if lacking or not _segment(b["version"]) or served is None or filename is None:
                why = (f"it lacks {', '.join(lacking)}" if lacking else
                       f"its version {b['version']!r} is not a plain name" if not _segment(b["version"]) else
                       f"its url {b['url']!r} has no safe served path" if served is None else
                       f"its file name for {b.get('name')!r} is not a plain name")
                r.warnings.append(f"{r.name(src)}: skipped — {why}")
                continue
            builds.append((src, b, served, filename))
        # latest.json first, then newest first: a file name two builds share
        # (insider builds keep one name) holds the newer build's bytes.
        builds.sort(key=lambda e: (e[0].name != "latest.json", -_timestamp(e[1])))
        seen: set[str] = set()
        claimed: dict[str, str] = {}
        for src, b, served, filename in builds:
            if b["version"] in seen:
                continue
            if claimed.get(filename, b["version"]) != b["version"]:
                r.warnings.append(f"{r.name(src)}: skipped — {filename} now holds build {claimed[filename]}, "
                                  "which overwrote this one")
                continue
            if not r.symlink(q / filename) and disk_io.ops.is_file(q / filename):
                r.files[served] = q / filename
            elif src.name == "latest.json":
                r.missing.append(served)
            else:
                r.warnings.append(f"{r.name(src)}: skipped — {filename} is not beside it")
                continue
            seen.add(b["version"])
            claimed[filename] = b["version"]
            r.expected[served] = b["sha256hash"]
            r.meta[meta_path(ident, quality, b["version"])] = _json_bytes(b)


def _timestamp(build: dict) -> float:
    try:
        return float(build.get("timestamp") or 0)
    except (TypeError, ValueError):
        return 0.0


def _stamp(r: _Reading) -> str:
    updated = r.root / "updated.json"
    if disk_io.ops.is_file(updated):
        obj = r.load(updated)
        try:
            text = str((obj or {})["updated"])        # Python 3.10 reads no trailing Z
            when = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        except (KeyError, ValueError) as exc:
            r.warnings.append(f"updated.json has no readable time ({exc}) — dated by the newest file")
        else:
            when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)
            return when.strftime("%Y%m%dT%H%M%SZ")
    mtime = max((disk_io.ops.stat(p).st_mtime for p in r.files.values()), default=disk_io.ops.stat(r.root).st_mtime)
    return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _gallery(r: _Reading, lacking=frozenset()) -> dict[str, bytes]:
    """`vscode-gallery/…` as VscodeProvider._gallery makes it, from the
    synthesized descriptions. `lacking`: served paths of builds not to offer."""
    from types import SimpleNamespace

    from mmw.providers.vscode import image as gallery_image
    from mmw.providers.vscode import publish as vpub
    from mmw.resources import gallery_script_bytes
    units = [SimpleNamespace(name=UNIT, dims={"kind": "extensions"}),
             SimpleNamespace(name=UNIT, dims={"kind": "server"})]
    from mmw.providers.vscode.provider import asset_repo_path
    meta = {rel: raw for rel, raw in r.meta.items() if not (
        lacking and rel.startswith(".vscode-meta/update/") and asset_repo_path(json.loads(raw)["url"]) in lacking)}
    with RowsPool(UNIT, r.files, meta) as pool:
        updates = vpub.updates(pool, units)
        catalog_json, hosts = vpub.catalog_files(pool, units, pool.dir / "cache", recheck=True)
    d = vpub.GALLERY_DIR
    network = SimpleNamespace(name="this site", nginx=True)
    return {
        f"{d}/catalog.json": catalog_json,
        f"{d}/updates.json": json.dumps(updates, sort_keys=True).encode(),
        f"{d}/gallery.py": gallery_script_bytes(),
        f"{d}/VSCODE.md": vpub.vscode_md(network, gallery_image.TAR_NAME, updates, hosts=hosts),
    }


def _artifacts(path: Path) -> Path | None:
    for root in (path, path / "artifacts"):
        ext, inst = root / "extensions", root / "installers"
        if (disk_io.ops.is_dir(ext) and (any(disk_io.ops.glob(ext, "*/latest.json"))
                                     or any(disk_io.ops.glob(ext, "*/*/extension.json")))) \
                or (disk_io.ops.is_dir(inst) and any(disk_io.ops.glob(inst, "*/*/latest.json"))):
            return root
    return None


def find_vscodeoffline(path: Path) -> ProviderTree | None:
    """The vscodeoffline artifacts directory at `path` (or its parent), or
    None when the tree is not one. Every extension version and build on disk
    comes in; anything unreadable or unsafe is skipped with a warning."""
    path = Path(path)
    root = _artifacts(path)
    return None if root is None else _tree(path, [(path, root)])


def find_vscodeoffline_many(paths: list[Path], folder: Path) -> ProviderTree:
    """Several vscodeoffline mirrors (under `folder`) read as one VS Code
    tree: one point and one gallery for all — never one point each, of which
    the timeline would serve only the newest."""
    return _tree(Path(folder), [(Path(p), _artifacts(Path(p))) for p in paths])


def _short(part: Path, folder: Path) -> str:
    try:
        return part.relative_to(folder).as_posix()
    except ValueError:
        return str(part)


def _tree(path: Path, mirrors) -> ProviderTree:
    from mmw.providers.vscode.provider import MALICIOUS_URL, _malicious_ids, asset_repo_path
    r = _Reading(mirrors[0][1])
    stamps = []
    for _part, root in mirrors:         # every list first: one mirror's names what another still has
        listed = root / "malicious.json"
        if disk_io.ops.is_file(listed) and not disk_io.ops.is_symlink(listed):
            try:
                r.malicious |= _malicious_ids(disk_io.ops.read_bytes(listed))
            except (OSError, ValueError) as exc:
                r.warnings.append(f"{listed}: unreadable ({exc}) — nothing kept out by it")
    for part, root in mirrors:
        r.root = root
        before = len(r.warnings)
        r.warnings += link_lines(part, [root] if root != part else [])
        r.warnings += link_lines(root, [root / "extensions", root / "installers"])
        if disk_io.ops.is_dir(root / "extensions"):
            _read_extensions(r, root / "extensions")
        if disk_io.ops.is_dir(root / "installers"):
            _read_installers(r, root / "installers")
        if disk_io.ops.is_file(root / "malicious.json") and not r.symlink(root / "malicious.json"):
            r.files.setdefault(asset_repo_path(MALICIOUS_URL), root / "malicious.json")
        stamps.append(_stamp(r))
        if len(mirrors) > 1:            # say which mirror each warning is about
            r.warnings[before:] = [f"{_short(root, path)}: {w}" for w in r.warnings[before:]]
    many = len(mirrors) > 1
    return ProviderTree(repo="vscode", source="vscodeoffline", path=mirrors[0][1] if not many else path,
                        stamp=max(stamps), files=r.files, expected=r.expected, generated=_gallery(r),
                        missing=sorted(set(r.missing) - set(r.files)), warnings=r.warnings,
                        without=lambda lacking: _gallery(r, lacking),
                        parts=[root for _p, root in mirrors] if many else [],
                        data_parts=[root for _p, root in mirrors] if many else [])
