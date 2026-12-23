"""A bandersnatch mirror (`web/simple`, `web/packages`, optional `web/json`)
read as a PyPI tree: files keyed by the paths mmw serves them at, what the
index promises for each, and the pages mmw derives."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag, urlsplit

from mmw.core import disk_io
from mmw.site.provider_tree import ProviderTree, link_lines

HASH_INDEX_MESSAGE = ("bandersnatch hash-index trees aren't recognised — re-run bandersnatch without "
                      "hash-index, or serve web/simple through its rewrite rules")
_HOST = "files.pythonhosted.org"
_INDEX_NAMES = ("index.html", "index.v1_json")


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.anchors: list[dict[str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.anchors.append(dict(attrs))


def _stamp(root: Path, packages: Path) -> str:
    status = root / "status"
    if disk_io.ops.is_file(status):
        mtime = disk_io.ops.stat(status).st_mtime
    else:
        mtime = max((disk_io.ops.lstat(Path(dp, f)).st_mtime for dp, _d, fs in disk_io.ops.walk(packages) for f in fs),
                    default=disk_io.ops.stat(root).st_mtime)
    return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _is_hash_index(simple: Path) -> bool:
    """A one-letter directory with no index of its own that holds project
    directories: bandersnatch's hash-index layout."""
    for letter in disk_io.ops.iterdir(simple):
        if disk_io.ops.is_dir(letter) and len(letter.name) == 1 \
                and not any(disk_io.ops.exists(letter / n) for n in _INDEX_NAMES):
            if any(disk_io.ops.is_dir(c) and any(disk_io.ops.exists(c / n) for n in _INDEX_NAMES)
                   for c in disk_io.ops.iterdir(letter)):
                return True
    return False


def _packages_rest(url: str) -> str | None:
    """`ab/cd/…/file` for a url or relative href naming a file under packages/."""
    path = unquote(urlsplit(urldefrag(url)[0]).path)
    marker = "/packages/" if "/packages/" in path else ("packages/" if path.startswith("packages/") else None)
    if not marker:
        return None
    rest = path.split(marker, 1)[1]
    if any(seg in ("", ".", "..") for seg in rest.split("/")):
        raise ValueError(rest)
    return rest


def _json_api_by_name(raw: dict) -> dict[str, dict]:
    """filename → what the JSON API page says of it, from its `releases`
    only (`urls` repeats the latest release): used to enrich the files the
    served index lists, never to add one."""
    out: dict[str, dict] = {}
    for f in (f for fs in (raw.get("releases") or {}).values() for f in fs):
        yank = f.get("yanked")
        out[f.get("filename", "")] = {
            "size": f.get("size"), "requires_python": f.get("requires_python"),
            "yanked": (f.get("yanked_reason") or True) if yank else False,
            "upload_time": f.get("upload_time_iso_8601")}
    return out


def _entries_v1_json(raw: dict) -> list[dict]:
    out = []
    for f in raw.get("files") or []:
        yank = f.get("yanked", False)
        meta = f.get("core-metadata", f.get("dist-info-metadata"))
        out.append({"filename": f.get("filename"), "url": f.get("url", ""),
                    "sha256": (f.get("hashes") or {}).get("sha256"), "size": f.get("size"),
                    "requires_python": f.get("requires-python"), "yanked": yank if yank else False,
                    "upload_time": f.get("upload-time"),
                    "metadata": (meta.get("sha256") if isinstance(meta, dict) else None)})
    return out


def _entries_html(text: str) -> list[dict]:
    parser = _Anchors()
    parser.feed(text)
    out = []
    for a in parser.anchors:
        href = a.get("href") or ""
        url, _, frag = href.partition("#")
        if not url or url.endswith("/"):
            continue                         # navigation ("../", "/simple/", "#top"), not a file
        sha = frag.removeprefix("sha256=") if frag.startswith("sha256=") else None
        yank = a.get("data-yanked")
        meta = a.get("data-core-metadata", a.get("data-dist-info-metadata"))
        out.append({"filename": unquote(url.rsplit("/", 1)[-1]), "url": url, "sha256": sha, "size": None,
                    "requires_python": a.get("data-requires-python"),
                    "yanked": False if yank is None else (yank or True),
                    "upload_time": None,
                    "metadata": meta[len("sha256="):] if meta and meta.startswith("sha256=") else None})
    return out


def _served_entries(web: Path, directory: Path, warnings: list[str]) -> list[dict]:
    """The files the project's served index lists: index.v1_json, else index.html."""
    v1 = directory / "index.v1_json"
    html = directory / "index.html"
    if disk_io.ops.is_file(v1):
        try:
            return _entries_v1_json(json.loads(disk_io.ops.read_text(v1)))
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            warnings.append(f"{directory.name}: {v1.relative_to(web.parent)} is unreadable ({exc}); "
                            f"fell back to {'index.html' if disk_io.ops.is_file(html) else 'nothing'}")
    if disk_io.ops.is_file(html):
        return _entries_html(disk_io.ops.read_text(html, errors="replace"))
    return []


def _project_entries(web: Path, directory: Path, warnings: list[str]) -> list[dict]:
    """What bandersnatch serves for the project, each file enriched from
    web/json (size, requires-python, yanked reason, upload time) where the
    served index doesn't say. A file only web/json names (one bandersnatch's
    release-file filters left out) is not one of the project's files."""
    entries = _served_entries(web, directory, warnings)
    api = web / "json" / directory.name
    if not entries or not disk_io.ops.is_file(api) or disk_io.ops.is_symlink(api):
        return entries
    try:
        extra = _json_api_by_name(json.loads(disk_io.ops.read_text(api)))
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        warnings.append(f"{directory.name}: {api.relative_to(web.parent)} is unreadable ({exc}); "
                        "fell back to the served index alone")
        return entries
    for e in entries:
        more = extra.get(e["filename"])
        if more is None:
            continue
        for k in ("size", "requires_python", "upload_time"):
            if e[k] is None:
                e[k] = more[k]
        if e["yanked"] is True and isinstance(more["yanked"], str):     # yanked by the index: its reason
            e["yanked"] = more["yanked"]
    return entries


def _version(filename: str) -> str | None:
    from packaging.utils import InvalidSdistFilename, InvalidWheelFilename, parse_sdist_filename, parse_wheel_filename
    try:
        if filename.endswith(".whl"):
            return str(parse_wheel_filename(filename)[1])
        return str(parse_sdist_filename(filename)[1])
    except (InvalidWheelFilename, InvalidSdistFilename, ValueError):
        return None


def _layout(path: Path) -> tuple[Path, Path] | None:
    """(web, root) of the bandersnatch mirror at `path`, or None. A
    hash-index layout raises ValueError."""
    path = Path(path)
    web, root = (path / "web", path) if disk_io.ops.is_dir(path / "web") else (path, path.parent)
    if not (disk_io.ops.is_dir(web / "simple") and disk_io.ops.is_dir(web / "packages")):
        return None
    if _is_hash_index(web / "simple"):
        raise ValueError(HASH_INDEX_MESSAGE)
    return web, root


@dataclass
class _Read:
    files: dict = field(default_factory=dict)
    recs: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def find_bandersnatch(path: Path) -> ProviderTree | None:
    """The bandersnatch mirror at `path` (its root, or the `web` directory),
    or None when the tree is not one. A hash-index layout raises ValueError."""
    found = _layout(path)
    if found is None:
        return None
    return _tree(Path(path), [(Path(path), *found)])


def find_bandersnatch_many(paths: list[Path], folder: Path) -> ProviderTree:
    """Several bandersnatch mirrors (under `folder`) read as one PyPI tree:
    one point serving all their files — never one point each, of which the
    timeline would serve only the newest."""
    return _tree(Path(folder), [(Path(p), *_layout(p)) for p in paths])


def _short(part: Path, folder: Path) -> str:
    try:
        return part.relative_to(folder).as_posix()
    except ValueError:
        return str(part)


def _tree(path: Path, mirrors) -> ProviderTree:
    from mmw.providers.pypi.simple import point_pages
    acc = _Read()
    stamps, datas = [], []
    for part, web, root in mirrors:
        before = len(acc.warnings)
        _read_mirror(web, root, acc)
        if len(mirrors) > 1:            # say which mirror each warning is about
            acc.warnings[before:] = [f"{_short(part, path)}: {w}" for w in acc.warnings[before:]]
        stamps.append(_stamp(root, web / "packages"))
        datas.append(web)
    published = set(acc.files) | set(acc.missing)
    return ProviderTree(repo="pypi", source="bandersnatch", path=path, stamp=max(stamps),
                        files=acc.files, expected=acc.expected, generated=point_pages(published, acc.recs),
                        missing=sorted(set(acc.missing) - set(acc.files)), warnings=acc.warnings,
                        without=lambda lacking: point_pages(published - lacking, acc.recs),
                        data=datas[0] if len(datas) == 1 else None,
                        parts=[m[0] for m in mirrors] if len(mirrors) > 1 else [],
                        data_parts=datas if len(datas) > 1 else [])


def _read_mirror(web: Path, root: Path, acc: _Read) -> None:
    import hashlib

    from packaging.utils import canonicalize_name

    from mmw.providers.pypi.records import Record
    simple, packages = web / "simple", web / "packages"
    files: dict[str, Path] = {}
    warnings: list[str] = link_lines(root, [web])
    warnings += link_lines(root, [web / "json", packages, simple])
    for dp, dirs, names in disk_io.ops.walk(packages):
        here = Path(dp)
        for name in sorted(n for n in dirs if disk_io.ops.is_symlink(here / n)):
            warnings.append(f"{(here / name).relative_to(root).as_posix()}: a symlink — not adopted")
        dirs[:] = [n for n in dirs if not disk_io.ops.is_symlink(here / n)]
        for name in names:
            f = here / name
            if disk_io.ops.is_symlink(f):
                warnings.append(f"{f.relative_to(root).as_posix()}: a symlink — not adopted")
            elif disk_io.ops.is_file(f):
                files[f"{_HOST}/packages/{f.relative_to(packages).as_posix()}"] = f
    by_name = {}
    for served in files:
        by_name.setdefault(served.rsplit("/", 1)[1], []).append(served)

    recs: dict[str, Record] = {}
    expected: dict[str, str] = {}
    missing: list[str] = []
    named: set[str] = set()                 # files an index names, adopted on a page or skipped
    for directory in sorted(d for d in disk_io.ops.iterdir(simple) if disk_io.ops.is_dir(d)):
        if disk_io.ops.is_symlink(directory):
            warnings.append(f"{directory.relative_to(root).as_posix()}: a symlink — not adopted")
            continue
        for e in _project_entries(web, directory, warnings):
            filename = e["filename"]
            named.update(by_name.get(filename, []))
            version = _version(filename) if filename else None
            if version is None:
                warnings.append(f"{directory.name}: skipped {filename or e['url']!r}, not a wheel or sdist name")
                continue
            try:
                rest = _packages_rest(e["url"])
            except ValueError:
                warnings.append(f"{directory.name}: skipped {filename}, its address {e['url']!r} leaves packages/")
                continue
            served = f"{_HOST}/packages/{rest}" if rest else None
            if served is None or (served not in files and len(by_name.get(filename, [])) == 1):
                served = by_name[filename][0] if len(by_name.get(filename, [])) == 1 else served
            if served is None:
                warnings.append(f"{directory.name}: skipped {filename}, its address is not under packages/")
                continue
            if served not in files:
                missing.append(served)
            sha, meta_served = e["sha256"], served + ".metadata"
            meta_sha = e["metadata"]
            if meta_sha is None and meta_served in files:
                meta_sha = hashlib.sha256(disk_io.ops.read_bytes(files[meta_served])).hexdigest()
            if sha is None:
                if served not in files:
                    warnings.append(f"{directory.name}: skipped {filename}, no hash and not in the tree")
                    missing.remove(served)
                    continue
                sha = hashlib.sha256(disk_io.ops.read_bytes(files[served])).hexdigest()
            else:
                expected[served] = sha
            if e["metadata"]:
                expected.setdefault(meta_served, e["metadata"])
            size = e["size"] if e["size"] is not None else (disk_io.ops.stat(files[served]).st_size if served in files else 0)
            recs[served] = Record(project=canonicalize_name(directory.name), version=version, filename=filename,
                                  url=f"https://{served}", sha256=sha, size=size,
                                  requires_python=e["requires_python"], yanked=e["yanked"],
                                  metadata_sha256=meta_sha, upload_time=e["upload_time"])
    unlisted = set(files) - set(recs) - {f"{k}.metadata" for k in recs} - set(missing) - named
    unlisted = {u for u in unlisted if not u.endswith(".metadata")}
    if unlisted:
        warnings.append(f"{len(unlisted)} file(s) under web/packages are named by no index — "
                        "served, but on no page")
    for served, f in files.items():
        acc.files.setdefault(served, f)          # PyPI paths name the content: the same path, the same file
    for served, rec in recs.items():
        acc.recs.setdefault(served, rec)
    for served, want in expected.items():
        acc.expected.setdefault(served, want)
    acc.missing += missing
    acc.warnings += warnings
