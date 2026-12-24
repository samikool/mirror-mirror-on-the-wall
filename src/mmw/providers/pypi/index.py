"""pypi.org's index, cached incrementally under the mirror.

The PEP 691 root listing carries each project's `_last-serial`; a project
page is refetched only when its serial moved. Pages are committed a batch at
a time, so a stopped first sync (about 917k pages) keeps what it read and the
next run continues from there. PEP 658 core metadata is cached by its sha256:
the body (read once more by the sync, so it is never downloaded twice) and,
apart, the only two headers the closure reads — a small table that stays in
RAM where the bodies (about 4 GB for all of PyPI) would be read from disk.
"""
import json
import posixpath
import sqlite3
import tempfile
import threading
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.parser import HeaderParser
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from packaging.tags import Tag
from packaging.utils import (InvalidSdistFilename, InvalidWheelFilename, canonicalize_name,
                             parse_sdist_filename, parse_wheel_filename)
from packaging.version import InvalidVersion

from mmw.core import disk_io
from mmw.core.disk_io import DiskStats, Lane
from mmw.core.disk_io.writer import BatchWriter
from mmw.core.http import is_web_page, json_answer, network_error, retrying_client
from mmw.providers.absent import LeftOut

SIMPLE_URL = "https://pypi.org/simple/"
ACCEPT = "application/vnd.pypi.simple.v1+json"
CACHE_DIR = "pypi-cache"   # under mirror_dir
FILES_HOST = "files.pythonhosted.org"
# A listing may drop at most this many projects, or this share of the cache.
MAX_DROP = 100
MAX_DROP_FRACTION = 0.01
USER_AGENT = "mmw (+https://github.com/samikool/mirror-mirror-on-the-wall)"
SCHEMA_VERSION = 1   # 1: `requires` holds the parsed headers of every cached body


def _client() -> httpx.Client:
    return retrying_client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT})


@dataclass(frozen=True, slots=True)
class DistFile:
    project: str            # canonical name
    filename: str
    url: str
    sha256: str
    size: int
    version: str
    kind: str               # "wheel" | "sdist"
    requires_python: str | None
    yanked: bool | str               # True, or PyPI's reason string
    metadata_sha256: str | None
    upload_time: str | None = None   # PEP 700

    @property
    def repo_path(self) -> str:
        return "files.pythonhosted.org/" + urlsplit(self.url).path.lstrip("/")

    @property
    def wheel_tags(self) -> frozenset[Tag]:
        return _wheel_tags(self.filename) if self.kind == "wheel" else frozenset()

    def _row(self) -> list:
        return [self.filename, self.url, self.sha256, self.size, self.version, self.kind,
                self.requires_python, self.yanked, self.metadata_sha256, self.upload_time]


@lru_cache(maxsize=1 << 18)
def _wheel_tags(filename: str) -> frozenset[Tag]:
    # By name, not per object: the closure rebuilds DistFiles from the cache
    # on every lookup, and parsing tags dominated its time.
    return parse_wheel_filename(filename)[3]


def _yanked(value) -> bool | str:
    """PEP 592/691: false, true, or a reason string (which means yanked)."""
    if isinstance(value, str):
        return value or True
    return bool(value)


def _metadata_hash(entry: dict) -> str | None:
    for key in ("core-metadata", "data-dist-info-metadata"):
        value = entry.get(key)
        if isinstance(value, dict) and value.get("sha256"):
            return value["sha256"]
    return None


def parse_core_metadata(body: bytes) -> tuple[list[str], list[str]]:
    """(Requires-Dist lines, Provides-Extra names) of a core metadata body."""
    headers = HeaderParser().parsestr(body.decode("utf-8", errors="replace"))
    return headers.get_all("Requires-Dist") or [], headers.get_all("Provides-Extra") or []


def _file_url_ok(url: str) -> bool:
    """Files are served at their upstream path, so only a clean
    files.pythonhosted.org path is accepted: anything else would alias another
    host into this tree, or be refused later and sink the unit's commit."""
    from mmw.core.downloader import is_safe_repo_path   # downloader imports the providers
    parts = urlsplit(url)
    path = parts.path.lstrip("/")
    return (parts.scheme == "https" and parts.hostname == FILES_HOST and path.startswith("packages/")
            and posixpath.normpath(path) == path and is_safe_repo_path(path))


def _parse_entry(project: str, entry: dict) -> DistFile | None:
    filename = entry.get("filename", "")
    digest = (entry.get("hashes") or {}).get("sha256")
    if filename.endswith(".whl"):
        version, kind = parse_wheel_filename(filename)[1], "wheel"
    elif filename.endswith((".tar.gz", ".zip")):
        version, kind = parse_sdist_filename(filename)[1], "sdist"
    else:
        return None
    if not digest or not isinstance(entry.get("url"), str) or not _file_url_ok(entry["url"]):
        return None
    return DistFile(
        project=project, filename=filename, url=entry["url"], sha256=digest,
        size=int(entry.get("size") or 0), version=str(version), kind=kind,
        requires_python=entry.get("requires-python") or None,
        yanked=_yanked(entry.get("yanked")), metadata_sha256=_metadata_hash(entry),
        upload_time=entry.get("upload-time") or None)


def parse_project(name: str, body: dict) -> tuple[list[DistFile], int]:
    """Wheels and sdists from one PEP 691 project page, and how many entries
    were skipped (eggs, installers, names or versions that do not parse,
    malformed entries, URLs off files.pythonhosted.org). A bad entry costs
    that entry, never the project or the resolve."""
    if not isinstance(body, dict) or not isinstance(body.get("files", []), list):
        return [], 0
    project = canonicalize_name(name)
    files, skipped = [], 0
    for entry in body.get("files", []):
        try:
            f = _parse_entry(project, entry)
        except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion,
                AttributeError, TypeError, ValueError):
            f = None
        if f is None:
            skipped += 1
        else:
            files.append(f)
    return files, skipped


class IndexCache:
    """`{mirror_dir}/pypi-cache/index.sqlite`, or in memory without a mirror."""

    def __init__(self, mirror_dir: Path | None):
        if mirror_dir is None:
            target = ":memory:"
        else:
            disk_io.ops.mkdir(Path(mirror_dir) / CACHE_DIR, parents=True, exist_ok=True)
            target = str(Path(mirror_dir) / CACHE_DIR / "index.sqlite")
        # One connection behind one lock, as for the pool database: its reads
        # measured fastest on a single connection (4 connections 0.54x, 8
        # connections 0.31x on the HDD).
        self.unread: set[str] = set()       # projects whose page this resolve couldn't read
        self.absent = LeftOut()             # files PyPI lists and doesn't have, or has wrong (`providers.absent`)
        self.passed_over: dict[str, DistFile] = {}      # those of them its pages still list, by URL
        self._used = {"requires": set(), "build_requires": set()}
        self._lock = threading.Lock()
        self._db = sqlite3.connect(target, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        fresh = self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'projects'").fetchone() is None
        self._db.executescript(
            "CREATE TABLE IF NOT EXISTS projects (name TEXT PRIMARY KEY, serial INTEGER, files BLOB);"
            "CREATE TABLE IF NOT EXISTS metadata (sha256 TEXT PRIMARY KEY, body BLOB);"
            "CREATE TABLE IF NOT EXISTS requires (sha256 TEXT PRIMARY KEY, deps TEXT) WITHOUT ROWID;"
            "CREATE TABLE IF NOT EXISTS build_requires (sha256 TEXT PRIMARY KEY, requires TEXT);")
        if fresh:
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            for table in self._used:
                if "last_use" not in {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN last_use INTEGER DEFAULT {int(time.time())}")
                    self._db.execute(f"CREATE INDEX {table}_age ON {table}(last_use)")

    def expire(self, selected=()) -> None:
        """Age bodies via their compact dependency rows, without rewriting blobs."""
        now = int(time.time())
        with self._lock, self._db:
            self._used["requires"].update(selected)
            for table, used in self._used.items():
                self._db.executemany(f"UPDATE {table} SET last_use=? WHERE sha256=? AND last_use < ?",
                                     ((now, sha, now - 86400) for sha in used))
            cutoff = now - 90 * 86400
            self._db.execute("DELETE FROM metadata WHERE sha256 IN "
                             "(SELECT sha256 FROM requires WHERE last_use < ?)", (cutoff,))
            for table in self._used:
                self._db.execute(f"DELETE FROM {table} WHERE last_use < ?", (cutoff,))
            for used in self._used.values():
                used.clear()

    def serials(self) -> dict[str, int]:
        with self._lock:
            return dict(self._db.execute("SELECT name, serial FROM projects"))

    def serial(self, name: str) -> int:
        with self._lock:
            row = self._db.execute("SELECT serial FROM projects WHERE name = ?", (name,)).fetchone()
        return (row[0] or 0) if row else 0

    def put_projects(self, rows: list[tuple[str, int, list[DistFile]]]) -> None:
        self._commit([("project", row) for row in rows])

    @contextmanager
    def writing(self):
        """A `BatchWriter` for one bulk write (a refresh, a metadata fetch):
        `submit(("project", (name, serial, files)))` or
        `submit(("metadata", (sha, body)))` ("requires": only what the body
        says is needed is kept), packed and committed in batches
        on its own thread so the fetching threads never wait on the database.
        Stopped — every row committed — on exit; a failed commit raises then."""
        # Bounded: fetch threads that outrun the commits wait for them instead
        # of holding every fetched body in memory.
        writer = BatchWriter(self._commit, name="mmw-pypi-index-writer", batch=1000,
                             maxsize=4000)
        try:
            yield writer
        finally:
            errors = writer.stop(timeout=None)      # every row lands before the caller reads
        if errors:
            raise RuntimeError(f"PyPI index cache: {errors[0]}")

    def _commit(self, items: list[tuple[str, tuple]]) -> None:
        projects = [(name, serial, zlib.compress(json.dumps([f._row() for f in files],
                                                            separators=(",", ":")).encode()))
                    for kind, (name, serial, files) in ((k, r) for k, r in items if k == "project")]
        bodies = [row for kind, row in items if kind == "metadata"]
        parsed = [(sha, json.dumps(parse_core_metadata(body), separators=(",", ":")))
                  for sha, body in (row for kind, row in items if kind != "project")]
        with self._lock, self._db:
            if projects:
                self._db.executemany("INSERT OR REPLACE INTO projects VALUES (?, ?, ?)", projects)
            if bodies:
                self._db.executemany("INSERT OR REPLACE INTO metadata VALUES (?, ?)", bodies)
            if parsed:
                self._db.executemany("INSERT OR REPLACE INTO requires VALUES (?, ?, ?)",
                                     ((sha, deps, int(time.time())) for sha, deps in parsed))

    def drop_projects(self, names: list[str]) -> None:
        with self._lock, self._db:
            self._db.executemany("DELETE FROM projects WHERE name = ?", [(n,) for n in names])

    def files(self, name: str) -> list[DistFile]:
        with self._lock:
            row = self._db.execute("SELECT files FROM projects WHERE name = ?", (name,)).fetchone()
        return [] if row is None else self._decode(name, row[0])

    def _decode(self, name: str, blob: bytes) -> list[DistFile]:
        files = [DistFile(name, *r) for r in json.loads(zlib.decompress(blob))]
        if not self.absent:
            return files
        out = []
        for f in files:
            if self.absent.has(f.url, f.sha256):
                self.passed_over[f.url] = f
            else:
                out.append(f)
        return out

    def scan(self, batch: int = 500):
        """Every project with its files, in storage order: one front-to-back
        pass over the file instead of a seek per name — on a spinning disk the
        difference between minutes and hours for all of PyPI. Keyset-paged on
        rowid, so no cursor stays open across the caller's other queries."""
        last = 0
        while True:
            with self._lock:
                rows = self._db.execute(
                    "SELECT rowid, name, files FROM projects WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last, batch)).fetchall()
            if not rows:
                return
            for _rowid, name, blob in rows:
                yield name, self._decode(name, blob)
            last = rows[-1][0]

    def names(self) -> list[str]:
        with self._lock:
            return [n for (n,) in self._db.execute("SELECT name FROM projects ORDER BY name")]

    def metadata(self, sha: str) -> bytes | None:
        """A cached core metadata body — for the sync's copy, not the closure."""
        with self._lock:
            row = self._db.execute("SELECT body FROM metadata WHERE sha256 = ?", (sha,)).fetchone()
            if row:
                self._used["requires"].add(sha)
        return row[0] if row else None

    def metadata_order(self, shas) -> dict[str, int]:
        """{sha: its body's place in the file} for the cached ones — reading
        bodies in this order is one forward pass, not a seek each."""
        wanted = list(dict.fromkeys(s for s in shas if s))
        found: dict[str, int] = {}
        with self._lock:
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                found.update(self._db.execute(
                    f"SELECT sha256, rowid FROM metadata WHERE sha256 IN ({','.join('?' * len(chunk))})", chunk))
        return found

    def requires(self, sha: str) -> tuple[list[str], list[str]] | None:
        """(Requires-Dist, Provides-Extra) of a cached body, without reading it."""
        with self._lock:
            row = self._db.execute("SELECT deps, last_use FROM requires WHERE sha256 = ?", (sha,)).fetchone()
            if row and row[1] < time.time() - 86400:
                self._used["requires"].add(sha)
        return None if row is None else tuple(json.loads(row[0]))

    def missing_metadata(self, shas) -> set[str]:
        """Which of `shas` the cache does not hold — by key, never reading a body."""
        wanted = list(dict.fromkeys(s for s in shas if s))
        have: set[str] = set()
        with self._lock:
            for start in range(0, len(wanted), 500):
                chunk = wanted[start:start + 500]
                rows = self._db.execute(
                    f"SELECT sha256, last_use FROM requires WHERE sha256 IN ({','.join('?' * len(chunk))})", chunk)
                yesterday = time.time() - 86400
                for sha, last_use in rows:
                    have.add(sha)
                    if last_use < yesterday:
                        self._used["requires"].add(sha)
        return set(wanted) - have

    def put_metadata(self, rows: list[tuple[str, bytes]]) -> None:
        self._commit([("metadata", row) for row in rows])

    def backfill_requires(self, *, say=None, stop_event=None, batch: int = 2000) -> bool:
        """Parse the bodies a cache from before `requires` holds — once, in
        storage order. False when stopped (the next resolve starts over)."""
        with self._lock:
            if self._db.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
                return True
            total = self._db.execute("SELECT max(rowid) FROM metadata").fetchone()[0] or 0
        last = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                return False
            with self._lock:
                rows = self._db.execute("SELECT rowid, sha256, body FROM metadata WHERE rowid > ? "
                                        "ORDER BY rowid LIMIT ?", (last, batch)).fetchall()
            if not rows:
                break
            parsed = [(sha, json.dumps(parse_core_metadata(body), separators=(",", ":")))
                      for _rowid, sha, body in rows]
            with self._lock, self._db:
                self._db.executemany("INSERT OR REPLACE INTO requires VALUES (?, ?, ?)",
                                     ((sha, deps, int(time.time())) for sha, deps in parsed))
            last = rows[-1][0]
            if say:
                say(f"PyPI metadata: indexing dependencies {last:,}/{total:,}")
        with self._lock:
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return True

    def build_requires(self, sha: str):
        """An sdist's cached `BuildRequires`, or None."""
        from mmw.providers.pypi.build import BuildRequires
        with self._lock:
            self._used["build_requires"].add(sha)
            row = self._db.execute("SELECT requires FROM build_requires WHERE sha256 = ?", (sha,)).fetchone()
        return None if row is None else BuildRequires(**json.loads(row[0]))

    def put_build_requires(self, sha: str, found) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO build_requires VALUES (?, ?, ?)",
                             (sha, json.dumps({"requires": found.requires, "note": found.note}), int(time.time())))

    def close(self) -> None:
        with self._lock:
            self._db.close()


@dataclass
class RefreshResult:
    fetched: int = 0
    removed: int = 0
    failed: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)      # answered with a page older than the listing
    gone: list[str] = field(default_factory=list)       # listed, and answered with 404 twice running
    skipped_files: int = 0
    stopped: bool = False
    refused: str | None = None     # the listing looked broken; nothing was changed


def _fetch_page(client: httpx.Client, name: str):
    """(files, skipped, the page's own serial or 0) for a project page; None
    for one that isn't there."""
    resp = client.get(f"{SIMPLE_URL}{name}/", headers={"Accept": ACCEPT})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    body = json_answer(resp.content)
    if not isinstance(body, dict) or not isinstance(body.get("files"), list):
        raise ValueError("the answer isn't a project page")
    meta = body.get("meta")
    return (*parse_project(name, body), int((meta if isinstance(meta, dict) else {}).get("_last-serial") or 0))


def refresh(cache: IndexCache, client_factory, *, threads: int, say=None, stop_event=None,
            batch: int = 1000) -> RefreshResult:
    """Bring the cache up to PyPI's current serials. Unchanged projects are
    not requested; a failed page keeps its previous row (and old serial, so
    the next refresh retries it).

    A row's serial is the one its page states, not the listing's: a page that
    a cache served late is read again next time. A listed project whose page
    is a 404 has failed, once; the second time running it is believed, and the
    project has no files. Its serial, negative meanwhile, keeps it asked for."""
    result = RefreshResult()
    with client_factory() as client:
        resp = client.get(SIMPLE_URL, headers={"Accept": ACCEPT})
        resp.raise_for_status()
        listed = {canonicalize_name(p["name"]): int(p.get("_last-serial") or 0)
                  for p in json_answer(resp.content).get("projects", [])}
        have = cache.serials()
        gone = [n for n in have if n not in listed]
        if len(gone) > MAX_DROP and len(gone) > MAX_DROP_FRACTION * len(have):
            # PyPI removes a handful of projects a day, never a large share:
            # a listing like this is truncated or empty, not real.
            result.refused = (f"PyPI's project listing would remove {len(gone)} of {len(have)} cached "
                              "projects; refusing it as truncated — the previous state is kept")
            return result
        if gone:
            cache.drop_projects(gone)
            result.removed = len(gone)
        # (A page newer than the listing, read last time, is no reason to read it again.)
        todo = sorted(n for n, serial in listed.items() if have.get(n, -1) < max(serial, 0))

        def one(name):
            try:
                return name, _fetch_page(client, name), None
            except (httpx.HTTPError, ValueError) as e:
                return name, None, e

        with ThreadPoolExecutor(max(1, threads)) as pool, cache.writing() as writer:
            for start in range(0, len(todo), batch):
                if stop_event is not None and stop_event.is_set():
                    result.stopped = True
                    break
                for name, page, error in pool.map(one, todo[start:start + batch]):
                    if error is not None:
                        result.failed.append(name)
                        continue
                    before = have.get(name, 0)
                    if page is None:
                        again = before < 0
                        (result.gone if again else result.failed).append(name)
                        writer.submit(("project", (name, -max(1, listed[name]), [] if again else cache.files(name))))
                        continue
                    files, skipped, serial = page
                    if 0 < serial < listed[name]:
                        result.stale.append(name)
                        if serial < before:         # older even than what is here
                            continue
                    result.skipped_files += skipped
                    writer.submit(("project", (name, serial or listed[name], files)))
                    result.fetched += 1
                if say:
                    say(f"PyPI index: {start + len(todo[start:start + batch])}/{len(todo)} changed projects")
    return result


def refresh_projects(cache: IndexCache, names, client_factory, *, threads: int,
                     stop_event=None) -> RefreshResult:
    """Fetch the named project pages now, whatever their cached serial — the
    requirements flow needs only these, current with what uv just resolved,
    and never the 917k-project listing."""
    result = RefreshResult()
    names = sorted(set(names))
    with client_factory() as client:

        def one(name):
            if stop_event is not None and stop_event.is_set():
                return name, None, "stopped"
            try:
                return name, _fetch_page(client, name) or ([], 0, 0), None
            except (httpx.HTTPError, ValueError) as e:
                return name, None, e

        rows = []
        with ThreadPoolExecutor(max(1, threads)) as pool:
            for name, page, error in pool.map(one, names):
                if error is not None:
                    result.failed.append(name)
                    result.stopped = result.stopped or error == "stopped"
                    continue
                files, skipped, serial = page
                if 0 < serial < cache.serial(name):         # a cache served an older page than the one here
                    result.stale.append(name)
                    continue
                result.skipped_files += skipped
                rows.append((name, serial, files))
        cache.put_projects(rows)
        result.fetched = len(rows)
    return result


# At most this many wheels are read for metadata the server doesn't have: more
# is a proxy that passes no `.metadata` on, and would download PyPI twice.
WHEELS_READ = 100


def _metadata_in_wheel(client: httpx.Client, f: DistFile) -> tuple[bytes, bool] | None:
    """(the METADATA of the wheel itself, is it the one PyPI states?). Where it
    isn't, the wheel has to be the one PyPI states: what installs goes by it."""
    digest = sha256()
    try:
        with tempfile.TemporaryFile() as tmp:
            with client.stream("GET", f.url) as resp:
                resp.raise_for_status()
                for chunk in resp.iter_bytes(1 << 16):
                    tmp.write(chunk)
                    digest.update(chunk)
            with zipfile.ZipFile(tmp) as wheel:
                for name in wheel.namelist():
                    if name.count("/") == 1 and name.endswith(".dist-info/METADATA"):
                        body = wheel.read(name)
                        stated = sha256(body).hexdigest() == f.metadata_sha256
                        return (body, stated) if stated or digest.hexdigest() == f.sha256 else None
    except (httpx.HTTPError, OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):
        pass
    return None


def fetch_metadata(cache: IndexCache, files: list[DistFile], client_factory, *, threads: int,
                   say=None, stop_event=None, unreadable: set | None = None) -> list[str]:
    """Cache the PEP 658 core metadata of `files` (one request per distinct,
    not-yet-cached hash). What the server doesn't have, or has with other bytes
    than stated, is read from the wheel.
    Returns one line per failure, and adds the (project, version) of every
    file whose metadata is still missing to `unreadable`."""
    missing = cache.missing_metadata(f.metadata_sha256 for f in files)
    wanted: dict[str, DistFile] = {}
    for f in files:
        if f.metadata_sha256 in missing and f.metadata_sha256 not in wanted:
            wanted[f.metadata_sha256] = f
    failures: list[str] = []
    if not wanted:
        return failures
    with client_factory() as client:

        wheels = threading.BoundedSemaphore(WHEELS_READ)        # a count, never given back

        def one(f: DistFile):
            if stop_event is not None and stop_event.is_set():
                return f, None, "stopped"
            try:
                resp = client.get(f.url + ".metadata")
                unlike = resp.is_success and sha256(resp.content).hexdigest() != f.metadata_sha256
                if (resp.status_code in (404, 410) or unlike and not is_web_page(resp.content)) \
                        and wheels.acquire(blocking=False) and (found := _metadata_in_wheel(client, f)) is not None:
                    return f, found, None
                resp.raise_for_status()
            except httpx.HTTPError as e:
                return f, None, network_error(e)
            if unlike:
                return f, None, "core metadata does not match its sha256"
            return f, (resp.content, True), None

        # A bounded window, not every request up front: all of PyPI is 600k
        # bodies, and a pool.map over them held every response at once. A
        # network-sized lane; `ordered_map` is the same contract as a disk one.
        lane = Lane(max(1, threads), "pypi-metadata", DiskStats(), "network")
        said = time.monotonic()
        try:
            with cache.writing() as writer:
                for done, (_f, outcome) in enumerate(lane.ordered_map(one, wanted.values()), start=1):
                    if isinstance(outcome, Exception):
                        raise outcome
                    if say and time.monotonic() - said >= 1.0:
                        said = time.monotonic()
                        say(f"PyPI metadata: fetching the requirements of new releases — "
                            f"{done:,}/{len(wanted):,}")
                    f, found, error = outcome
                    if error is not None:
                        failures.append(f"{f.filename}: {error}")
                        continue
                    body, stated = found
                    # (A body that isn't the stated one is only read for what the release needs.)
                    writer.submit(("metadata" if stated else "requires", (f.metadata_sha256, body)))
        finally:
            lane.close()
    if unreadable is not None and failures:
        missing = cache.missing_metadata(wanted)
        unreadable.update((f.project, f.version) for f in files if f.metadata_sha256 in missing)
    if say:
        say(f"PyPI metadata: {len(wanted) - len(failures):,} fetched"
            + (f", {len(failures):,} failed" if failures else ""))
    return failures
