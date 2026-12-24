"""The site database: every repository version this site was sent, what
each repository serves, the network-level files, and any switch left
halfway. One file in the site's home.

The home lives on a share, often NFS: no WAL (it needs shared memory a
network filesystem cannot give), and exclusion is the site lock's job, not
SQLite's. Paths and checksums are stored once and shared, as the pool's
snapshot tables do — consecutive versions are nearly identical.
"""
import contextlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

from mmw.site.tracks import PointDraft

DB_FILE = "site.db"

# Raise it with every change to SCHEMA or to the columns `_initialize_schema`
# adds: a database at an older version gets them on its next open, one at this
# version is not looked at (tests/test_acceptance_findings.py holds the two together).
SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS paths (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS blobs (id INTEGER PRIMARY KEY, checksum TEXT NOT NULL UNIQUE,
                                  size INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL, label TEXT NOT NULL,
    digest TEXT NOT NULL, stamp TEXT NOT NULL, snap_label TEXT,
    UNIQUE (repo, number));
CREATE TABLE IF NOT EXISTS version_files (
    version INTEGER NOT NULL, path INTEGER NOT NULL, blob INTEGER NOT NULL,
    PRIMARY KEY (version, path)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_version_files_blob ON version_files(blob, version);
CREATE TABLE IF NOT EXISTS repos (
    repo TEXT PRIMARY KEY, label TEXT NOT NULL, bases TEXT NOT NULL DEFAULT '[]',
    serving INTEGER, held INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS network_files (path TEXT PRIMARY KEY, blob INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_network_files_blob ON network_files(blob);
CREATE TABLE IF NOT EXISTS switches (
    repo TEXT PRIMARY KEY, from_version INTEGER, to_version INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT 'pkg');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deleted (repo TEXT NOT NULL, number INTEGER NOT NULL, stamp TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS site_layers (
    repo TEXT PRIMARY KEY, signing TEXT NOT NULL DEFAULT 'upstream', key TEXT,
    contents INTEGER NOT NULL DEFAULT 0, drop_valid_until INTEGER NOT NULL DEFAULT 0);
-- What a site layer changes in one version of a repository: path → blob
-- ('' = not served). Keyed by the layer's inputs digest.
CREATE TABLE IF NOT EXISTS overlays (
    repo TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL, path TEXT NOT NULL,
    checksum TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (repo, version, digest, path)) WITHOUT ROWID;
-- Timelines: a track is one upstream Release stream of a repository (a
-- suite's dists/ dir, a flat base) or "" for files no Release claims; a
-- point is one Release of it (ident: its digest), dated by its Date:. A
-- stub (held = 0) keeps its file list, not its files. A version is a
-- state: one chosen point per track, listed in versions.points.
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY, repo TEXT NOT NULL, name TEXT NOT NULL,
    origin TEXT, label TEXT, suite TEXT, codename TEXT,
    pinned INTEGER, previous INTEGER,
    UNIQUE (repo, name));
CREATE TABLE IF NOT EXISTS track_networks (
    track INTEGER NOT NULL, network TEXT NOT NULL, present INTEGER NOT NULL,
    PRIMARY KEY (track, network)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS points (
    id INTEGER PRIMARY KEY, track INTEGER NOT NULL, ident TEXT NOT NULL, date TEXT NOT NULL,
    stamp TEXT NOT NULL, snap_label TEXT, held INTEGER NOT NULL DEFAULT 1,
    UNIQUE (track, ident));
CREATE TABLE IF NOT EXISTS point_files (
    point INTEGER NOT NULL, path INTEGER NOT NULL, blob INTEGER NOT NULL,
    PRIMARY KEY (point, path)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_point_files_blob ON point_files(blob, point);
-- What this far side has sent each other network (its export ledger):
-- written once a bundle is complete, so the next one sends only newer points.
CREATE TABLE IF NOT EXISTS exports (
    target TEXT NOT NULL, repo TEXT NOT NULL, ident TEXT NOT NULL, stamp TEXT NOT NULL,
    files TEXT NOT NULL DEFAULT '',            -- the digest of the files it went with
    PRIMARY KEY (target, repo, ident)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS applied (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, previous TEXT, kind TEXT NOT NULL,
    applied_at TEXT NOT NULL);
"""


@dataclass(frozen=True)
class VersionInfo:
    id: int
    repo: str
    number: int
    label: str
    digest: str
    stamp: str
    snap_label: str | None


@dataclass(frozen=True)
class TrackInfo:
    id: int
    repo: str
    name: str                 # the Release's dir, or "" for files no Release claims
    suite: str | None
    codename: str | None
    pinned: int | None        # a point id
    previous: int | None      # the point served before the current one
    gone: bool = False        # all contributing networks dropped it; served only if pinned
    origin: str | None = None
    label: str | None = None
    keep: str | None = None   # this suite's own history setting (else the site's)
    lag: str | None = None    # this suite's own lag: "Nd", "none" (else the site's)
    recipe: str | None = None  # kept combined: `mmw.site.recipe.Recipe` as JSON
    networks: tuple[str, ...] = ()   # who sends it now (`ops.history` fills it in)


@dataclass(frozen=True)
class PointInfo:
    id: int
    track: int
    ident: str
    date: str                 # YYYYMMDDTHHMMSSZ, the Release's Date: (else arrival)
    stamp: str                # the bundle that first brought it
    snap_label: str | None
    held: bool                # False: a stub — its file list, not its files
    bundle: str | None = None  # the bundle that brought it here (`bundle_key`); None: not known

    @property
    def waiting(self) -> bool:
        """Part of another point's Release, waiting for its missing files
        (`tracks.waiting_ident`): never served as it is."""
        from mmw.site.tracks import WAITING_PREFIX
        return self.ident.startswith(WAITING_PREFIX)


@dataclass(frozen=True)
class SiteLayer:
    repo: str
    signing: str              # upstream | resign | unsigned
    key: str | None
    contents: bool
    drop_valid_until: bool


@dataclass(frozen=True)
class RepoState:
    repo: str
    label: str
    bases: list[str]
    serving: VersionInfo | None
    held: bool
    root: str | None = None      # the root it is placed in; None: the primary
    merge_from: str | None = None  # status: older repository of an interrupted merge into this one
    merge_label: str | None = None  # status: and its label
    merge_gating: bool = True       # status: older not yet forgotten (False: only the last steps are left)
    moving_in: str | None = None    # status: the root a move is bringing it from, not finished
    aliases: tuple[str, ...] = ()   # other keys it arrives under: the same archive at another address


STARTED = "adoption-started"   # meta: this root's repositories are a conversion's, cleared when it completes


CLASHES = "clashes:"           # meta key prefix; + a repository → what its suites disagree on, as served
ALIAS = "alias:"               # meta key prefix; + a key a repository arrives under → its key here


def bundle_key(created: str, network: str | None) -> str:
    """One applied bundle's name: two networks can make one in the same second."""
    return f"{created} {network or ''}".strip()


class SiteDBDamaged(ValueError, sqlite3.DatabaseError):
    """The site database is damaged — a refusal naming it and the fix, still
    the DatabaseError it was to code that catches SQLite's errors."""


def unreadable(home: Path, e: sqlite3.Error) -> ValueError:
    """A site database SQLite can't use, as a refusal naming it and the fix."""
    if isinstance(e, SiteDBDamaged):
        return e
    path = Path(home) / DB_FILE
    if isinstance(e, sqlite3.OperationalError):           # locked, unopenable, failing disk: it may be fine
        return ValueError(f"can't use the site database {path} ({e}) — check its disk and permissions, "
                          "then run the command again")
    return SiteDBDamaged(f"the site database {path} is damaged ({e}) — restore it from a backup, or move it "
                         "aside and adopt the served trees again (mmw site adopt PATH)")


def disk_full(e: BaseException) -> bool:
    """No room, or no quota, left — from a file's write or SQLite's."""
    import errno
    if isinstance(e, OSError):
        return e.errno in (errno.ENOSPC, errno.EDQUOT)
    return isinstance(e, sqlite3.OperationalError) and "disk is full" in str(e)


def error_words(e: BaseException) -> str:
    """How any refusal is said — the CLI, an ssh root's relay and the TUI
    alike. An SQLite error is said with its fix; anything else as it is."""
    if disk_full(e):
        from mmw.site.space import full_places
        where = getattr(e, "filename", None) or ", ".join(full_places())
        return ("the disk is full" + (f" ({where})" if where else "") +
                " — free space there, then run the command again")
    if isinstance(e, sqlite3.Error) and not isinstance(e, ValueError):     # a named one says itself
        if type(e) in (sqlite3.OperationalError, sqlite3.DatabaseError):     # a disk, a lock, a permission
            return f"the site database failed ({e}) — check its disk and permissions, then run the command again"
        # Integrity, programming, interface and the rest: no disk or permission mends them — mmw's own mistake.
        return (f"mmw hit an internal database error ({type(e).__name__}: {e}) — this is a bug in mmw, not your "
                "disk: please report it with the command you ran and this message")
    from mmw.core.words import words
    return words(e).strip("'\"")


def _guard(conn, call, *args):
    """`call`, its damage ("database disk image is malformed" — plain
    DatabaseError, whichever later query first reads the bad page) named."""
    try:
        return call(*args)
    except sqlite3.DatabaseError as e:
        if type(e) is sqlite3.DatabaseError:
            raise unreadable(conn.home, e) from e
        raise


class _Cursor(sqlite3.Cursor):
    def execute(self, *args):
        return _guard(self.connection, super().execute, *args)

    def executemany(self, *args):
        return _guard(self.connection, super().executemany, *args)

    def fetchone(self):
        return _guard(self.connection, super().fetchone)

    def fetchmany(self, *args):
        return _guard(self.connection, super().fetchmany, *args)

    def fetchall(self):
        return _guard(self.connection, super().fetchall)

    def __next__(self):
        return _guard(self.connection, super().__next__)


class _Connection(sqlite3.Connection):
    """The site database's connection: damage found by any query is the
    named refusal (`unreadable`), wherever the CLI or the TUI says it."""
    home: Path

    def cursor(self, factory=_Cursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters):
        return self.cursor().executemany(sql, parameters)

    def executescript(self, script):
        return _guard(self, super().executescript, script)

    def commit(self):
        return _guard(self, super().commit)


class SiteDB:
    # Set by an in-place conversion's session: the repositories it makes are
    # the conversion's own, so they keep its marker (`_add_repo_row`).
    converting = False
    # Set while a bundle's points are imported: `bundle_key` of the bundle,
    # recorded with each point it brings, in the same transaction.
    bringing: str | None = None

    def __init__(self, home: Path):
        self.home = Path(home)                   # site layers live beside the database
        self._conn = sqlite3.connect(Path(home) / DB_FILE, factory=_Connection)
        self._conn.home = self.home
        try:
            self._conn.execute("PRAGMA foreign_keys=OFF")
            if self._conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                self._conn.execute("PRAGMA journal_mode=DELETE")
            if self._conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                with self._transaction():
                    self._initialize_schema()
        except sqlite3.DatabaseError as e:
            self._conn.close()
            if type(e) is not sqlite3.DatabaseError:       # SQLite's own word, named already, or not damage
                raise
            raise unreadable(home, e) from e                      # not a database, or a damaged one
        except BaseException:
            self._conn.close()
            raise

    @contextlib.contextmanager
    def _transaction(self):
        """What `with connection:` does — commit, or roll back on an error —
        through the wrapper: that one commits in C, so damage first seen at
        the commit would go unnamed."""
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):     # the failure that matters is the one being raised
                self._conn.rollback()
            raise

    def _initialize_schema(self) -> None:
        # First opens (e.g. status and adoption) may overlap. Reserve the
        # writer before inspecting or changing tables. executescript commits
        # a pending transaction, so BEGIN belongs in the script itself.
        self._conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        repo_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(repos)")}
        if "root" not in repo_cols:
            self._conn.execute("ALTER TABLE repos ADD COLUMN root TEXT")
        if "overlay" not in repo_cols:          # the site layer digest it serves, if any
            self._conn.execute("ALTER TABLE repos ADD COLUMN overlay TEXT")
        switch_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(switches)")}
        if "overlay" not in switch_cols:
            self._conn.execute("ALTER TABLE switches ADD COLUMN overlay TEXT")
        if "held" not in switch_cols:           # held afterwards, as begun (NULL: from before this was kept)
            self._conn.execute("ALTER TABLE switches ADD COLUMN held INTEGER")
        if "points" not in {r[1] for r in self._conn.execute("PRAGMA table_info(versions)")}:
            self._conn.execute("ALTER TABLE versions ADD COLUMN points TEXT")
        if "gone" not in {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN gone INTEGER NOT NULL DEFAULT 0")
        if "keep" not in {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN keep TEXT")
        if "lag" not in {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN lag TEXT")   # "Nd", "none", NULL: the site's
        if "recipe" not in {r[1] for r in self._conn.execute("PRAGMA table_info(tracks)")}:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN recipe TEXT")    # NULL: not kept combined
        # Completeness, once known: every file of the point is in the store
        # (NULL: not checked since its files or the store last changed).
        point_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(points)")}
        if "complete" not in point_cols:
            self._conn.execute("ALTER TABLE points ADD COLUMN complete INTEGER")
        # The slice a point covers ({"arches", "components"} as JSON), worked
        # out once — and again when its files grow (a widened or refilled
        # point). NULL: not yet.
        if "selection" not in point_cols:
            self._conn.execute("ALTER TABLE points ADD COLUMN selection TEXT")
        if "bundle" not in point_cols:          # the bundle that brought it (NULL: from before this was kept)
            self._conn.execute("ALTER TABLE points ADD COLUMN bundle TEXT")
        # When the bundle was made whose list of suites `present` is from.
        if "listed" not in {r[1] for r in self._conn.execute("PRAGMA table_info(track_networks)")}:
            self._conn.execute("ALTER TABLE track_networks ADD COLUMN listed TEXT")
        if "network" not in {r[1] for r in self._conn.execute("PRAGMA table_info(applied)")}:
            self._conn.execute("ALTER TABLE applied ADD COLUMN network TEXT")      # NULL: this mirror's own
        self._migrate_track_networks()
        self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _migrate_track_networks(self) -> None:
        if self.get_meta("track-networks"):
            return
        c = self._conn
        if c.execute("SELECT 1 FROM tracks LIMIT 1").fetchone():
            network = self.home_network()
            if network is not None:
                c.execute("INSERT OR IGNORE INTO track_networks (track, network, present) "
                          "SELECT id, ?, 1 - gone FROM tracks", (network,))
        c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('track-networks', '1')")

    def home_network(self) -> str | None:
        from mmw.site.home import load_site

        try:
            network = load_site(self.home).network
        except FileNotFoundError:
            network = None
        if network is None:
            recorded = json.loads(self.get_meta("settings") or "{}")
            network = (recorded.get("network") or {}).get("name")
        return network

    def __enter__(self) -> "SiteDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    # ── interning ────────────────────────────────────────────────────────────

    def _blob_id(self, checksum: str, size: int) -> int:
        c = self._conn
        # A size learnt later (the blob was missing when first listed) fills in the 0.
        c.execute("INSERT INTO blobs (checksum, size) VALUES (?, ?) ON CONFLICT(checksum) DO UPDATE "
                  "SET size = excluded.size WHERE blobs.size = 0 AND excluded.size > 0", (checksum, size))
        return c.execute("SELECT id FROM blobs WHERE checksum = ?", (checksum,)).fetchone()[0]

    def _path_id(self, path: str) -> int:
        c = self._conn
        c.execute("INSERT OR IGNORE INTO paths (path) VALUES (?)", (path,))
        return c.execute("SELECT id FROM paths WHERE path = ?", (path,)).fetchone()[0]

    # ── versions ─────────────────────────────────────────────────────────────

    _V = "id, repo, number, label, digest, stamp, snap_label"

    def add_version(self, repo: str, label: str, number: int, digest: str, stamp: str,
                    snap_label: str | None, bases: list[str],
                    rows: Iterable[tuple[str, str, int]], *, commit: bool = True) -> int:
        """Record a version and its (path, checksum, size) rows. The same
        repository and number with the same digest is the version already
        here; with a different one it is refused."""
        found = self.version(repo, number)
        if found is not None:
            if found.digest != digest:
                from mmw.site.versionref import day
                raise ValueError(f"{label} as of {day(found.stamp)} in the destination root "
                                 f"({self.home.parent.parent}) differs from the one being moved in — it already "
                                 "holds another version under that date, and nothing was switched (what was copied stays); "
                                 "mmw site verify --points on the destination root shows whether its copy is damaged "
                                 "(a point it lists as differing or missing); a copy that checks clean there "
                                 "means that root already serves a different repository under that name, "
                                 "so leave the repository where it is")
            return found.id
        c = self._conn
        try:
            vid = c.execute("INSERT INTO versions (repo, number, label, digest, stamp, snap_label) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (repo, number, label, digest, stamp, snap_label)).lastrowid
            c.executemany("INSERT INTO version_files (version, path, blob) VALUES (?, ?, ?)",
                          [(vid, self._path_id(p), self._blob_id(cs, size)) for p, cs, size in rows])
            self._add_repo_row(repo, label, bases)
            if commit:
                c.commit()
        except BaseException:
            c.rollback()
            raise
        return vid

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def _version_rows(self, where: str, args: tuple) -> list[VersionInfo]:
        return [VersionInfo(*r) for r in self._conn.execute(
            f"SELECT {self._V} FROM versions {where}", args).fetchall()]

    def version(self, repo: str, number: int) -> VersionInfo | None:
        found = self._version_rows("WHERE repo = ? AND number = ?", (repo, number))
        return found[0] if found else None

    def version_by_id(self, version_id: int) -> VersionInfo | None:
        found = self._version_rows("WHERE id = ?", (version_id,))
        return found[0] if found else None

    def versions(self, repo: str) -> list[VersionInfo]:
        """Newest number first."""
        return self._version_rows("WHERE repo = ? ORDER BY number DESC", (repo,))

    def version_files(self, version_id: int) -> dict[str, str]:
        return dict(self._conn.execute(
            "SELECT p.path, b.checksum FROM version_files f JOIN paths p ON p.id = f.path "
            "JOIN blobs b ON b.id = f.blob WHERE f.version = ?", (version_id,)).fetchall())

    def delete_version(self, version_id: int) -> None:
        c = self._conn
        # Remembered, so "as of a bundle" can tell a deleted version from one never here.
        c.execute("INSERT INTO deleted (repo, number, stamp) SELECT repo, number, stamp FROM versions "
                  "WHERE id = ?", (version_id,))
        c.execute("DELETE FROM version_files WHERE version = ?", (version_id,))
        c.execute("DELETE FROM overlays WHERE version = ?", (version_id,))
        c.execute("DELETE FROM versions WHERE id = ?", (version_id,))
        c.commit()

    def _files_changed(self, point_id: int) -> None:
        """A point already here got other files under the same id: whatever was
        built from it (its dated trees) is out of date."""
        self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                           (f"files-changed:{int(point_id)}", str(time.time_ns())))

    def files_changed(self, point_id: int) -> str:
        """When this point's files last changed after it was added; '' if never."""
        return self.get_meta(f"files-changed:{int(point_id)}") or ""

    def _forget_changes(self, point_ids) -> None:
        """Drop the cached `changes:<before>:<after>` texts that name a deleted
        point: ids are reused, and a new point must not show an old one's."""
        for pid in point_ids:
            self._conn.execute("DELETE FROM meta WHERE key = ?", (f"files-changed:{int(pid)}",))
            self._conn.execute("DELETE FROM meta WHERE key LIKE ? OR key LIKE ?",
                               (f"changes:%:{int(pid)}", f"changes:{int(pid)}:%"))

    def drop_repo(self, repo: str) -> None:
        """Forget a repository here, every version of it (it moved to another root)."""
        c = self._conn
        for (vid,) in c.execute("SELECT id FROM versions WHERE repo = ?", (repo,)).fetchall():
            c.execute("DELETE FROM version_files WHERE version = ?", (vid,))
        c.execute("DELETE FROM versions WHERE repo = ?", (repo,))
        c.execute("DELETE FROM repos WHERE repo = ?", (repo,))
        for (tid,) in c.execute("SELECT id FROM tracks WHERE repo = ?", (repo,)).fetchall():
            for prefix in ("unmatched", "unverified", "release-unchecked", "brought", "combined"):     # its points' marks go with them
                c.execute("DELETE FROM meta WHERE key LIKE ?", (f"{prefix}:{tid}:%",))
        self._forget_changes(pid for (pid,) in c.execute(
            "SELECT p.id FROM points p JOIN tracks t ON t.id = p.track WHERE t.repo = ?", (repo,)).fetchall())
        c.execute("DELETE FROM point_files WHERE point IN (SELECT p.id FROM points p JOIN tracks t "
                  "ON t.id = p.track WHERE t.repo = ?)", (repo,))
        c.execute("DELETE FROM points WHERE track IN (SELECT id FROM tracks WHERE repo = ?)", (repo,))
        c.execute("DELETE FROM track_networks WHERE track IN (SELECT id FROM tracks WHERE repo = ?)", (repo,))
        c.execute("DELETE FROM tracks WHERE repo = ?", (repo,))
        c.execute("DELETE FROM overlays WHERE repo = ?", (repo,))        # its site layer went with it
        c.execute("DELETE FROM site_layers WHERE repo = ?", (repo,))
        c.execute("DELETE FROM meta WHERE key = ?", (f"hold:{repo}",))
        c.execute("DELETE FROM meta WHERE key LIKE ? || '%' AND value = ?", (ALIAS, repo))
        c.execute("DELETE FROM meta WHERE key = ?", (f"{CLASHES}{repo}",))
        foreign = json.loads(self.get_meta("foreign_mirrors") or "{}")
        if foreign.pop(repo, None) is not None:                         # nor is it deployed here any more
            if foreign:
                c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('foreign_mirrors', ?)",
                          (json.dumps(foreign, sort_keys=True),))
            else:                                   # none left: the site's own nginx serves, as before any
                c.execute("DELETE FROM meta WHERE key = 'foreign_mirrors'")
        c.commit()

    # ── tracks and points ────────────────────────────────────────────────────

    _T = "id, repo, name, suite, codename, pinned, previous, gone, origin, label, keep, lag, recipe"
    _P = "id, track, ident, date, stamp, snap_label, held, bundle"

    def rename_repo(self, old: str, new: str, label: str, bases: list[str]) -> None:
        """File repository `old` (its timeline, versions, layer, state) under
        `new` — a repository adopted before its network named it."""
        import json
        c = self._conn
        try:
            c.execute("UPDATE repos SET repo = ?, label = ?, bases = ? WHERE repo = ?",
                      (new, label, json.dumps(bases), old))
            for table in ("versions", "tracks", "switches", "deleted", "site_layers", "overlays", "exports"):
                c.execute(f"UPDATE {table} SET repo = ? WHERE repo = ?", (new, old))
            c.execute("UPDATE versions SET label = ? WHERE repo = ?", (label, new))
            c.execute("UPDATE meta SET value = ? WHERE key LIKE ? || '%' AND value = ?", (new, ALIAS, old))
            for prefix in ("hold:", "moving_in:", "moved:", "local-repo:", CLASHES):
                if c.execute("SELECT 1 FROM meta WHERE key = ?", (prefix + old,)).fetchone():
                    c.execute("DELETE FROM meta WHERE key = ?", (prefix + new,))      # a stale one gives way
                    c.execute("UPDATE meta SET key = ? WHERE key = ?", (prefix + new, prefix + old))
            foreign = json.loads(self.get_meta("foreign_mirrors") or "{}")
            if old in foreign:
                foreign[new] = foreign.pop(old)
                c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('foreign_mirrors', ?)",
                          (json.dumps(foreign, sort_keys=True),))
            c.commit()
        except BaseException:
            c.rollback()
            raise

    def rebase_repo(self, repo: str, old_base: str, new_base: str) -> None:
        """Move `repo`'s timeline from `old_base` to `new_base`: its tracks
        and every point's files are re-prefixed (checksums are unchanged — a
        Release never names its host), and it is served at `new_base` from
        its next switch. Its versions keep the paths they were served at."""
        import json
        from mmw.core.repos import rebase_files
        old, new = old_base.strip("/"), new_base.strip("/")
        c = self._conn
        try:
            for tid, name in c.execute("SELECT id, name FROM tracks WHERE repo = ?", (repo,)).fetchall():
                if name == old or name.startswith(old + "/"):
                    c.execute("UPDATE tracks SET name = ? WHERE id = ?", (new + name[len(old):], tid))
            points = [r[0] for r in c.execute("SELECT p.id FROM points p JOIN tracks t ON t.id = p.track "
                                              "WHERE t.repo = ?", (repo,))]
            for pid in points:
                files = self.point_files(pid)
                moved = rebase_files(files, old, new)
                point = self.point(pid)
                marked = self.unmatched(point)
                if marked:
                    c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                              (self.unmatched_key(point), json.dumps(rebase_files(marked, old, new), sort_keys=True)))
                if moved == files:
                    continue
                c.execute("DELETE FROM point_files WHERE point = ?", (pid,))
                c.executemany("INSERT INTO point_files (point, path, blob) SELECT ?, ?, id FROM blobs "
                              "WHERE checksum = ?", [(pid, self._path_id(p), cs) for p, cs in moved.items()])
                c.execute("UPDATE points SET complete = NULL, selection = NULL WHERE id = ?", (pid,))
                self._files_changed(pid)
            row = c.execute("SELECT bases FROM repos WHERE repo = ?", (repo,)).fetchone()
            if row is not None:
                bases = [new if b == old else b for b in json.loads(row[0])]
                c.execute("UPDATE repos SET bases = ? WHERE repo = ?", (json.dumps(bases), repo))
            foreign = json.loads(self.get_meta("foreign_mirrors") or "{}")
            if repo in foreign:
                for unit in foreign[repo]:
                    if unit.get("source_url", "").rstrip("/").endswith(old):
                        unit["source_url"] = f"https://{new}/"
                c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('foreign_mirrors', ?)",
                          (json.dumps(foreign, sort_keys=True),))
            c.commit()
        except BaseException:
            c.rollback()
            raise

    def ensure_track(self, repo: str, name: str, fields: dict[str, str], *, commit: bool = True) -> int:
        c = self._conn
        c.execute("INSERT INTO tracks (repo, name, origin, label, suite, codename) VALUES (?, ?, ?, ?, ?, ?) "
                  "ON CONFLICT(repo, name) DO UPDATE SET origin = coalesce(excluded.origin, origin), "
                  "label = coalesce(excluded.label, label), suite = coalesce(excluded.suite, suite), "
                  "codename = coalesce(excluded.codename, codename)",
                  (repo, name, fields.get("Origin"), fields.get("Label"), fields.get("Suite"),
                   fields.get("Codename")))
        tid = c.execute("SELECT id FROM tracks WHERE repo = ? AND name = ?", (repo, name)).fetchone()[0]
        if commit:
            c.commit()
        return tid

    def tracks(self, repo: str) -> list[TrackInfo]:
        return [TrackInfo(*r[:7], bool(r[7]), *r[8:13]) for r in self._conn.execute(
            f"SELECT {self._T} FROM tracks WHERE repo = ? ORDER BY name", (repo,)).fetchall()]

    def track(self, track_id: int) -> TrackInfo | None:
        row = self._conn.execute(f"SELECT {self._T} FROM tracks WHERE id = ?", (track_id,)).fetchone()
        return TrackInfo(*row[:7], bool(row[7]), *row[8:13]) if row else None

    def set_present(self, repo: str, names: set[str], *, network: str, created: str | None = None,
                    follows: bool = False, commit: bool = True) -> bool:
        """Record a network's selection, retiring tracks only after all
        contributors drop them. `created`: when the bundle that says so was
        made. One older than the list taken last changes nothing (False),
        whenever it arrives — unless it `follows` that one by its own word (a
        connected side whose clock was set back)."""
        c = self._conn
        tracks = c.execute("SELECT id, name FROM tracks WHERE repo = ?", (repo,)).fetchall()
        latest = c.execute("SELECT MAX(n.listed) FROM track_networks n JOIN tracks t ON t.id = n.track "
                           "WHERE t.repo = ? AND n.network = ?", (repo, network)).fetchone()[0]
        older = bool(created and latest and created < latest and not follows)
        if older:                        # a suite only the older list has was gone by the newer one
            c.executemany("INSERT OR IGNORE INTO track_networks (track, network, present, listed) VALUES (?, ?, 0, ?)",
                          [(tid, network, latest) for tid, name in tracks if name in names])
        else:
            c.execute("UPDATE track_networks SET present = 0, listed = ? WHERE network = ? "
                      "AND track IN (SELECT id FROM tracks WHERE repo = ?)", (created, network, repo))
            c.executemany("INSERT INTO track_networks (track, network, present, listed) VALUES (?, ?, 1, ?) "
                          "ON CONFLICT (track, network) DO UPDATE SET present = excluded.present, "
                          "listed = excluded.listed",
                          [(tid, network, created) for tid, name in tracks if name in names])
        # Tracks with no contributors keep their existing flag. A networkless
        # legacy site can have a retired track with no network to credit.
        self._update_track_retirement(repo)
        if commit:
            c.commit()
        return not older

    def repo_networks(self, repo: str) -> set[str]:
        """The networks that send some suite of the repository now."""
        return {n for (n,) in self._conn.execute(
            "SELECT DISTINCT n.network FROM track_networks n JOIN tracks t ON t.id = n.track "
            "WHERE t.repo = ? AND n.present = 1", (repo,))}

    def set_track_networks(self, track: int, networks: Iterable[str], created: str | None) -> None:
        """Say of one track who sends it (no one: it retires)."""
        c = self._conn
        c.execute("UPDATE track_networks SET present = 0, listed = ? WHERE track = ?", (created, track))
        c.executemany("INSERT INTO track_networks (track, network, present, listed) VALUES (?, ?, 1, ?) "
                      "ON CONFLICT (track, network) DO UPDATE SET present = 1, listed = excluded.listed",
                      [(track, n, created) for n in networks])
        self._update_track_retirement(self.track(track).repo)
        c.commit()

    def _update_track_retirement(self, repo: str) -> None:
        self._conn.execute(
            "UPDATE tracks SET gone = NOT EXISTS (SELECT 1 FROM track_networks "
            "WHERE track = tracks.id AND present = 1) WHERE repo = ? "
            "AND EXISTS (SELECT 1 FROM track_networks WHERE track = tracks.id)", (repo,))

    def restore_legacy_selection(self, repo: str, names: set[str], *, network: str | None) -> None:
        """Preserve the selection of the last version when converting a pre-timeline site."""
        with self._transaction() as c:
            tracks = c.execute("SELECT id, name FROM tracks WHERE repo = ?", (repo,)).fetchall()
            if network is None:
                c.executemany("UPDATE tracks SET gone = ? WHERE id = ?",
                              ((int(name not in names), tid) for tid, name in tracks))
            else:
                c.executemany("INSERT INTO track_networks (track, network, present) VALUES (?, ?, ?) "
                              "ON CONFLICT (track, network) DO UPDATE SET present = excluded.present",
                              ((tid, network, int(name in names)) for tid, name in tracks))
                self._update_track_retirement(repo)

    def brought(self, track: int, network: str) -> str | None:
        """The ident of the newest point `network` brought of a track."""
        return self.get_meta(f"brought:{track}:{network}")

    def note_brought(self, point: int, network: str) -> None:
        """`network` brought this point: its newest, unless a newer one is here."""
        p = self.point(point)
        had = self.brought(p.track, network)
        if any(q.ident == had and (q.date, q.stamp) > (p.date, p.stamp) for q in self.points(p.track)):
            return
        self.set_meta(f"brought:{p.track}:{network}", p.ident)

    def newest_brought(self, track: int) -> dict[str, str]:
        """network → the ident of the newest point it brought of a track."""
        prefix = f"brought:{track}:"
        return {k[len(prefix):]: v for k, v in self.metas(prefix).items()}

    def note_bundle(self, point: int, bundle: str, *, commit: bool = True) -> None:
        """The bundle a point carried over from elsewhere came in, unless one is noted."""
        self._conn.execute("UPDATE points SET bundle = ? WHERE id = ? AND bundle IS NULL", (bundle, point))
        if commit:
            self._conn.commit()

    def track_networks(self, track: int) -> dict[str, int]:
        return dict(self._conn.execute("SELECT network, present FROM track_networks WHERE track = ?", (track,)))

    def track_listed(self, track: int) -> dict[str, str]:
        """network → when the bundle was made that its word on the track is from."""
        return dict(self._conn.execute("SELECT network, listed FROM track_networks WHERE track = ? "
                                       "AND listed IS NOT NULL", (track,)))

    def restore_track_presence(self, track: int, networks: dict[str, int], gone: bool, *,
                               listed: dict[str, str] | None = None, commit: bool = True) -> None:
        """Restore a track's contribution history after moving it to a new root."""
        c = self._conn
        try:
            c.execute("DELETE FROM track_networks WHERE track = ?", (track,))
            c.executemany("INSERT INTO track_networks (track, network, present, listed) VALUES (?, ?, ?, ?)",
                          ((track, network, int(bool(present)), (listed or {}).get(network))
                           for network, present in networks.items()))
            c.execute("UPDATE tracks SET gone = ? WHERE id = ?", (int(gone), track))
            if commit:
                c.commit()
        except BaseException:
            c.rollback()
            raise

    def known_complete(self, point_id: int) -> bool:
        row = self._conn.execute("SELECT complete FROM points WHERE id = ?", (point_id,)).fetchone()
        return bool(row and row[0])

    def set_complete(self, point_id: int | None, complete: bool | None) -> None:
        """Remember a point complete (None: forget — `point_id` None: every point)."""
        value = None if complete is None else int(complete)
        if point_id is None:
            self._conn.execute("UPDATE points SET complete = ?", (value,))
        else:
            self._conn.execute("UPDATE points SET complete = ? WHERE id = ?", (value, point_id))
        self._conn.commit()

    def _point(self, row) -> PointInfo:
        return PointInfo(*row[:6], bool(row[6]), row[7])

    def import_point(self, track_id: int, draft, sizes: dict[str, int], stamp: str,
                     snap_label: str | None, *, commit: bool = True,
                     available=None) -> tuple[int, str]:
        """Add `draft` (a `mmw.site.tracks.PointDraft`) to the track: "new";
        "same" when that Release is here with these files; "widened" when it
        gained files (another selection of the same Release); "refilled" for
        a stub brought back; "repaired" when every clashing path was marked
        unmatched and the incoming file is the one its Release promised (or
        the point is a deleted stub whose mark names its Release, not a file)
        (the mark clears; `available(checksum)`, when given, must say the file is
        here or arriving); "kept:<path>" when a path it has comes with another
        checksum — this mirror's copy stays, any extra files are added.

        With `available`, files that aren't here never spoil a point that can
        be served. Part of a Release that arrives with files missing waits
        beside a complete point of it, as a point of its own (that one is
        returned); a point that isn't complete takes the files of a part that
        arrives whole, and what it had waits; a deleted point takes the files
        it is brought back with. What waits joins once it is all here
        (`join_waiting`)."""
        c = self._conn
        row = c.execute(f"SELECT {self._P} FROM points WHERE track = ? AND ident = ?",
                        (track_id, draft.ident)).fetchone()
        try:
            if row is None:
                pid = c.execute("INSERT INTO points (track, ident, date, stamp, snap_label, bundle) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                (track_id, draft.ident, draft.date, stamp, snap_label, self.bringing)).lastrowid
                self._add_point_files(pid, draft.files, sizes)
                status = "new"
            else:
                point = self._point(row)
                if available is not None and draft.ident.startswith("release:"):
                    waits = self._keep_apart(point, draft, sizes, stamp, available)
                    if waits is not None:
                        if commit:
                            c.commit()
                        return waits
                pid, have = point.id, self.point_files(point.id)
                marked = self.unmatched(point)
                clashing = {p: cs for p, cs in sorted(draft.files.items()) if p in have and have[p] != cs}
                # A mark holding a Release ident (not a checksum) is a wrong InRelease: a point
                # deleted here (a stub) and brought again takes the file list it arrives with.
                wrong = not point.held and any(v.startswith("release:") for v in marked.values())
                repair = bool(clashing) and (wrong or all(marked.get(p) == cs for p, cs in clashing.items())) \
                    and all(available is None or available(cs) for cs in clashing.values())
                kept = next(iter(clashing), None) if clashing and not repair else None
                extra = {p: cs for p, cs in draft.files.items() if p not in have}
                self._add_point_files(pid, extra, sizes)
                if repair:
                    for p, cs in clashing.items():
                        c.execute("UPDATE point_files SET blob = ? WHERE point = ? AND path = ?",
                                  (self._blob_id(cs, sizes.get(cs, 0)), pid, self._path_id(p)))
                    left = {p: cs for p, cs in marked.items() if p not in clashing}
                    key = self.unmatched_key(point)
                    if left:
                        c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                                  (key, json.dumps(left, sort_keys=True)))
                    else:
                        c.execute("DELETE FROM meta WHERE key = ?", (key,))
                if extra or repair or not point.held:          # its files grew: worked out again
                    c.execute("UPDATE points SET complete = NULL, selection = NULL WHERE id = ?", (pid,))
                    self._files_changed(pid)
                if draft.ident.startswith("content:") and stamp > point.stamp:
                    # Files no Release dates: the same content arriving again
                    # is that content now — it moves to the front of its track.
                    c.execute("UPDATE points SET date = ?, stamp = ?, bundle = ? WHERE id = ?",
                              (draft.date, stamp, self.bringing, pid))
                if not point.held:
                    c.execute("UPDATE points SET held = 1 WHERE id = ?", (pid,))
                    status = "refilled"
                elif repair:
                    status = "repaired"
                elif kept is not None:
                    status = f"kept:{kept}"
                else:
                    status = "widened" if extra else "same"
            if commit:
                c.commit()
        except BaseException:
            c.rollback()
            raise
        return pid, status

    def _keep_apart(self, point: PointInfo, draft, sizes, stamp: str, available) -> tuple[int, str] | None:
        """`import_point`'s rule for files that aren't here, before the draft
        is added to `point`: the waiting point the draft became instead, or
        None — `point` made ready to take it."""
        from dataclasses import replace

        from mmw.site.tracks import waiting_ident
        have = self.point_files(point.id)
        kept = point.held and self.known_complete(point.id)
        lacks = set() if kept else {p for p, cs in have.items() if not available(cs)}
        rest = {p: cs for p, cs in have.items() if p not in draft.files}
        whole = all(available(cs) for cs in draft.files.values())
        beside = replace(draft, ident=waiting_ident(draft.ident))
        waiting = self.point_by_ident(point.track, beside.ident)
        if waiting is not None and not waiting.held:        # deleted here: it takes what comes now
            self._drop_point_files(waiting.id, self.point_files(waiting.id))
        if point.held and not lacks:
            if all(available(cs) for p, cs in draft.files.items() if p not in have):
                return None
            # What it has of them can still mend it; the part itself waits.
            _, status = self.import_point(point.track, replace(draft, files={p: draft.files[p] for p in have
                                                                             if p in draft.files}),
                                          sizes, stamp, None, commit=False, available=available)
            pid, _ = self.import_point(point.track, beside, sizes, stamp, None, commit=False)
            return pid, status if status.startswith("kept:") else "new"
        if point.held and not (whole and lacks & rest.keys()):
            return None                                  # incomplete either way; or the draft brings what it lacks
        wrong = any(v.startswith("release:") for v in self.unmatched(point).values())
        going = set(rest) if lacks & rest.keys() else set()
        if point.held:
            self.import_point(point.track, replace(beside, files=have), self.blob_sizes(have.values()),
                              point.stamp, None, commit=False)
        elif not wrong:                                  # a deleted point's own copies are gone with it
            going |= {p for p in lacks if draft.files.get(p, have[p]) != have[p]}
        self._drop_point_files(point.id, going)
        self.mark_unmatched(point, {}, commit=False)
        return None

    def _drop_point_files(self, pid: int, paths) -> None:
        if not paths:
            return
        self._conn.executemany("DELETE FROM point_files WHERE point = ? AND path = ?",
                               [(pid, self._path_id(p)) for p in paths])
        self._conn.execute("UPDATE points SET complete = NULL, selection = NULL WHERE id = ?", (pid,))
        self._files_changed(pid)

    def add_files(self, point_id: int, files: dict[str, str]) -> None:
        """Files a point here should have had: added, whatever was built from
        the point (its dated tree) made again."""
        self._add_point_files(point_id, files, self.blob_sizes(files.values()))
        self._conn.execute("UPDATE points SET complete = NULL, selection = NULL WHERE id = ?", (point_id,))
        self._files_changed(point_id)
        self._conn.commit()

    def join_waiting(self, track_id: int, available) -> int:
        """Each part of a Release whose files are all here now joins the
        point it waited beside. How many did."""
        from mmw.site.tracks import waiting_ident
        points = self.points(track_id, stubs=True)
        beside = {waiting_ident(p.ident): p for p in points if not p.waiting}
        joined = 0
        for w in points:
            point = beside.get(w.ident)
            if not w.waiting or not w.held or point is None:
                continue
            files = self.point_files(w.id)
            if not all(available(cs) for cs in files.values()):
                continue
            have = self.point_files(point.id)
            try:
                if point.held and not all(available(cs) for cs in have.values()):
                    # The point lost files meanwhile: the whole part is served, the point's own waits.
                    for pid, takes in ((point.id, files), (w.id, have)):
                        self._drop_point_files(pid, self.point_files(pid))
                        self._add_point_files(pid, takes, self.blob_sizes(takes.values()))
                        self.mark_unmatched(self.point(pid), {}, commit=False)
                    self._conn.commit()
                    continue
                self.reident_point(w.id, point.ident, available=available)
            except BaseException:
                self._conn.rollback()
                raise
            joined += 1
        return joined

    def reident_point(self, point_id: int, ident: str, *, date: str | None = None,
                      commit: bool = True, clashes: list[str] | None = None, available=None) -> int:
        """Name a point `ident` (its marks go with it; dated `date` when
        given — that Release's Date:). When its track already
        has a point of `ident`, the point joins that one as a second recording
        of it would (`import_point`; a stub's files are not here, so a held
        point takes none of them), dated by the older arrival, named, pinned
        and served in its place. That point's id, else `point_id`. A path the
        two have with different checksums stays as that point has it; each is
        appended to `clashes`. `available`: as `import_point` takes it."""
        from mmw.site.tracks import waiting_ident
        c = self._conn
        point = self.point(point_id)
        if point is None or point.ident == ident:
            return point_id
        into = self.point_by_ident(point.track, ident)
        old_keys = {kind: f"{kind}:{point.track}:{point.ident}"
                    for kind in ("unmatched", "unverified", "release-unchecked")}
        try:
            for old, new in ((point.ident, ident), (waiting_ident(point.ident), waiting_ident(ident))):
                c.execute("UPDATE meta SET value = ? WHERE key LIKE ? AND value = ?",
                          (new, f"brought:{point.track}:%", old))
            if into is None or self.point_by_ident(point.track, waiting_ident(ident)) is None:
                c.execute("UPDATE points SET ident = ? WHERE track = ? AND ident = ?",      # what waits beside it
                          (waiting_ident(ident), point.track, waiting_ident(point.ident)))
            if into is None:
                c.execute("UPDATE points SET ident = ?, date = COALESCE(?, date) WHERE id = ?",
                          (ident, date, point_id))
                for kind, key in old_keys.items():
                    c.execute("UPDATE meta SET key = ? WHERE key = ?", (f"{kind}:{point.track}:{ident}", key))
            else:
                files = self.point_files(point_id)
                if point.held or not into.held:
                    draft = PointDraft(point.track, ident, into.date, {}, files)
                    _, status = self.import_point(point.track, draft, self.blob_sizes(files.values()), into.stamp,
                                                  None, commit=False, available=available)
                    if status.startswith("kept:") and clashes is not None:
                        clashes.append(status.split(":", 1)[1])
                    if not point.held:          # two stubs stay one stub
                        c.execute("UPDATE points SET held = 0 WHERE id = ?", (into.id,))
                c.execute("UPDATE points SET stamp = MIN(stamp, ?), snap_label = COALESCE(snap_label, ?) "
                          "WHERE id = ?", (point.stamp, point.snap_label, into.id))
                marked = self.unmatched(point)
                if marked:
                    self.mark_unmatched(self.point(into.id), marked, commit=False)
                for kind in ("unverified", "release-unchecked"):
                    c.execute("INSERT OR IGNORE INTO meta (key, value) SELECT ?, value FROM meta WHERE key = ?",
                              (f"{kind}:{point.track}:{ident}", old_keys[kind]))
                c.executemany("DELETE FROM meta WHERE key = ?", [(k,) for k in old_keys.values()])
                for col in ("pinned", "previous"):
                    c.execute(f"UPDATE tracks SET {col} = ? WHERE {col} = ?", (into.id, point_id))
                for vid, raw in c.execute("SELECT id, points FROM versions WHERE points IS NOT NULL").fetchall():
                    ids = json.loads(raw)
                    if point_id in ids:
                        self.set_state_points(vid, [into.id if p == point_id else p for p in ids], commit=False)
                c.execute("DELETE FROM point_files WHERE point = ?", (point_id,))
                c.execute("DELETE FROM points WHERE id = ?", (point_id,))
                self._forget_changes([point_id])
                point_id = into.id
            if commit:
                c.commit()
        except BaseException:
            c.rollback()
            raise
        return point_id

    @staticmethod
    def unmatched_key(point) -> str:
        """The meta key of a point's unmatched paths, by its track and ident."""
        return f"unmatched:{point.track}:{point.ident}"

    def unmatched(self, point) -> dict[str, str]:
        """{path: sha256 its Release promised} for files this point holds
        that differ from its Release."""
        raw = self.get_meta(self.unmatched_key(point))
        return json.loads(raw) if raw else {}

    def mark_unmatched(self, point, promised: dict[str, str], *, commit: bool = True) -> None:
        """Merge `promised` into the point's mark. Only a path the point holds
        with another checksum is marked; one it holds as promised is cleared."""
        held = self.point_files(point.id)
        merged = {**self.unmatched(point), **{p: cs for p, cs in promised.items() if p in held}}
        merged = {p: cs for p, cs in merged.items() if held.get(p) not in (None, cs)}
        key = self.unmatched_key(point)
        if merged:
            self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                               (key, json.dumps(merged, sort_keys=True)))
        else:
            self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        if commit:
            self._conn.commit()

    def _add_point_files(self, pid: int, files: dict[str, str], sizes: dict[str, int]) -> None:
        self._conn.executemany("INSERT INTO point_files (point, path, blob) VALUES (?, ?, ?)",
                               [(pid, self._path_id(p), self._blob_id(cs, sizes.get(cs, 0)))
                                for p, cs in files.items()])

    def points(self, track_id: int, *, stubs: bool = False, waiting: bool = True) -> list[PointInfo]:
        """Newest date first; one date's points (upstream re-published with
        the same Date) in the order they arrived, then by ident. `waiting`
        False: not the parts that wait beside a point for their files."""
        found = [self._point(r) for r in self._conn.execute(
            f"SELECT {self._P} FROM points WHERE track = ? {'' if stubs else 'AND held = 1'} "
            "ORDER BY date DESC, stamp DESC, id DESC", (track_id,)).fetchall()]   # then the later arrival
        return found if waiting else [p for p in found if not p.waiting]

    def point(self, point_id: int) -> PointInfo | None:
        row = self._conn.execute(f"SELECT {self._P} FROM points WHERE id = ?", (point_id,)).fetchone()
        return self._point(row) if row else None

    def point_files(self, point_id: int) -> dict[str, str]:
        return dict(self._conn.execute(
            "SELECT p.path, b.checksum FROM point_files f JOIN paths p ON p.id = f.path "
            "JOIN blobs b ON b.id = f.blob WHERE f.point = ?", (point_id,)).fetchall())

    def stub_point(self, point_id: int, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE points SET held = 0 WHERE id = ?", (point_id,))
        if commit:
            self._conn.commit()

    def set_snap_label(self, point_id: int, label: str | None) -> None:
        """Name a point (None: clear its name)."""
        self._conn.execute("UPDATE points SET snap_label = ? WHERE id = ?", (label, point_id))
        self._conn.commit()

    def set_track_keep(self, track_id: int, keep: str | None) -> None:
        self._conn.execute("UPDATE tracks SET keep = ? WHERE id = ?", (keep, track_id))
        self._conn.commit()

    def set_track_lag(self, track_id: int, lag: str | None) -> None:
        self._conn.execute("UPDATE tracks SET lag = ? WHERE id = ?", (lag, track_id))
        self._conn.commit()

    def set_recipe(self, track_id: int, recipe: str | None, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE tracks SET recipe = ? WHERE id = ?", (recipe, track_id))
        if commit:
            self._conn.commit()

    def put_combined(self, track_id: int, ident: str, date: str, stamp: str, files: dict[str, str],
                     sizes: dict[str, int], made: str, bundle: str | None = None) -> int:
        """A point combined here (`mmw.site.recipe`), with what it was made
        of; one of that ident already here takes these files and this date.
        Uncommitted: the recipe that made it goes in the same commit."""
        c = self._conn
        have = self.point_by_ident(track_id, ident)
        if have is None:
            pid = c.execute("INSERT INTO points (track, ident, date, stamp, bundle) VALUES (?, ?, ?, ?, ?)",
                            (track_id, ident, date, stamp, bundle)).lastrowid
        else:
            pid = have.id
            c.execute("DELETE FROM point_files WHERE point = ?", (pid,))
            c.execute("UPDATE points SET date = ?, stamp = ?, bundle = ?, held = 1, complete = NULL, "
                      "selection = NULL WHERE id = ?", (date, stamp, bundle, pid))
        self._add_point_files(pid, files, sizes)
        self._files_changed(pid)                # also when new: a forgotten point's id is used again
        self.set_meta(f"combined:{track_id}:{ident}", made, commit=False)
        return pid

    def forget_point(self, point_id: int, *, commit: bool = True) -> None:
        """A point made here, gone without a trace: no bundle would bring it
        again, so nothing needs its file list (`stub_point` keeps one)."""
        c, p = self._conn, self.point(point_id)
        c.execute("DELETE FROM meta WHERE key = ?", (f"combined:{p.track}:{p.ident}",))
        c.execute("DELETE FROM meta WHERE key = ?", (self.unmatched_key(p),))
        c.execute("DELETE FROM point_files WHERE point = ?", (point_id,))
        c.execute("DELETE FROM points WHERE id = ?", (point_id,))
        self._forget_changes([point_id])
        if commit:
            c.commit()

    def set_pin(self, track_id: int, point_id: int | None, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE tracks SET pinned = ? WHERE id = ?", (point_id, track_id))
        if commit:
            self._conn.commit()

    def set_previous(self, track_id: int, point_id: int | None, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE tracks SET previous = ? WHERE id = ?", (point_id, track_id))
        if commit:
            self._conn.commit()

    def point_selection(self, point_id: int) -> dict | None:
        row = self._conn.execute("SELECT selection FROM points WHERE id = ?", (point_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def set_point_selection(self, point_id: int, selection: dict) -> None:
        self._conn.execute("UPDATE points SET selection = ? WHERE id = ?", (json.dumps(selection), point_id))
        self._conn.commit()

    def point_sizes(self, point_id: int) -> tuple[int, int]:
        """(bytes its files take, bytes only it holds — what stubbing it frees
        once nothing served needs them)."""
        total = self._conn.execute(
            "SELECT COALESCE(SUM(b.size), 0) FROM blobs b WHERE b.id IN "
            "(SELECT blob FROM point_files WHERE point = ?)", (point_id,)).fetchone()[0]
        # Per blob of this point, an index lookup each — never a list of every
        # other point's, state's or network file (history asks this per point).
        only = self._conn.execute(
            "SELECT COALESCE(SUM(b.size), 0) FROM blobs b WHERE b.id IN "
            "(SELECT blob FROM point_files WHERE point = ?) "
            "AND NOT EXISTS (SELECT 1 FROM point_files f JOIN points p ON p.id = f.point "
            "                WHERE f.blob = b.id AND f.point != ? AND p.held = 1) "
            "AND NOT EXISTS (SELECT 1 FROM version_files v WHERE v.blob = b.id) "
            "AND NOT EXISTS (SELECT 1 FROM network_files n WHERE n.blob = b.id)",
            (point_id, point_id)).fetchone()[0]
        return total, only

    # ── states: one chosen point per track ───────────────────────────────────

    def state(self, repo: str, point_ids: list[int], digest: str | None = None) -> VersionInfo | None:
        where = "WHERE repo = ? AND points = ?"
        args = (repo, json.dumps(sorted(point_ids)))
        if digest is not None:
            where += " AND digest = ?"
            args += (digest,)
        found = self._version_rows(where, args)
        return found[0] if found else None

    def add_state(self, repo: str, label: str, bases: list[str], point_ids: list[int], digest: str,
                  stamp: str, snap_label: str | None, rows: Iterable[tuple[str, str, int]], *,
                  commit: bool = True) -> int:
        """A state and its materialised files, reused when both match."""
        found = self.state(repo, point_ids, digest)
        if found is not None:
            return found.id
        c = self._conn
        try:
            number = c.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM versions WHERE repo = ?",
                               (repo,)).fetchone()[0]
            vid = c.execute("INSERT INTO versions (repo, number, label, digest, stamp, snap_label, points) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (repo, number, label, digest, stamp, snap_label,
                             json.dumps(sorted(point_ids)))).lastrowid
            c.executemany("INSERT INTO version_files (version, path, blob) VALUES (?, ?, ?)",
                          [(vid, self._path_id(p), self._blob_id(cs, size)) for p, cs, size in rows])
            self._add_repo_row(repo, label, bases)
            if commit:
                c.commit()
        except BaseException:
            c.rollback()
            raise
        return vid

    def ensure_repo(self, repo: str, label: str, bases: list[str], *, commit: bool = True) -> None:
        self._add_repo_row(repo, label, bases)
        if commit:
            self._conn.commit()

    def _add_repo_row(self, repo: str, label: str, bases: list[str]) -> None:
        """The one place a repository row is written (its label and bases
        updated when it is here). A repository made here outside an in-place
        conversion ends a stopped conversion's claim on this root — in the
        same transaction, so a failed import keeps the claim."""
        c = self._conn
        new = c.execute("SELECT 1 FROM repos WHERE repo = ?", (repo,)).fetchone() is None
        c.execute("INSERT INTO repos (repo, label, bases) VALUES (?, ?, ?) ON CONFLICT(repo) "
                  "DO UPDATE SET label = excluded.label, bases = excluded.bases",
                  (repo, label, json.dumps(bases)))
        if new and not self.converting:
            c.execute("DELETE FROM meta WHERE key = ?", (STARTED,))

    def blob_sizes(self, checksums: Iterable[str]) -> dict[str, int]:
        wanted = sorted(set(checksums))
        out: dict[str, int] = {}
        for i in range(0, len(wanted), 500):
            chunk = wanted[i:i + 500]
            out.update(self._conn.execute(
                f"SELECT checksum, size FROM blobs WHERE checksum IN ({','.join('?' * len(chunk))})", chunk))
        return out

    def state_points(self, version_id: int) -> list[int]:
        row = self._conn.execute("SELECT points FROM versions WHERE id = ?", (version_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else []

    def set_state_points(self, version_id: int, point_ids: list[int], *, commit: bool = True) -> None:
        self._conn.execute("UPDATE versions SET points = ? WHERE id = ?",
                           (json.dumps(sorted(point_ids)), version_id))
        if commit:
            self._conn.commit()

    def drop_unused_states(self, repo: str) -> int:
        """Forget the states nothing serves or is switching between — their
        files are kept by their points. How many went."""
        c = self._conn
        keep = {r[0] for r in c.execute("SELECT serving FROM repos WHERE repo = ? AND serving IS NOT NULL",
                                        (repo,))}
        for f, t in c.execute("SELECT from_version, to_version FROM switches WHERE repo = ?", (repo,)):
            keep |= {v for v in (f, t) if v is not None}
        gone = [vid for (vid,) in c.execute("SELECT id FROM versions WHERE repo = ?", (repo,)) if vid not in keep]
        for vid in gone:
            c.execute("DELETE FROM version_files WHERE version = ?", (vid,))
            c.execute("DELETE FROM overlays WHERE version = ?", (vid,))
            c.execute("DELETE FROM versions WHERE id = ?", (vid,))
        c.commit()
        return len(gone)

    # ── the export ledger ────────────────────────────────────────────────────

    def exported(self, target: str, repo: str) -> dict[str, str]:
        """ident → the digest of the files it went with ('' if not known)."""
        return dict(self._conn.execute(
            "SELECT ident, files FROM exports WHERE target = ? AND repo = ?", (target, repo)))

    def record_export(self, target: str, rows: list, stamp: str) -> None:
        """`rows`: (repo, ident) or (repo, ident, files) — files a digest, or
        the point's {path: checksum} to digest."""
        from mmw.site.tracks import content_ident
        out = []
        for row in rows:
            repo, ident, files = (*row, "")[:3]
            out.append((target, repo, ident, stamp, content_ident(files) if isinstance(files, dict) else files))
        self._conn.executemany("INSERT OR REPLACE INTO exports (target, repo, ident, stamp, files) "
                               "VALUES (?, ?, ?, ?, ?)", out)
        self._conn.commit()

    def forget_export(self, target: str, stamp: str) -> None:
        """Undo one export's record (a bundle that never went): its points
        count as not sent there — they go again, never the other way."""
        self._conn.execute("DELETE FROM exports WHERE target = ? AND stamp = ?", (target, stamp))
        self._conn.commit()

    def _carry_tables(self) -> None:
        c = self._conn
        c.execute("CREATE TEMP TABLE IF NOT EXISTS export_going (id INTEGER PRIMARY KEY)")
        c.execute("CREATE TEMP TABLE IF NOT EXISTS export_before (id INTEGER PRIMARY KEY)")

    def carry_points(self, going: Iterable[int], before: Iterable[int]) -> None:
        """Note one repository's part of an export: the points `going`, and
        those that went `before` (their files don't go again). Kept in this
        connection's temporary tables, committed at once — never a long
        transaction holding the database while the export streams."""
        self._carry_tables()
        c = self._conn
        c.executemany("INSERT OR IGNORE INTO temp.export_going (id) VALUES (?)", ((i,) for i in going))
        c.executemany("INSERT OR IGNORE INTO temp.export_before (id) VALUES (?)", ((i,) for i in before))
        c.commit()

    def carried(self, chunk: int = 5000) -> Iterator[dict[str, int]]:
        """checksum → size of every file of the noted going points less the
        files of the points that went before, in checksum order, `chunk` at
        a time; then the notes are forgotten. Worked out by the database, so
        no set of every file is held here."""
        self._carry_tables()
        c = self._conn
        c.execute("CREATE TEMP TABLE IF NOT EXISTS export_carry "
                  "(checksum TEXT PRIMARY KEY, size INTEGER NOT NULL) WITHOUT ROWID")
        c.execute("DELETE FROM temp.export_carry")
        c.execute("INSERT OR IGNORE INTO temp.export_carry (checksum, size) "
                  "SELECT b.checksum, b.size FROM point_files f JOIN blobs b ON b.id = f.blob "
                  "WHERE f.point IN (SELECT id FROM temp.export_going) AND f.blob NOT IN "
                  "(SELECT g.blob FROM point_files g WHERE g.point IN (SELECT id FROM temp.export_before))")
        c.commit()
        after = ""
        while rows := c.execute("SELECT checksum, size FROM temp.export_carry WHERE checksum > ? "
                                "ORDER BY checksum LIMIT ?", (after, chunk)).fetchall():
            yield dict(rows)
            after = rows[-1][0]
        for table in ("export_going", "export_before", "export_carry"):
            c.execute(f"DELETE FROM temp.{table}")
        c.commit()

    def export_targets(self) -> list[str]:
        """Every network this site has sent to, the latest first."""
        return [r[0] for r in self._conn.execute(
            "SELECT target FROM exports GROUP BY target ORDER BY MAX(stamp) DESC, target")]

    def point_by_ident(self, track_id: int, ident: str) -> PointInfo | None:
        row = self._conn.execute(f"SELECT {self._P} FROM points WHERE track = ? AND ident = ?",
                                 (track_id, ident)).fetchone()
        return self._point(row) if row else None

    def metas(self, prefix: str) -> dict[str, str]:
        return dict(self._conn.execute("SELECT key, value FROM meta WHERE key LIKE ? || '%'",
                                       (prefix,)).fetchall())

    # ── what each repository serves ──────────────────────────────────────────

    def _state(self, row) -> RepoState:
        repo, label, bases, serving, held, root = row
        aliases = tuple(sorted(k[len(ALIAS):] for (k,) in self._conn.execute(
            "SELECT key FROM meta WHERE key LIKE ? || '%' AND value = ?", (ALIAS, repo))))
        return RepoState(repo, label, json.loads(bases),
                         self.version_by_id(serving) if serving is not None else None, bool(held), root,
                         aliases=aliases)

    def repo_state(self, repo: str) -> RepoState | None:
        row = self._conn.execute("SELECT repo, label, bases, serving, held, root FROM repos WHERE repo = ?",
                                 (repo,)).fetchone()
        return self._state(row) if row else None

    def repo_states(self) -> list[RepoState]:
        return [self._state(r) for r in self._conn.execute(
            "SELECT repo, label, bases, serving, held, root FROM repos ORDER BY lower(label)").fetchall()]

    def set_serving(self, repo: str, version_id: int, held: bool) -> None:
        self._conn.execute("UPDATE repos SET serving = ?, held = ? WHERE repo = ?",
                           (version_id, int(held), repo))
        self._conn.commit()

    def set_root(self, repo: str, root: str | None, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE repos SET root = ? WHERE repo = ?", (root, repo))
        if commit:
            self._conn.commit()

    def set_held(self, repo: str, held: bool) -> None:
        self._conn.execute("UPDATE repos SET held = ? WHERE repo = ?", (int(held), repo))
        self._conn.commit()

    # ── network-level files ──────────────────────────────────────────────────

    def network_files(self) -> dict[str, str]:
        return dict(self._conn.execute(
            "SELECT n.path, b.checksum FROM network_files n JOIN blobs b ON b.id = n.blob").fetchall())

    def set_network_files(self, rows: dict[str, str], sizes: dict[str, int]) -> None:
        c = self._conn
        try:
            c.execute("DELETE FROM network_files")
            c.executemany("INSERT INTO network_files (path, blob) VALUES (?, ?)",
                          [(p, self._blob_id(cs, sizes.get(cs, 0))) for p, cs in rows.items()])
            c.commit()
        except BaseException:
            c.rollback()
            raise

    # ── switches left halfway ────────────────────────────────────────────────

    def begin_switch(self, repo: str, from_id: int | None, to_id: int, overlay: str | None = None,
                     held: bool | None = None) -> None:
        self._conn.execute("INSERT OR REPLACE INTO switches (repo, from_version, to_version, phase, overlay, held) "
                           "VALUES (?, ?, ?, 'pkg', ?, ?)",
                           (repo, from_id, to_id, overlay, None if held is None else int(held)))
        self._conn.commit()

    def switch_held(self, repo: str) -> bool | None:
        """Whether the switch under way leaves the repository held (None: not said)."""
        row = self._conn.execute("SELECT held FROM switches WHERE repo = ?", (repo,)).fetchone()
        return None if row is None or row[0] is None else bool(row[0])

    def switch_overlay(self, repo: str) -> str | None:
        row = self._conn.execute("SELECT overlay FROM switches WHERE repo = ?", (repo,)).fetchone()
        return row[0] if row else None

    def switch_phase(self, repo: str, phase: str) -> None:
        self._conn.execute("UPDATE switches SET phase = ? WHERE repo = ?", (phase, repo))
        self._conn.commit()

    def end_switch(self, repo: str) -> None:
        self._conn.execute("DELETE FROM switches WHERE repo = ?", (repo,))
        self._conn.commit()

    def pending_switches(self) -> list[tuple[str, int | None, int, str]]:
        return [tuple(r) for r in self._conn.execute(
            "SELECT repo, from_version, to_version, phase FROM switches ORDER BY repo").fetchall()]

    # ── log, sizes, references ───────────────────────────────────────────────

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def delete_meta(self, key: str) -> None:
        self._conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        self._conn.commit()

    def delete_metas(self, keys) -> None:
        """Delete several meta keys in one commit."""
        self._conn.executemany("DELETE FROM meta WHERE key = ?", [(k,) for k in keys])
        self._conn.commit()

    def set_meta(self, key: str, value: str, *, commit: bool = True) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
        if commit:
            self._conn.commit()

    def record_applied(self, created: str, previous: str | None, kind: str, network: str | None = None) -> None:
        self._conn.execute("DELETE FROM meta WHERE key = ?", (STARTED,))   # applying ends any stopped conversion
        self._conn.execute("INSERT INTO applied (created, previous, kind, applied_at, network) VALUES (?, ?, ?, ?, ?)",
                           (created, previous, kind, time.strftime("%Y-%m-%dT%H:%M:%S"), network))
        self._conn.commit()

    def deleted_stamps(self, repo: str) -> list[str]:
        """The bundle stamps of a repository's versions deleted here."""
        old = [s for (s,) in self._conn.execute("SELECT stamp FROM deleted WHERE repo = ?", (repo,))]
        stubs = [s for (s,) in self._conn.execute(
            "SELECT p.stamp FROM points p JOIN tracks t ON t.id = p.track WHERE t.repo = ? AND p.held = 0",
            (repo,))]
        return old + [s for s in stubs if s not in old]

    def applied(self) -> list[tuple[str, str | None, str, str]]:
        """This mirror's own bundles, the last applied first (another
        network's are in `bundles` only)."""
        return [tuple(r) for r in self._conn.execute(
            "SELECT created, previous, kind, applied_at FROM applied WHERE network IS NULL OR network = ? "
            "ORDER BY id DESC", (self.home_network(),)).fetchall()]

    def bundles(self) -> list[dict]:
        """Every bundle applied here, whichever network's, in the order they
        were: {created, network, previous} — each once, when it first was."""
        home, out = self.home_network(), {}
        for created, previous, network in self._conn.execute(
                "SELECT created, previous, network FROM applied WHERE kind IN ('full', 'delta') ORDER BY id"):
            network = network or home or ""
            out.setdefault(bundle_key(created, network),
                           {"created": created, "network": network, "previous": previous})
        return list(out.values())

    def newest_taken(self, network: str) -> str | None:
        """When the newest of `network`'s bundles taken here was made."""
        return self.get_meta(f"newest-bundle:{network}") or max(
            (b["created"] for b in self.bundles() if b["network"] == network), default=None)

    def set_newest_taken(self, network: str, created: str) -> None:
        self.set_meta(f"newest-bundle:{network}", created)

    def version_sizes(self, version_id: int) -> tuple[int, int]:
        """(bytes the version's files take, bytes only it uses — what deleting
        it frees; network-level files count as used)."""
        total = self._conn.execute(
            "SELECT COALESCE(SUM(b.size), 0) FROM blobs b WHERE b.id IN "
            "(SELECT blob FROM version_files WHERE version = ?)", (version_id,)).fetchone()[0]
        only = self._conn.execute(
            "SELECT COALESCE(SUM(b.size), 0) FROM blobs b WHERE b.id IN "
            "(SELECT blob FROM version_files WHERE version = ?) "
            "AND b.id NOT IN (SELECT blob FROM version_files WHERE version != ?) "
            "AND b.id NOT IN (SELECT blob FROM network_files)", (version_id, version_id)).fetchone()[0]
        return total, only

    # ── site layers ──────────────────────────────────────────────────────────

    def layer(self, repo: str) -> SiteLayer | None:
        row = self._conn.execute("SELECT repo, signing, key, contents, drop_valid_until FROM site_layers "
                                 "WHERE repo = ?", (repo,)).fetchone()
        return SiteLayer(row[0], row[1], row[2], bool(row[3]), bool(row[4])) if row else None

    def set_layer(self, repo: str, *, signing: str = "upstream", key: str | None = None,
                  contents: bool = False, drop_valid_until: bool = False) -> None:
        self._conn.execute("INSERT OR REPLACE INTO site_layers VALUES (?, ?, ?, ?, ?)",
                           (repo, signing, key, int(contents), int(drop_valid_until)))
        self._conn.commit()

    def drop_layer(self, repo: str) -> None:
        self._conn.execute("DELETE FROM site_layers WHERE repo = ?", (repo,))
        self._conn.commit()

    def put_overlay(self, repo: str, version_id: int, digest: str,
                    rows: Iterable[tuple[str, str, int]]) -> None:
        """A version's overlay; any other one of the same version is dropped
        unless it is the one being served (a switch still needs it)."""
        c = self._conn
        served = self.repo_overlay(repo)
        c.execute("DELETE FROM overlays WHERE repo = ? AND version = ? AND digest NOT IN (?, ?)",
                  (repo, version_id, digest, served or ""))
        c.execute("DELETE FROM overlays WHERE repo = ? AND version = ? AND digest = ?",
                  (repo, version_id, digest))
        c.executemany("INSERT INTO overlays VALUES (?, ?, ?, ?, ?, ?)",
                      [(repo, version_id, digest, p, cs, size) for p, cs, size in rows])
        c.commit()

    def retire_overlays(self, repo: str, version_id: int, digest: str | None) -> None:
        """Keep only the overlay being served (their blobs are GC roots)."""
        self._conn.execute("DELETE FROM overlays WHERE repo = ? AND NOT (version = ? AND digest = ?)",
                           (repo, version_id, digest or ""))
        self._conn.commit()

    def has_overlay(self, repo: str, version_id: int, digest: str) -> bool:
        return self._conn.execute("SELECT 1 FROM overlays WHERE repo = ? AND version = ? AND digest = ? "
                                  "LIMIT 1", (repo, version_id, digest)).fetchone() is not None

    def overlay_files(self, repo: str, version_id: int, digest: str) -> dict[str, str]:
        return dict(self._conn.execute(
            "SELECT path, checksum FROM overlays WHERE repo = ? AND version = ? AND digest = ?",
            (repo, version_id, digest)).fetchall())

    def served_files(self, version_id: int, digest: str | None) -> dict[str, str]:
        """What serving `version_id` with overlay `digest` puts in the root."""
        files = self.version_files(version_id)
        if digest:
            v = self.version_by_id(version_id)
            for path, cs in self.overlay_files(v.repo, version_id, digest).items():
                if cs:
                    files[path] = cs
                else:
                    files.pop(path, None)
        return files

    def repo_overlay(self, repo: str) -> str | None:
        row = self._conn.execute("SELECT overlay FROM repos WHERE repo = ?", (repo,)).fetchone()
        return row[0] if row else None

    def set_overlay(self, repo: str, digest: str | None, *, commit: bool = True) -> None:
        self._conn.execute("UPDATE repos SET overlay = ? WHERE repo = ?", (digest, repo))
        if commit:
            self._conn.commit()

    def referenced_checksums(self, repos: "set[str] | None" = None, network: bool = True,
                             network_prefix: str | None = None) -> set[str]:
        """Every blob the given repositories' versions use (None: every
        repository), plus the network files (all, or only those under
        `network_prefix`, or none)."""
        out: set[str] = set()
        if repos is None:
            out |= {r[0] for r in self._conn.execute(
                "SELECT checksum FROM blobs WHERE id IN (SELECT blob FROM version_files)").fetchall()}
        elif repos:
            ph = ",".join("?" * len(repos))
            out |= {r[0] for r in self._conn.execute(
                f"SELECT checksum FROM blobs WHERE id IN (SELECT f.blob FROM version_files f "
                f"JOIN versions v ON v.id = f.version WHERE v.repo IN ({ph}))", tuple(repos)).fetchall()}
        # A held point's files are kept, served or not.
        if repos is None:
            out |= {r[0] for r in self._conn.execute(
                "SELECT checksum FROM blobs WHERE id IN (SELECT f.blob FROM point_files f "
                "JOIN points p ON p.id = f.point WHERE p.held = 1)").fetchall()}
        elif repos:
            ph = ",".join("?" * len(repos))
            out |= {r[0] for r in self._conn.execute(
                f"SELECT checksum FROM blobs WHERE id IN (SELECT f.blob FROM point_files f "
                f"JOIN points p ON p.id = f.point JOIN tracks t ON t.id = p.track "
                f"WHERE p.held = 1 AND t.repo IN ({ph}))", tuple(repos)).fetchall()}
        if network:
            out |= {c for p, c in self.network_files().items()
                    if network_prefix is None or p.startswith(network_prefix)}
        # A site layer's files are served too: its debs and rebuilt indexes.
        if repos is None:
            out |= {r[0] for r in self._conn.execute("SELECT checksum FROM overlays WHERE checksum != ''")}
        elif repos:
            ph = ",".join("?" * len(repos))
            out |= {r[0] for r in self._conn.execute(
                f"SELECT checksum FROM overlays WHERE checksum != '' AND repo IN ({ph})", tuple(repos))}
        return out
