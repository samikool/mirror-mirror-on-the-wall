"""Adoption: taking over APT trees mmw didn't make.

Find every archive root under a path, verify each Release's signature and
every file against the Release and its indexes, then ingest them — linked
into a root's store — as points on one repository's tracks. The trees found
are never written to, moved or deleted.
"""
from __future__ import annotations

import bz2
import gzip
import hashlib
import json
import lzma
import os
import posixpath
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from mmw.core.apt_index import apt_reads_index, release_body
from mmw.core.signatures import UNKNOWN_SIGNER, check_release, is_bad, keyring_from  # noqa: F401 — keyring_from is this module's API too
from mmw.site.db import STARTED
from mmw.site.store import ChecksumMismatch
from mmw.site.tracks import _fields, release_date, release_ident

_RELEASES = ("InRelease", "Release")
_link = os.link              # adoption's hardlink (a test stands in a refusing one)


@dataclass(frozen=True)
class FoundTrack:
    dir: str                   # relative to the archive root: "dists/bookworm", or "" (flat)
    fields: dict[str, str]     # Origin, Label, Suite, Codename (those present)
    date: str                  # the Release's Date: as a stamp
    ident: str                 # release:<sha256 of the Release text>


@dataclass(frozen=True)
class FoundTree:
    path: Path
    flat: bool
    tracks: list[FoundTrack]

    def identity(self) -> tuple[str, ...]:
        """What makes two trees the same upstream suite."""
        f = self.tracks[0].fields if self.tracks else {}
        return (f.get("Origin", ""), f.get("Label", ""), f.get("Codename") or f.get("Suite", ""))


def _release_text(d: Path) -> tuple[bytes | None, bytes | None]:
    """(Release, InRelease) bytes in `d`, those present as regular files."""
    def read(name: str) -> bytes | None:
        p = d / name
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None
    return read("Release"), read("InRelease")


def _track(root: Path, d: Path) -> FoundTrack | None:
    release, inrelease = _release_text(d)
    if release is None and inrelease is None:
        return None
    text = (release if release is not None else release_body(inrelease)).decode("utf-8", "replace")
    fallback = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime((d / ("Release" if release else "InRelease")).stat().st_mtime))
    date, _why = release_date(text, fallback)
    rel = d.relative_to(root).as_posix()
    return FoundTrack("" if rel == "." else rel, _fields(text), date, release_ident(release, inrelease))


def _is_flat(d: Path, names: list[str]) -> bool:
    return any(n in names for n in _RELEASES) and any(n.startswith("Packages") or n.startswith("Sources")
                                                      for n in names)


def outside_links(path: Path, trees: list[FoundTree]) -> list[tuple[Path, Path]]:
    """(link, where it points) for each folder link leading out of `path`,
    met on the way to its trees: never followed (a root is one filesystem),
    so said — a hostname kept on another disk is a common layout."""
    path = Path(path).resolve()
    inside, out = {t.path.resolve() for t in trees}, []
    for dirpath, dirnames, _files in os.walk(path, followlinks=False):
        d = Path(dirpath)
        if d in inside or len(d.relative_to(path).parts) > 2:
            dirnames[:] = []
            continue
        for n in sorted(dirnames):
            if (d / n).is_symlink():
                to = (d / n).resolve()
                if to != path and path not in to.parents and to not in path.parents:
                    out.append((d / n, to))
    return out


def find_trees(path: Path, skip=()) -> list[FoundTree]:
    """Every archive root under `path` (itself included): a directory whose
    `dists/*/` holds a Release or InRelease, or a flat repository (a Release
    beside its Packages). Symlinks are never followed, nor folders in `skip`
    entered (another tool's PyPI or VS Code tree: millions of files)."""
    path = Path(path)
    skip = {Path(p).absolute() for p in skip}
    found: list[FoundTree] = []
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        d = Path(dirpath)
        if d.absolute() in skip:
            dirnames[:] = []
            continue
        dists = d / "dists"
        if "dists" in dirnames and not dists.is_symlink():
            tracks = [t for sub in sorted(dists.iterdir()) if sub.is_dir() and not sub.is_symlink()
                      for t in [_track(d, sub)] if t is not None]
            if tracks:
                found.append(FoundTree(d, False, tracks))
                dirnames[:] = []                 # an archive root: nothing nests inside it
                continue
        if _is_flat(d, filenames) and "dists" not in Path(dirpath).parts[len(path.parts):]:
            t = _track(d, d)
            if t is not None:
                found.append(FoundTree(d, True, [t]))
                dirnames[:] = []
                continue
        dirnames[:] = sorted(n for n in dirnames if not (d / n).is_symlink() and not _mirror_made(d / n))
    return sorted(found, key=lambda t: str(t.path))


# ── checking a tree ──────────────────────────────────────────────────────────

_DECOMPRESS = {"": lambda b: b, ".xz": lzma.decompress, ".lzma": lzma.decompress,
               ".gz": gzip.decompress, ".bz2": bz2.decompress}
_INDEX_STEMS = ("Packages", "Sources")


@dataclass
class TreeCheck:
    signature: dict[str, str] = field(default_factory=dict)     # track dir → verified | not checked | bad: why
    expected: dict[str, tuple[str, int | None]] = field(default_factory=dict)   # rel → (sha256, size)
    present: dict[str, str] = field(default_factory=dict)       # rel → sha256 hashed (what adoption takes)
    sizes: dict[str, int] = field(default_factory=dict)         # rel → bytes, for what is present
    differs: dict[str, dict[str, str]] = field(default_factory=dict)   # track dir ("" root) → {rel: promised sha256}
    release_differs: list[str] = field(default_factory=list)         # track dirs whose Release isn't their InRelease
    missing: dict[str, list[str]] = field(default_factory=dict)      # rel → track dirs stored incomplete
    strays: dict[str, list[str]] = field(default_factory=dict)       # kind → rel paths (not imported)
    refused: dict[str, str] = field(default_factory=dict)            # track dir → why (outside the tree)
    stats: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)   # rel → (dev, ino, size, mtime)
    unhashed: dict[str, int] = field(default_factory=dict)          # track dir → index entries with no SHA256
    signed_by: dict[str, str] = field(default_factory=dict)         # track dir → "uid (fingerprint)" that verified it


def _signature_and_signer(d: Path, keyring: Path | None) -> tuple[str, str | None]:
    if keyring is None:
        return "not checked", None
    names = ("InRelease",) if (d / "InRelease").is_file() else ("Release", "Release.gpg")
    return check_release({n: (d / n).read_bytes() for n in names if (d / n).is_file()}, keyring)


def _signature(d: Path, keyring: Path | None) -> str:
    return _signature_and_signer(d, keyring)[0]


def _release_sums(text: str) -> dict[str, tuple[str, int]]:
    """The Release's SHA256 section: path under the suite → (sha256, size)."""
    out, inside = {}, False
    for ln in text.splitlines():
        if not ln[:1].isspace():
            inside = ln.strip() == "SHA256:"
            continue
        parts = ln.split()
        if inside and len(parts) == 3:
            out[parts[2]] = (parts[0], int(parts[1]))
    return out


def _stanzas(text: str):
    cur: dict[str, str] = {}
    key = None
    for ln in text.splitlines():
        if not ln.strip():
            if cur:
                yield cur
            cur, key = {}, None
        elif ln[0].isspace() and key is not None:
            cur[key] += "\n" + ln.strip()
        elif ":" in ln:
            key, value = ln.split(":", 1)
            cur[key] = value.strip()
    if cur:
        yield cur


def _named(text: str, stem: str) -> tuple[dict[str, tuple[str, int | None]], set[str]]:
    """Files a Packages or Sources index names, relative to the archive root;
    and the files it names with no SHA256 to check them by (MD5 only)."""
    out, unhashed = {}, set()
    for s in _stanzas(text):
        if stem == "Packages":
            if "Filename" in s and "SHA256" in s:
                out[posixpath.normpath(s["Filename"])] = (s["SHA256"], int(s["Size"]) if "Size" in s else None)
            elif "Filename" in s:
                unhashed.add(posixpath.normpath(s["Filename"]))
        elif "Directory" in s:
            lines = [ln.split() for ln in s.get("Checksums-Sha256", "").splitlines()]
            for parts in lines:
                if len(parts) == 3:
                    out[posixpath.normpath(f"{s['Directory']}/{parts[2]}")] = (parts[0], int(parts[1]))
            if not any(len(p) == 3 for p in lines):
                unhashed |= {posixpath.normpath(f"{s['Directory']}/{ln.split()[2]}")
                             for ln in s.get("Files", "").splitlines() if len(ln.split()) == 3}
    return out, unhashed


def _safe(rel: str) -> bool:
    return bool(rel) and rel not in (".", "..") and not rel.startswith(("/", "../")) \
        and "/../" not in f"/{rel}/"


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# (device, inode, size, mtime) → sha256: a file several trees share (hardlinked
# snapshots of one mirror) is read once per run.
_HASHED: dict[tuple[int, int, int, int, int], str] = {}


def _mirror_made(d: Path) -> bool:
    """A folder mmw made, never upstream's: a mirror's private `.mmw` (its
    signing and TLS keys, its database) or a dated tree."""
    from mmw.site.dated import MARKER
    return d.name == ".mmw" or (d.name.startswith((".@", "@")) and (d / MARKER).is_file())


def _root_made(root: Path) -> set[str]:
    """What else mmw made in `root` when it is itself a mirror's root (an
    archive adopted where it was): its nginx setup, the hosts it serves and
    its network's files."""
    import sqlite3

    from mmw.site.db import SiteDB
    from mmw.site.home import ROOT_HOME
    if not (root / ROOT_HOME).is_dir():
        return set()
    try:
        with SiteDB(root / ROOT_HOME) as db:
            made = [b for st in db.repo_states() for b in st.bases] + list(db.network_files())
    except (OSError, ValueError, sqlite3.Error) as e:
        raise ValueError(f"{root} is a mirror's root, but its database can't be read ({e}) — "
                         "what is the archive's and what is mmw's can't be told apart") from None
    return {"nginx", *(p.split("/", 1)[0] for p in made)}


def _files(root: Path, *, managed=False) -> dict[str, os.stat_result]:
    """Every regular file under `root` (no symlinks, none followed) → its
    stat. What mmw made there is left out: adopting it would serve it.
    `managed`: a tree an older mmw laid out, being converted (again, after a
    stop) — what it serves is what is taken, and only its `.mmw` is not."""
    out = {}
    made = set() if managed else _root_made(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        dirnames[:] = [n for n in dirnames if not (d / n).is_symlink()]
        dirnames[:] = [n for n in dirnames if not (n == '.mmw' if managed else _mirror_made(d / n))
                       and not (d == root and n in made)]
        for n in filenames:
            p = d / n
            st = p.lstat()
            if not p.is_symlink() and p.is_file():
                out[p.relative_to(root).as_posix()] = st
    return out


def _stat_key(st: os.stat_result) -> tuple[int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _cached_hash(path, st):
    # ctime detects a writer preserving the old size and mtime. Keep it out
    # of the hardlink identity: making the link itself changes ctime.
    key = (*_stat_key(st), st.st_ctime_ns)
    if key not in _HASHED:
        checksum = _hash(path)
        _HASHED[key] = checksum
    from mmw.core import disk_io
    after = disk_io.ops.stat(path)
    if (*_stat_key(after), after.st_ctime_ns) != key:
        _HASHED.pop(key, None)
        raise ValueError(f'{path} changed while it was checked — stop what writes to the tree and try again')
    return _HASHED[key]


def check_tree(tree: FoundTree, keyring: Path | None, progress=None) -> TreeCheck:
    """Signature, and every file against what the Release and its indexes
    promise. Only a path leaving the tree refuses a suite. A file that differs,
    a bad signature or a Release that isn't its InRelease is reported
    (`differs`, `signature`, `release_differs`) and the files are taken as
    they are; a file that isn't there (or can't be read) leaves the suite
    incomplete; files nothing names are strays, also taken (`present`) —
    only unreadable ones stay out. `progress(rel, size)` per file hashed."""
    root = tree.path
    files = _files(root)
    check = TreeCheck()
    check.stats = {rel: _stat_key(st) for rel, st in files.items()}
    unreadable: set[str] = set()

    def sha(rel: str) -> str | None:
        try:
            checksum = _cached_hash(root / rel, files[rel])
        except OSError:
            unreadable.add(rel)
            return None
        if progress:
            progress(rel, files[rel].st_size)
        return checksum

    wants: dict[str, dict[str, tuple[str, int | None]]] = {}     # rel → track dir → (sha, size)

    def want(rel: str, tdir: str, value: tuple[str, int | None]) -> None:
        wants.setdefault(rel, {})[tdir] = value

    release_hashes: dict[str, set[str]] = {}      # track dir → every SHA256 its Release lists (by-hash)
    unhashed_files: set[str] = set()              # named with MD5 only: said once, as such, not as strays
    for t in tree.tracks:
        d = root / t.dir if t.dir else root
        check.signature[t.dir], signer = _signature_and_signer(d, keyring)
        if signer:
            check.signed_by[t.dir] = signer
        release, inrelease = _release_text(d)
        if release is not None and inrelease is not None and release_body(inrelease) != release:
            check.release_differs.append(t.dir)
        body = release if release is not None else release_body(inrelease)
        text = body.decode("utf-8", "replace")
        prefix = f"{t.dir}/" if t.dir else ""
        listed = {prefix + p: v for p, v in _release_sums(text).items()}
        release_hashes[t.dir] = {cs for cs, _size in listed.values()}
        stems: dict[str, list[str]] = {}
        for rel in listed:
            name = rel.rsplit("/", 1)[-1]
            stem = next((s for s in _INDEX_STEMS for ext in _DECOMPRESS if name == s + ext), None)
            if stem is not None:
                stems.setdefault(rel[: len(rel) - len(name) + len(stem)], []).append(rel)
            if rel in files:                                 # an index variant not mirrored is fine
                want(rel, t.dir, listed[rel])
        for stem_path, variants in sorted(stems.items()):
            here = [v for v in variants if v in files]
            read = apt_reads_index(stem_path[len(prefix):], text)
            if not here and not read:                        # the installer's, say: nothing apt asks for
                continue
            if not here:                                     # no variant of this index at all
                pick = stem_path if stem_path in listed else sorted(variants)[0]
                want(pick, t.dir, listed[pick])
                continue
            order = {ext: i for i, ext in enumerate(_DECOMPRESS)}
            for v in sorted(here, key=lambda v: order[v[len(stem_path):]]):
                if sha(v) != listed[v][0]:
                    continue
                stem = stem_path.rsplit("/", 1)[-1]
                try:
                    text_ix = _DECOMPRESS[v[len(stem_path):]]((root / v).read_bytes()).decode("utf-8", "replace")
                except (OSError, EOFError, lzma.LZMAError, ValueError):
                    continue
                named, unhashed = _named(text_ix, stem)
                if unhashed:
                    check.unhashed[t.dir] = check.unhashed.get(t.dir, 0) + len(unhashed)
                    unhashed_files.update(unhashed)
                for rel, value in named.items():
                    if not read and rel not in files:
                        continue
                    if not _safe(rel):
                        check.refused.setdefault(t.dir, f"an index names {rel!r}, outside the tree")
                        continue
                    want(rel, t.dir, value)
                break
    for rel, by_track in sorted(wants.items()):
        owners = sorted(by_track)
        check.expected[rel] = next(iter(by_track.values()))
        if rel not in files:
            check.missing[rel] = owners
            continue
        got = sha(rel)
        if got is None:
            check.missing[rel] = owners
            continue
        bad = [tdir for tdir, (cs, _size) in by_track.items() if cs != got]
        if bad:
            for tdir in bad:
                check.differs.setdefault(tdir, {})[rel] = by_track[tdir][0]
        check.present[rel] = got
        check.expected[rel] = (got, by_track[owners[0]][1])
    suites = [f"{t.dir}/" for t in tree.tracks if t.dir]
    # An installer's SHA256SUMS the Release vouches for (and that matched it)
    # vouches for the installer's files in turn: path → sha256.
    installer_sums: dict[str, str] = {}
    for rel in sorted(check.present):
        if rel.rsplit("/", 1)[-1] == "SHA256SUMS" and "/installer-" in rel and not any(rel in d for d in check.differs.values()):
            here = rel.rsplit("/", 1)[0]
            try:
                text = (root / rel).read_text(errors="replace")
            except OSError:
                continue
            for ln in text.splitlines():
                parts = ln.strip().split(None, 1)            # "<sha>  ./name", "<sha> *name" (binary), spaces kept
                if len(parts) == 2 and len(parts[0]) == 64:
                    name = parts[1][1:] if parts[1].startswith("*") else parts[1]
                    installer_sums[posixpath.normpath(f"{here}/{name}")] = parts[0].lower()
    for rel in sorted(files):
        if rel in wants:
            continue
        if rel in unhashed_files:                    # MD5 only: said once as such, taken as it is
            got = sha(rel)
            if got is not None:
                check.present[rel] = got
            continue
        if any(rel.startswith(s) for s in suites) or "/" not in rel:
            got = sha(rel)
            suite = next((s[:-1] for s in suites if rel.startswith(s)), None)
            if got is None:
                check.strays.setdefault("unreadable", []).append(rel)
            elif "/by-hash/SHA256/" in rel and (rel.rsplit("/", 1)[-1] != got
                                                 or got not in release_hashes.get(suite, set())):
                # Its name is its hash — and the Release must list that hash, or nothing vouches for it.
                name = rel.rsplit("/", 1)[-1]
                check.strays.setdefault("damaged" if name != got else "unlisted", []).append(rel)
                check.present[rel] = got
                if name != got:
                    check.differs.setdefault(suite or "", {})[rel] = name
            elif rel in installer_sums and installer_sums[rel] != got:
                check.strays.setdefault("damaged", []).append(rel)
                check.present[rel] = got
                check.differs.setdefault(suite or "", {})[rel] = installer_sums[rel]
            else:
                check.present[rel] = got                 # a suite's own file, or the archive root's
        else:
            got = sha(rel)
            if got is None:
                check.strays.setdefault("unreadable", []).append(rel)
                continue
            check.strays.setdefault("pool" if rel.startswith("pool/") else "other", []).append(rel)
            check.present[rel] = got
    check.sizes = {rel: files[rel].st_size for rel in check.present}
    # Adopting needs what was promised only for files that aren't here: a full
    # Debian tree's million entries otherwise stay in memory per tree checked.
    check.expected = {rel: v for rel, v in check.expected.items() if rel in check.missing}
    return check


# ── adopting into a root ─────────────────────────────────────────────────────

@dataclass
class AdoptResult:
    repo: str
    label: str
    lines: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)      # suite → why
    incomplete: dict[str, int] = field(default_factory=dict)   # suite → files missing
    left_out: dict[str, int] = field(default_factory=dict)     # PyPI, VS Code: files the index names and the tree lacks
    unverified: list[str] = field(default_factory=list)        # suites adopted with no signature check
    signature_bad: dict[str, str] = field(default_factory=dict)   # suite → why its signature is bad
    differs: dict[str, int] = field(default_factory=dict)      # suite → files marked as differing from its Release
    linked: int = 0
    copied: int = 0
    copied_bytes: int = 0
    converted: bool = False


def _suite_name(track_dir: str, fields: dict[str, str]) -> str:
    tail = track_dir.rsplit("/", 1)[-1] if track_dir else ""
    return (tail if "/dists/" in f"/{track_dir}" else "") or fields.get("Codename") or fields.get("Suite") or "files"


def unverified_key(point) -> str:
    """The meta key marking a point adopted without a signature check — by
    its track and ident, which no other point ever reuses."""
    return f"unverified:{point.track}:{point.ident}"


def new_repo_key(base: str) -> str:
    from mmw.core.config import normalize_url
    return normalize_url(f"https://{base.strip('/')}/")


def _ingest(src_root: Path, present: dict[str, str], stats: dict, sizes: dict[str, int], store,
            root_path: Path, result: AdoptResult, progress=None) -> None:
    """Every file adopted into the store: hardlinked when the tree is on the
    store's filesystem, else copied — after checking there is room."""
    from mmw.core import disk_io
    from mmw.site.space import real_free
    disk_io.ops.mkdir(store.dir, parents=True, exist_ok=True)
    same_fs = os.stat(src_root).st_dev == os.stat(store.dir).st_dev
    todo = {cs: rel for rel, cs in present.items() if not store.has(cs)}
    if not same_fs:
        need = sum(sizes[rel] for rel in todo.values())
        free = real_free(root_path)
        if need > free:
            from mmw.core.format import fmt_size
            raise ValueError(f"{src_root} is on another filesystem: adopting it copies {fmt_size(need)}, "
                             f"and {root_path} has {fmt_size(free)} free"
                             " — free that much there, or put the tree on the root's filesystem first (then it is linked, not copied)")
    disk_io.ops.mkdir(store.tmp, parents=True, exist_ok=True)
    for cs, rel in sorted(todo.items(), key=lambda kv: kv[1]):
        src = src_root / rel
        if progress:
            progress(rel, sizes.get(rel, 0))
        if same_fs and _linkable(src) and _link_in(src, cs, stats.get(rel), store):
            result.linked += 1
            continue
        try:
            with open(src, "rb") as fh:
                _cs, size = store.add_stream(fh, expect=cs)
        except ChecksumMismatch:
            raise ValueError(f"{src} changed after it was checked — stop what writes to the tree, "
                             "then adopt it again") from None
        result.copied += 1
        result.copied_bytes += size


def _linkable(src: Path) -> bool:
    """A hardlink keeps the file's owner and mode: one nginx can't read is
    copied instead."""
    return bool(os.stat(src).st_mode & 0o004)


def _link_in(src: Path, cs: str, seen: tuple[int, int, int, int] | None, store) -> bool:
    """Hardlink `src` in as blob `cs` — only if it is still the very file that
    was hashed (a mirror tool may have renamed another in since). False: it
    can't be linked here (copy it). A changed file raises."""
    tmp = store.tmp / f"adopt-{os.getpid()}-{cs[:16]}"
    try:
        _link(src, tmp)
    except OSError:
        return False
    try:
        if seen is None or _stat_key(os.stat(tmp)) != seen:
            raise ValueError(f"{src} changed after it was checked — stop what writes to the tree, "
                             "then adopt it again")
        dest = store.path(cs)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def not_ours(root: Path, bases) -> list[str]:
    """Which of `bases` under `root` hold an APT archive this mirror's store
    has no copy of: a Release whose content isn't there. (Never by link
    count: hardlinked snapshots are a common way to keep a mirror.)"""
    from mmw.core import disk_io
    from mmw.site.store import Store
    store = Store(Path(root))

    def lost(f: Path) -> bool:
        return disk_io.ops.is_file(f) and not store.has(disk_io.hash_file(f))
    return [b for b in bases if any(
        lost(f) for name in _RELEASES for f in [Path(root) / b / name, *(Path(root) / b / "dists").glob(f"*/{name}")])]


def adopt_tree(home: Path, tree: FoundTree, check: TreeCheck, *, repo: str | None, label: str,
               base: str, progress=None) -> AdoptResult:
    """Adopt a checked tree into the root of `home`: its files into the store,
    each suite a point on `repo`'s track at `base` (None: a new repository
    served at https://`base`/), then serve what its timeline chooses — the
    newest complete point, unless pinned. A suite leaving the tree is skipped;
    a suite with files missing is stored incomplete; files that differ from
    their Release are adopted and marked on the point. The tree is not touched."""
    import json

    from mmw.core.publisher.manifest import now_stamp
    from mmw.site.apply import generates_nginx, write_root_nginx
    from mmw.site.ops import _render, _reserve, _session
    from mmw.site.versionref import day
    from mmw.site.timeline import _reader, import_points
    from mmw.site.tracks import split_tracks

    base = base.strip("/")
    new = repo is None
    repo = repo or new_repo_key(base)
    result = AdoptResult(repo, label)
    names = {t.dir: _suite_name(t.dir, t.fields) for t in tree.tracks}
    for tdir, why in check.refused.items():
        result.refused[names.get(tdir, tdir or "files")] = why
    stamp = now_stamp()
    with _session(home) as (db, roots):
        state = db.repo_state(repo)
        if state is not None:
            label = state.label
            result.label = label
        root_cfg = roots.of(state)
        roots.check_mounted(root_cfg)
        at = Path(root_cfg.path) / base
        if state is None and tree.path.resolve() != at.resolve() and not_ours(Path(root_cfg.path), [base]):
            # Serving this one there would overwrite the only copy of what is there now.
            raise ValueError(f"{at} holds a tree this mirror has no copy of — adopt it first: mmw site adopt {at}")
        store = roots.store(root_cfg)
        _ingest(tree.path, check.present, check.stats, check.sizes, store, Path(root_cfg.path), result,
                progress)
        rows = {f"{base}/{rel}": cs for rel, cs in check.present.items()}
        sizes = {cs: check.sizes[rel] for rel, cs in check.present.items()}
        for rel, owners in check.missing.items():
            want, size = check.expected[rel]
            rows[f"{base}/{rel}"] = want
            sizes.setdefault(want, size or 0)
        refused_dirs = {f"{base}/{d}".rstrip("/") for d in check.refused}
        drafts = [d for d in split_tracks(rows, [base], _reader(store, rows), stamp)
                  if d.track not in refused_dirs]
        if new and state is None:
            db.ensure_repo(repo, label, [base])
        said: list[str] = []
        outcomes = import_points(db, store, repo, label, [base], [(d, stamp, None) for d in drafts],
                                 sizes, set(), said)
        result.lines.extend(f"  {line}" for line in said)
        verified = {f"{base}/{d}".rstrip("/") for d, s in check.signature.items() if s == "verified"}
        for d, o in zip(drafts, outcomes):
            suite = _suite_name(d.track[len(base) + 1:] if d.track != base else "", d.fields) if d.track else "files"
            if o.status == "conflict":
                result.refused[suite] = o.note
                continue
            if o.status == "kept":
                result.lines.append(f"  {suite}: kept this mirror's copy of {o.note} — "
                                    "mmw site verify --points shows which matches its Release")
            if o.status == "incomplete" or (o.status == "kept" and o.missing):
                result.incomplete[suite] = o.missing
            point = db.point(o.point) if o.point is not None else None
            if point is not None:
                tdir = d.track[len(base) + 1:] if d.track != base else ""
                promised = {**check.differs.get("", {}), **check.differs.get(tdir, {})}
                before = set(db.unmatched(point))
                db.mark_unmatched(point, {f"{base}/{rel}": cs for rel, cs in promised.items()})
                marked = len(set(db.unmatched(point)) - before)
                if marked:
                    result.differs[suite] = marked
                if d.track and d.track not in verified and o.status == "new":
                    sig = check.signature.get(tdir, "")
                    if sig.startswith("bad"):
                        db.set_meta(unverified_key(point), sig if sig.startswith("bad: ") else f"bad: {sig[3:].lstrip(': ')}")
                        result.signature_bad[suite] = sig[5:]
                    else:
                        db.set_meta(unverified_key(point), "1")
                        result.unverified.append(suite)
            result.lines.append(f"  {label}  {suite} {day(d.date)} "
                                f"{'stored, incomplete' if o.status == 'incomplete' or o.missing else o.status}")
        if new and state is None:
            from mmw.core.config import MirrorConfig
            unit = MirrorConfig(name=label, provider="apt-flat" if tree.flat else "apt",
                                source_url=f"https://{base}/", source=repo, label=label)
            known = json.loads(db.get_meta("foreign_mirrors") or "{}")
            known[repo] = [unit.model_dump(mode="json")]
            db.set_meta("foreign_mirrors", json.dumps(known, sort_keys=True))
            if generates_nginx(db, roots):
                write_root_nginx(db, roots)
        switched = _reserve(db, roots, repo)
        result.lines.extend(f"  {label}  {w}" for w in switched.warnings)
        _render(roots, db)
        if Path(tree.path).resolve() != (Path(root_cfg.path) / base).resolve():
            _note_original(db, tree.path, stamp, sorted(result.refused))   # in place: it is what's served
    return result


def matching_repo(db, tree) -> tuple[str, str] | None:
    """(repository, base) already holding this tree's suite — the same
    Origin, Label and codename — where its points go; None: none does."""
    origin, label, name = tree.identity()
    if not name:
        return None
    for st in db.repo_states():
        for t in db.tracks(st.repo):
            if t.name and name in (t.codename, t.suite) and (t.origin or "") == origin \
                    and (t.label or "") == label:
                base = t.name.split("/dists/", 1)[0]
                return st.repo, next((b for b in st.bases if b == base), base)
    return None


def network_keys(home: Path) -> list[bytes]:
    """The public keys this root serves (`keys/…`): what upstream signs with."""
    from mmw.site.db import SiteDB
    from mmw.site.store import Store
    from mmw.site.home import load_site
    out = []
    store = Store(Path(load_site(home).root))
    with SiteDB(home) as db:
        for rel, cs in sorted(db.network_files().items()):
            if rel.startswith("keys/") and rel.endswith((".gpg", ".asc")) and store.has(cs):
                out.append(store.path(cs).read_bytes())
    return out


# ── a tree apply.py manages ──────────────────────────────────────────────────

ADOPTED = "adopted:"          # a repository key until the network's bundle names it


@dataclass
class ApplyTree:
    path: Path
    network: str
    created: str
    created_label: str | None
    rows: dict[str, str]        # every served path → sha256, as its manifest says


def find_apply_tree(path: Path) -> ApplyTree | None:
    """The tree at `path` if apply.py (or a publish) keeps its manifest there."""
    from mmw.core.publisher.manifest import RECORD_PATH, iter_manifest
    record = Path(path) / RECORD_PATH
    if not record.is_file() and (Path(path) / '.mmw/site/adoption.json').is_file():
        record = record.with_name('manifest.apply.jsonl')
    if not record.is_file():
        return None
    try:
        header, rows = iter_manifest(record)
        if not isinstance(header.network, str) or not header.network.strip():
            raise ValueError('missing network name')
        time.strptime(header.created, '%Y%m%dT%H%M%SZ')
        if header.created_label is not None and not isinstance(header.created_label, str):
            raise ValueError('invalid point label')
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{record}: cannot read mirror manifest: {exc}') from exc
    try:
        checked = {}
        from mmw.site.store import Store
        store = Store(path)
        for rel, checksum in rows:
            if not isinstance(rel, str) or not _safe(rel):
                raise ValueError(f'{record}: unsafe manifest path {rel!r}')
            rel = posixpath.normpath(rel)
            if rel.startswith('.mmw/'):
                continue
            if not isinstance(checksum, str):
                raise ValueError(f'{record}: invalid checksum for {rel}')
            checksum = checksum.lower()
            store.path(checksum)  # Validate before creating any control state.
            if rel in checked and checked[rel] != checksum:
                raise ValueError(f'{record}: conflicting checksums for {rel}')
            checked[rel] = checksum
    except (TypeError, KeyError) as exc:
        raise ValueError(f'{record}: cannot read mirror manifest row: {exc}') from exc
    return ApplyTree(Path(path), header.network, header.created, header.created_label, checked)


def apt_bases(rows: dict[str, str]) -> list[str]:
    """Each APT archive root the rows hold: a dir with `dists/*/Release`, or a
    flat repository's Release beside its Packages. Longest first."""
    index_dirs = {p.rsplit("/", 1)[0] for p in rows if "/" in p
                  and p.rsplit("/", 1)[1].startswith(("Packages", "Sources"))}
    bases: set[str] = set()
    for p in rows:
        if "/" not in p or p.rsplit("/", 1)[1] not in ("Release", "InRelease"):
            continue
        d = p.rsplit("/", 1)[0]
        if "/dists/" in f"/{d}/":
            base = f"/{d}".split("/dists/", 1)[0].lstrip("/")
            if base:
                bases.add(base)
        elif d in index_dirs:
            bases.add(d)
    return sorted(bases, key=lambda b: (-len(b), b))


def provider_of(rel: str) -> str | None:
    """The provider repository ("pypi" | "vscode") a published tree's file
    belongs to — what a bundle carries in that provider's point: its hosts'
    files and the pages it derives (`pypi-data/`, `vscode-gallery/`). The
    gallery's image is the network's, as a bundle carries it; None for it and
    for every other file."""
    from mmw.providers.vscode import image as gallery_image
    from mmw.providers.vscode.publish import EXACT_HOSTS, GALLERY_DIR, GALLERY_HOST
    top = rel.split("/", 1)[0]
    if top in ("pypi-data", "files.pythonhosted.org"):
        return "pypi"
    if top == GALLERY_DIR:
        return None if rel == f"{GALLERY_DIR}/{gallery_image.TAR_NAME}" else "vscode"
    if top in EXACT_HOSTS or GALLERY_HOST.fullmatch(top):     # the hosts provider_bases names
        return "vscode"
    return None


@dataclass
class ApplyCheck:
    present: dict[str, str] = field(default_factory=dict)
    stats: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    differs: dict[str, dict[str, str]] = field(default_factory=dict)    # base or provider → {rel: manifest sha256}
    missing: dict[str, int] = field(default_factory=dict)
    missing_paths: list[str] = field(default_factory=list)


def blocks_in_place(check: ApplyCheck) -> list[str]:
    """The APT bases missing files, which stop an in-place conversion (the
    original manifest and tree stay usable). Missing network, PyPI or VS Code
    files never do: those are kept as the network's files."""
    return [g for g in check.missing if g not in ('network files', 'pypi', 'vscode')]


def held_back(check: ApplyCheck) -> list[str]:
    """The providers ("pypi", "vscode") missing files: converted in place,
    each stays the network's files, as before — an incomplete point would
    serve less than the tree does."""
    return [repo for repo in ('pypi', 'vscode') if repo in check.missing]


HELD_BACK = ("kept as this network's files, as before; its next bundle (or adopting a complete copy) "
             "makes it a repository")


def check_apply_tree(tree: ApplyTree, progress=None) -> ApplyCheck:
    """Read-only preflight shared by Look and adoption; never create a site."""
    check = ApplyCheck()
    files = _files(tree.path, managed=True)
    bases = apt_bases(tree.rows)
    for rel, want in sorted(tree.rows.items()):
        group = next((b for b in bases if rel.startswith(b + '/')), None) or provider_of(rel)
        st = files.get(rel)
        try:
            got = None if st is None else _cached_hash(tree.path / rel, st)
        except OSError:
            got = None
        if got is None:
            group = group or 'network files'
            check.missing[group] = check.missing.get(group, 0) + 1
            check.missing_paths.append(rel)
            continue
        if progress:
            progress(rel, st.st_size)
        if group is not None and got != want:
            check.differs.setdefault(group, {})[rel] = want
        check.present[rel], check.stats[rel], check.sizes[rel] = got, _stat_key(st), st.st_size
    return check


def _adoption_identity(tree):
    from mmw.site.tracks import content_ident
    return dict(network=tree.network, created=tree.created, label=tree.created_label, files=content_ident(tree.rows))




def _all_ours(db, tree) -> bool:
    """Every repository here is one adopting `tree` would make."""
    ours = {ADOPTED + b for b in apt_bases(tree.rows)} | ({provider_of(rel) for rel in tree.rows} - {None})
    return all(st.repo in ours for st in db.repo_states())


def _prepare_apply_adoption(tree, home):
    """Journal before initialization so retries can distinguish our partial
    conversion from an unrelated or already finished mmw mirror."""
    from mmw.core import disk_io
    from mmw.site import home as H
    from mmw.site.db import SiteDB
    from mmw.site.lock import SiteLock
    disk_io.ops.mkdir(home, parents=True, exist_ok=True)
    journal = home / 'adoption.json'
    with SiteLock(home):
        pending = disk_io.ops.exists(journal)
        if pending and json.loads(disk_io.ops.read_text(journal)) != _adoption_identity(tree):
            raise ValueError('unfinished adoption belongs to another manifest — refusing to overwrite it — '
                             'put back the manifest it was started from and adopt this folder again, or '
                             f'delete {journal} to start this one over')
        if disk_io.ops.exists(home / H.SETTINGS):
            mine = H.load_site(home).network
            if mine is None:
                raise ValueError('this root is a mirror no network has claimed yet — refusing to overwrite it; '
                                 "to keep this tree's points, adopt it into a mirror elsewhere: "
                                 f'mmw site adopt {tree.path} --root PATH (PATH: a root of that mirror)')
            if mine != tree.network:
                raise ValueError('this root belongs to another network — refusing to overwrite it; to keep '
                                 f"this tree's points, adopt it into a mirror elsewhere: "
                                 f'mmw site adopt {tree.path} --root PATH (PATH: a root of that mirror)')
            if not pending:
                with SiteDB(home) as db:
                    # Only a recorded apply means converted: repository states with none are what a
                    # stopped conversion leaves, and starting it over (journal deleted) must work.
                    # A repository with no marker was made some other way — unless every one is what
                    # this conversion makes (an older mmw stopped it before markers existed).
                    if db.applied() or (db.repo_states() and not db.get_meta(STARTED)
                                        and not _all_ours(db, tree)):
                        raise ValueError(f'{tree.path} is already an mmw mirror — nothing to convert')
        if not pending:
            disk_io.ops.atomic_write(journal, json.dumps(_adoption_identity(tree), sort_keys=True).encode())
        if not disk_io.ops.exists(home / H.SETTINGS):
            H.init_root(tree.path, name='main', set_id=H.new_set_id(), network=tree.network)
        with SiteDB(home) as db:
            db.set_meta(STARTED, '1')


def apply_provider_tree(tree: ApplyTree, repo: str):
    """A published tree's PyPI or VS Code part as a provider tree, for the
    root that already serves that repository: its files where they are,
    what the manifest promises for each, the ones it lacks."""
    from mmw.core import disk_io
    from mmw.site.provider_tree import ProviderTree
    bases = apt_bases(tree.rows)
    rows = {rel: cs for rel, cs in tree.rows.items() if provider_of(rel) == repo
            and not any(rel.startswith(b + "/") for b in bases)}
    files = {rel: tree.path / rel for rel in rows if disk_io.ops.is_file(tree.path / rel)}
    return ProviderTree(repo=repo, source="mmw", path=tree.path, stamp=tree.created, files=files,
                        expected=dict(rows), generated={}, missing=sorted(set(rows) - set(files)))


def adopt_apply_tree(tree: ApplyTree, *, home: Path | None = None, progress=None,
                     elsewhere: dict[str, str] | None = None) -> AdoptResult:
    """Adopt a tree apply.py manages: every file its manifest lists, hashed
    against it and linked into the store; each APT base a repository
    (`adopted:<base>`, until the network's next bundle names it), its PyPI
    and VS Code each a point of that provider's repository, the rest the
    network's files. `home` None: in place — the tree becomes a root, its
    served files linked, never changed."""
    from mmw.site import home as H
    from mmw.site.apply import place_served_file
    from mmw.site.ops import _render, _reserve, _session
    from mmw.site.provider_tree import (PROVIDER_LABELS, _gallery_image_lines, provider_bases,
                                        register_provider, take_outcomes, widen_bases)
    from mmw.site.timeline import import_rows

    from mmw.core import disk_io
    in_place = home is None
    result = AdoptResult("", tree.network)
    check = check_apply_tree(tree, progress)
    # In place, a provider missing files stays the network's, as before: an
    # incomplete point would serve less than the tree does.
    held = set(held_back(check)) if in_place else set()
    result.incomplete.update({g: n for g, n in check.missing.items() if g not in held})
    result.lines.extend(f'  missing: {rel}' for rel in check.missing_paths[:10])
    if len(check.missing_paths) > 10:
        result.lines.append(f'  … and {len(check.missing_paths) - 10:,} more missing files')
    if in_place and blocks_in_place(check):
        return result  # Leave the original manifest and served tree usable.
    if in_place:
        home = H.root_home(tree.path)
        _prepare_apply_adoption(tree, home)
    bases = apt_bases(tree.rows)
    if any(p.startswith("dists/") and p.rsplit("/", 1)[-1] in ("Release", "InRelease") for p in tree.rows):
        result.lines.append("  dists/ at the tree's top is under no host — kept as the network's own files, "
                            "not a repository (apt serves it from the server's root)")

    def base_of(rel: str) -> str | None:
        return next((b for b in bases if rel.startswith(b + "/")), None)

    present, stats, sizes = check.present, check.stats, check.sizes
    for repo in sorted(held):
        result.lines.append(f"  {PROVIDER_LABELS[repo]}: {check.missing[repo]:,} file(s) missing — {HELD_BACK}")

    def provider(rel: str) -> str | None:
        """As check_apply_tree groups it: a row under an APT base is that base's."""
        return None if base_of(rel) is not None else provider_of(rel)

    network = {rel: cs for rel, cs in present.items()
               if base_of(rel) is None and provider(rel) in (None, *held)}
    with _session(home) as (db, roots):
        db.converting = in_place          # what it makes is the conversion's own: its marker stays
        if in_place:
            journal = home / 'adoption.json'
            if not disk_io.ops.exists(journal):
                raise ValueError(f'{tree.path} is already an mmw mirror — nothing to convert')
            if json.loads(disk_io.ops.read_text(journal)) != _adoption_identity(tree):
                raise ValueError('unfinished adoption belongs to another manifest — put back the manifest it was '
                                 f'started from and adopt this folder again, or delete {journal} to start this '
                                 'one over')
        root_cfg = roots.primary
        roots.check_mounted(root_cfg)
        store = roots.store(root_cfg)
        _ingest(tree.path, present, stats, sizes, store, Path(root_cfg.path), result)
        blob_sizes = {present[r]: sizes[r] for r in present}
        keys = []
        serving = {b: st for st in db.repo_states() for b in st.bases}
        elsewhere = elsewhere or {}
        for base in (b for b in bases if b in elsewhere):
            result.lines.append(f"  {base}: served by root {elsewhere[base]} — left out here, so two roots "
                                f"never serve it; to add this tree's point: mmw site adopt {tree.path} "
                                f"--root {elsewhere[base]}")
        for base in (b for b in bases if b not in elsewhere):
            rows = {rel: present.get(rel, cs) for rel, cs in tree.rows.items() if base_of(rel) == base}
            known = serving.get(base)
            # A base this mirror already serves: its points join that repository.
            key, label = (known.repo, known.label) if known is not None else (ADOPTED + base, base)
            bases_of = list(known.bases) if known is not None else [base]
            said: list[str] = []
            outcomes = import_rows(db, store, key, label, bases_of, rows,
                                   {c: blob_sizes.get(c, 0) for c in rows.values()},
                                   tree.created, tree.created_label, set(), own=known is None, said=said)
            result.lines.extend(f"  {line}" for line in said)
            keys.append(key)
            for o in outcomes:
                suite = o.suite or "files"
                if o.point is not None and check.differs.get(base):
                    point = db.point(o.point)
                    before = set(db.unmatched(point))
                    db.mark_unmatched(point, check.differs[base])
                    n = len(set(db.unmatched(point)) - before)
                    if n:
                        result.differs[base] = result.differs.get(base, 0) + n
                if o.status == "conflict":
                    result.refused[f"{base} {suite}"] = o.note
                elif o.status == "kept":
                    result.lines.append(f"  {base}  {suite}: kept this mirror's copy of {o.note} — "
                                        "mmw site verify --points shows which matches its Release")
                if o.status == "incomplete" or (o.status == "kept" and o.missing):
                    result.incomplete[f"{base} {suite}"] = o.missing
            result.lines.append(f"  {base}  {len(outcomes)} suite(s) adopted")
        mine = H.load_site(home).network
        if in_place or (mine == tree.network and not db.network_files()):
            db.set_network_files(network, {network[r]: sizes[r] for r in network})
            if not in_place:
                for rel, cs in sorted(network.items()):
                    place_served_file(store, Path(root_cfg.path), rel, cs, network=True)
        elif network:
            result.lines.append(f"  network {tree.network}'s own files ({len(network)}) left out — this mirror "
                                f"is {mine}'s, with its own")
        if keys:
            result.lines.append("  signatures not checked here: the connected side checked them when it synced "
                                "(check them now: mmw site check-signatures)")
        for repo in sorted({provider(rel) for rel in tree.rows} - {None} - held - set(elsewhere)):
            rows = {rel: present.get(rel, cs) for rel, cs in tree.rows.items() if provider(rel) == repo}
            state = db.repo_state(repo)        # one this mirror already serves: its point joins it
            said = []
            outcomes = import_rows(db, store, repo, PROVIDER_LABELS[repo], provider_bases(repo, rows), rows,
                                   {c: blob_sizes.get(c, 0) for c in rows.values()},
                                   tree.created, tree.created_label, set(), own=state is None, said=said)
            result.lines.extend(f"  {line}" for line in said)
            widen_bases(db, repo, provider_bases(repo, rows))
            take_outcomes(db, repo, outcomes, check.differs.get(repo, {}), result)
            if state is None and mine != tree.network:     # another network's: as a foreign bundle records it
                register_provider(db, roots, repo)
            keys.append(repo)
        for key in keys:
            switched = _reserve(db, roots, key)
            label = PROVIDER_LABELS.get(key) or key.removeprefix(ADOPTED)
            result.lines.extend(f"  {label}  {w}" for w in switched.warnings)
        _render(roots, db)
        if "vscode" in keys:
            result.lines.extend(_gallery_image_lines(Path(root_cfg.path)))
        if in_place:
            if not any(stamp == tree.created and kind == 'adopted' for stamp, _, kind, _ in db.applied()):
                db.record_applied(tree.created, None, 'adopted')
            record = tree.path / '.mmw/manifest.jsonl'
            if disk_io.ops.exists(record):
                disk_io.ops.replace(record, record.with_name('manifest.apply.jsonl'))
            db.delete_meta(STARTED)
            disk_io.ops.unlink(journal, missing_ok=True)
            result.converted = True
        if not in_place:
            _note_original(db, tree.path, tree.created, sorted(result.refused))
    result.repo = ",".join(keys)
    return result


# ── checking signatures later ────────────────────────────────────────────────

def recheck_signatures(home: Path, keyring: Path) -> list[tuple[str, str, str]]:
    """Check the Release signature of every point adopted unverified, from
    the store, with `keyring`; a verified one loses its mark. (label,
    "suite date", verdict) per point checked."""
    import tempfile

    from mmw.site.ops import _session, suite_of
    from mmw.site.versionref import day
    out = []
    with _session(home) as (db, roots), tempfile.TemporaryDirectory() as tmp:
        marked = set(db.metas("unverified:"))
        for st in db.repo_states():
            store = roots.store(roots.of(st))
            for t in db.tracks(st.repo):
                for p in db.points(t.id):
                    key = unverified_key(p)
                    if key not in marked:
                        continue
                    files = db.point_files(p.id)
                    d = Path(tmp) / str(p.id)
                    d.mkdir()
                    for name in ("InRelease", "Release", "Release.gpg"):
                        cs = files.get(f"{t.name}/{name}")
                        if cs is not None and store.has(cs):
                            shutil.copyfile(store.path(cs), d / name)
                    verdict = _signature(d, keyring)
                    if verdict == "verified":
                        db.delete_meta(key)
                    elif is_bad(verdict) and not verdict.endswith(UNKNOWN_SIGNER):   # not just the wrong key given
                        db.set_meta(key, verdict)
                    out.append((st.label, f"{suite_of(t)} {day(p.date)}", verdict))
    return out


# ── adopted originals ────────────────────────────────────────────────────────

_ORIGINAL = "adopted_from:"


@dataclass(frozen=True)
class Original:
    path: Path
    stamp: str             # when it was adopted
    present: bool
    files: int
    frees: int             # bytes only it holds: what removing it gives back
    refused: list = field(default_factory=list)   # what wasn't adopted from it: lost with it


def _note_original(db, path: Path, stamp: str, refused: list) -> None:
    """A tree adopted from: when, and what of it was not adopted (lost with it)."""
    db.set_meta(_ORIGINAL + str(Path(path).resolve()), json.dumps({"stamp": stamp, "refused": refused}))


def record_original(home: Path, path: Path, stamp: str, refused: list | None = None) -> None:
    from mmw.site.db import SiteDB
    with SiteDB(home) as db:
        _note_original(db, path, stamp, refused or [])


def _recorded(value: str) -> tuple[str, list]:
    import json
    try:
        data = json.loads(value)
    except ValueError:
        return value, []
    return (data.get("stamp", ""), list(data.get("refused", []))) if isinstance(data, dict) else (value, [])


def originals(home: Path) -> list[Original]:
    """Every tree adopted from (not in place), with what removing it frees."""
    from mmw.site.db import SiteDB
    with SiteDB(home) as db:
        recorded = db.metas(_ORIGINAL)
    return [_original(Path(key[len(_ORIGINAL):]), value) for key, value in sorted(recorded.items())]


def _original(path: Path, value: str) -> Original:
    """One recorded tree: whether it is here, and what removing it frees."""
    stamp, refused = _recorded(value)
    if not path.is_dir():
        return Original(path, stamp, False, 0, 0, refused)
    files = _files(path)
    return Original(path, stamp, True, len(files),
                    sum(st.st_size for st in files.values() if st.st_nlink == 1), refused)


def _holds_a_mirror(path: Path) -> Path | None:
    """A mirror's own directory (a root's `.mmw/site` or store) or another
    filesystem mounted inside `path`, if there is one."""
    for dirpath, dirnames, _files_here in os.walk(path, followlinks=False):
        d = Path(dirpath)
        if d.name == ".mmw" and ({"site", "store"} & set(dirnames)) and d.parent != path:
            return d.parent
        if d != path and os.path.ismount(d):
            return d
    if (path / ".mmw" / "site").exists() or (path / ".mmw" / "store").exists():
        return path
    return None


def remove_original(home: Path, path: Path, other_roots: list[Path] = ()) -> int:
    """Delete an adopted tree — only one adoption recorded, never a root of
    this mirror (or `other_roots`), inside one or holding one, nor a tree
    holding any mirror at all. The bytes it freed."""
    from mmw.site.lock import SiteLock
    path = Path(path).resolve()
    from mmw.site.db import SiteDB
    with SiteLock(home):                          # checked beside no adopt recording a tree
        found = _removable(home, path, other_roots)
    if found.present:
        shutil.rmtree(path)                       # a big tree takes a while: never holding the lock
    with SiteLock(home), SiteDB(home) as db:
        db.delete_meta(_ORIGINAL + str(path))
    return found.frees


def original(home: Path, path: Path) -> Original | None:
    """One recorded tree, by its path — nothing else is walked."""
    from mmw.site.db import SiteDB
    path = Path(path).resolve()
    with SiteDB(home) as db:
        value = db.get_meta(_ORIGINAL + str(path))
    return None if value is None else _original(path, value)


def _removable(home: Path, path: Path, other_roots) -> Original:
    from mmw.site.home import load_site
    found = original(home, path)
    if found is None:
        raise ValueError(f"{path} is not an adopted tree — `mmw site adopted` lists them")
    for rp in [Path(r.path).resolve() for r in load_site(home).roots] + [Path(p).resolve() for p in other_roots]:
        if path == rp or rp in path.parents or path in rp.parents:
            raise ValueError(f"{path} is, is inside or holds {rp}, a root of this mirror — not removing it")
    if found.present:
        held = _holds_a_mirror(path)
        if held is not None:
            raise ValueError(f"{path} holds a mirror or a mounted filesystem ({held}) — not removing it")
    return found
