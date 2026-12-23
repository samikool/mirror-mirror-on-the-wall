"""A far side's export: its repositories' timeline points, for another
network (format 3).

What goes is chosen per target: by default every held, complete point not
yet sent there (the export ledger), with only the files those need beyond
what went before; `since` a date, or `all`. Incomplete points and deleted
ones (stubs) never go — they are said instead.

A root's part is planned, sent and written one repository at a time: no
side ever holds more than one repository's points with their files.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from mmw.site.db import PointInfo, SiteDB, TrackInfo
from mmw.site.tracks import content_ident

SEND_CHUNK = 5000           # checksums per `send` line


@dataclass
class RepoExport:
    key: str
    label: str
    bases: list[str]
    points: list[tuple[TrackInfo, PointInfo, dict[str, str]]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    before: list[int] = field(default_factory=list)   # points that went before, not again: their files stay


def _wanted(states, repos: set[str] | None):
    if repos is None:
        return states
    want = {r.lower() for r in repos}
    return [s for s in states if s.repo.lower() in want or s.label.lower() in want]


def _since_prefix(since: str) -> str:
    from mmw.site.versionref import _date_prefix
    found = _date_prefix(since.strip(), datetime.now(timezone.utc).date())
    if found is None:
        raise ValueError(f"{since!r} isn't a date")
    return found[0]


def _prefix(mode: str, since: str | None) -> str | None:
    if mode not in ("new", "since", "all"):
        raise ValueError(f"unknown export mode {mode!r}")
    return _since_prefix(since) if mode == "since" else None


def _plan_repos(db: SiteDB, home: Path, target: str, repos: set[str] | None, mode: str,
                prefix: str | None) -> Iterator[RepoExport]:
    from mmw.site.ops import _roots, suite_of
    from mmw.site.timeline import is_complete
    from mmw.site.versionref import day
    roots = _roots(home)
    for st in _wanted(db.repo_states(), repos):
        store = roots.store(roots.of(st))
        sent = db.exported(target, st.repo) if mode == "new" else {}
        rx = RepoExport(st.repo, st.label, st.bases)
        tracks = db.tracks(st.repo)
        for t in tracks:
            for p in reversed(db.points(t.id, stubs=True)):          # oldest first
                what = f"{suite_of(t)} {day(p.date)}"
                files = db.point_files(p.id) if p.held else {}
                if mode == "new" and p.ident in sent and sent[p.ident] in ("", content_ident(files)):
                    continue                 # went there with these very files (gained some: goes again)
                if prefix is not None and p.date.upper()[:len(prefix)] <= prefix:
                    continue
                if not p.held:
                    rx.skipped.append(f"{what}: deleted here")
                    continue
                # The store itself, not the cached mark: a file lost since import is
                # said here, not found missing halfway through writing the tar.
                missing = is_complete(db, store, p.id, cached=False)
                if missing:
                    rx.skipped.append(f"{what}: incomplete here ({missing} file(s) missing)")
                    continue
                rx.points.append((t, p, files))
        t = p = files = None                 # this repository's last point: held by rx alone
        if not (rx.points or rx.skipped):
            continue
        if mode == "new":
            going = {p.ident for _t, p, _f in rx.points}      # a widened point: its old files went
            for t in tracks:
                for ident in sent:
                    if ident not in going and (p := db.point_by_ident(t.id, ident)) is not None:
                        rx.before.append(p.id)
        yield rx


# ── one root's part, as plain data (the same over ssh) ──────────────────────

def iter_root_export_plan(home: Path, target: str, *, repos: list[str] | None, mode: str,
                          since: str | None) -> Iterator[dict]:
    """What this root sends `target`, in pieces, each yielded as soon as it
    is known (over ssh each is one line):

    - `{"head": {"settings"}}`;
    - one `{"repo": {key, label, bases, skipped, points, extra_mirrors,
      keys, sizes}}` per repository, planned only once the one before has
      been taken — its points inline with their files, its foreign mirror
      entries, its keys/LABEL/ files, and the size of every file it names;
    - `{"send": {checksum: size}}` lines, in checksum order: the files the
      bundle carries (what went before, by default, stays behind);
    - `{"end": {"repos": N}}`: the plan is whole."""
    import json

    from mmw.site.apply import _entries_of
    from mmw.site.ops import _ensure_migrated
    prefix = _prefix(mode, since)
    _ensure_migrated(home)
    with SiteDB(home) as db:
        yield {"head": {"settings": db.get_meta("settings")}}
        # A repository this mirror deployed from a third network has its mirror
        # entry (what nginx serves it by) among the foreign ones, not in its own
        # network's settings: it goes too, or the other side serves it with no entry.
        foreign = json.loads(db.get_meta("foreign_mirrors") or "{}")
        network = db.network_files()
        n = 0
        for rx in _plan_repos(db, home, target, set(repos) if repos else None, mode, prefix):
            db.carry_points((p.id for _t, p, _f in rx.points), rx.before if mode == "new" else ())
            n += 1
            yield _repo_part(db, rx, foreign, network, _entries_of(db.get_meta("settings"), rx.key,
                                                                     db.repo_state(rx.key).aliases))
            del rx                          # gone before the next repository is planned
        for chunk in db.carried(SEND_CHUNK):
            yield {"send": chunk}
        yield {"end": {"repos": n}}


def _found_signature(db: SiteDB, point) -> dict:
    """What a mark on `point` says of its signature, as a bundle carries it:
    the next far side is told too."""
    from mmw.core.signatures import SENT, is_bad, problem
    from mmw.site.adopt import unverified_key
    mark = (db.get_meta(unverified_key(point)) or "").removesuffix(SENT)
    if not (is_bad(mark) or mark.startswith("not checked")):       # "1": adopted here with no key
        return {}
    return {"signature": mark, "problems": [problem(mark)]}


def _repo_part(db: SiteDB, rx: RepoExport, foreign: dict, network: dict[str, str],
               entries: list[dict] = ()) -> dict:
    # keys/NAME/ is named by the source's label, which needn't be the repository's name.
    names = {rx.label, *(d.get("label") for d in [*entries, *foreign.get(rx.key, [])])} - {None, ""}
    keys = ({p: c for p, c in network.items() if p.startswith(tuple(f"keys/{n}/" for n in names))}
            if rx.points else {})
    # Every row's size, sent this time or before: the other side plans its
    # disk space from the manifest.
    sizes = db.blob_sizes({c for _t, _p, files in rx.points for c in files.values()} | set(keys.values()))
    return {"repo": {"key": rx.key, "label": rx.label, "bases": rx.bases, "skipped": rx.skipped,
                     "points": [{"track": t.name, "ident": p.ident, "date": p.date, "stamp": p.stamp,
                                 "snap_label": p.snap_label, **_found_signature(db, p),
                                 "fields": {k: v for k, v in (("Origin", t.origin), ("Label", t.label),
                                                              ("Suite", t.suite), ("Codename", t.codename)) if v},
                                 "files": files} for t, p, files in rx.points],
                     "extra_mirrors": foreign.get(rx.key, []) if rx.points else [],
                     "keys": keys, "sizes": sizes}}


PART_KINDS = ("head", "repo", "send", "end")


def check_parts(parts: Iterable[dict], damaged) -> Iterator[dict]:
    """`parts` as they come, refusing any out of place: one head first, then
    repositories, then what to send, then the end — which says how many
    repositories came, so a plan cut short anywhere is never taken for
    whole. `damaged(why)` is the error raised."""
    state, repos = 0, 0                   # 0 nothing yet, 1 head, 2 sending, 3 ended
    for n, part in enumerate(parts, 1):
        kinds = [k for k in PART_KINDS if k in part] if isinstance(part, dict) else []
        if len(kinds) != 1 or not isinstance(part[kinds[0]], dict):
            raise damaged(f"part {n} is out of place")
        kind = kinds[0]
        if (kind == "head" and state != 0) or (kind == "repo" and state != 1) \
                or (kind in ("send", "end") and state not in (1, 2)):
            raise damaged(f"part {n} is out of place")
        if kind == "head":
            state = 1
        elif kind == "repo":
            repos += 1
        elif kind == "send":
            state = 2
        else:
            said = part["end"].get("repos")
            if type(said) is not int or said != repos:          # a JSON true is never 1
                raise damaged(f"it ended after {repos} of {said} repositories")
            state = 3
        yield part
        del part                          # not held while the next one comes
    if state == 0:
        raise damaged("it ended before it began")
    if state != 3:
        raise damaged("it was cut short")


def assemble_plan(parts: Iterable[dict]) -> dict:
    """The one-document plan an older mmw asks for (the `export-plan` verb),
    from the pieces `iter_root_export_plan` yields: `{settings,
    extra_mirrors, keys, sizes, send, repos}`."""
    plan: dict = {"settings": None, "extra_mirrors": [], "keys": {}, "sizes": {}, "send": [], "repos": []}
    for part in check_parts(parts, lambda why: ValueError(f"an export plan has one head, first, "
                                                          f"and an end, last: {why}")):
        if "head" in part:
            plan["settings"] = part["head"].get("settings")
        elif "repo" in part:
            rx = part["repo"]
            plan["extra_mirrors"] += rx.get("extra_mirrors") or []
            plan["keys"].update(rx.get("keys") or {})
            plan["sizes"].update(rx.get("sizes") or {})
            plan["repos"].append({k: rx[k] for k in ("key", "label", "bases", "skipped", "points")})
        elif "send" in part:
            plan["send"] += list(part["send"])
    return plan


def parts_of_plan(plan: dict) -> Iterator[dict]:
    """An older far side's one-document plan as the pieces a newer one
    streams: what the writer takes either way."""
    yield {"head": {"settings": plan.get("settings")}}
    sizes = plan.get("sizes") or {}
    extra, keys = list(plan.get("extra_mirrors") or []), dict(plan.get("keys") or {})
    for rx in plan.get("repos") or []:
        yield {"repo": {**rx, "extra_mirrors": extra if rx["points"] else [], "keys": keys if rx["points"] else {},
                        "sizes": sizes}}
        if rx["points"]:
            extra, keys = [], {}          # the root's, said once
    send = sorted(plan.get("send") or [])
    for i in range(0, len(send), SEND_CHUNK):
        yield {"send": {c: sizes.get(c, 0) for c in send[i:i + SEND_CHUNK]}}
    yield {"end": {"repos": len(plan.get("repos") or [])}}


def root_export_plan(home: Path, target: str, *, repos: list[str] | None, mode: str,
                     since: str | None) -> dict:
    """What this root sends `target` as one document (for an older mmw):
    its repositories' points with their files, the files to carry
    (checksum → size, from the store itself), each exported repository's
    keys/LABEL/ files, and this mirror's settings."""
    return assemble_plan(iter_root_export_plan(home, target, repos=repos, mode=mode, since=since))


# ── the whole mirror's export ────────────────────────────────────────────────

@dataclass
class ExportResult:
    out: str
    target: str
    points: int
    files: int
    bytes: int
    skipped: list[str]
    per_repo: dict[str, list[str]]          # label → "suite date" of each point sent
    new_target: bool
    known_targets: list[str]
    notes: list[str] = field(default_factory=list)   # warnings to say with the plan


class _Spool:
    """What the writer gathers before the tar's first byte, kept on disk
    (an SQLite database), never in memory: the manifest's rows in order —
    the header, which counts the files, comes first in the tar but is known
    last — and the files to carry, each once by checksum with the root that
    has it.

    `beside` the bundle (the disk sized for it) it is a file of its own,
    `<bundle>.<random>.spool`, created exclusively — never another export's
    or the user's — and only that file is removed on close. Without
    `beside`, a private temporary database. Any error using it names it."""

    def __init__(self, rows: bool, beside: Path | None = None):
        import sqlite3
        self.path: Path | None = None
        self._rows = rows
        self.rows_bytes = 0
        self._db = None
        self._touched = -float(FRESH_EVERY)       # the first touch is never skipped, however early the clock
        if beside is None:
            with self._using():
                self._open("")                                    # "": temporary, gone on close
            return
        try:
            import os
            import tempfile
            fd, name = tempfile.mkstemp(dir=beside.parent, prefix=f"{beside.name}.", suffix=SPOOL_SUFFIX)
            self.path = Path(name)                                # ours: the only file close() removes
            try:
                _probe_room(fd)
            finally:
                os.close(fd)
            self._open(name)
        except sqlite3.Error as e:
            self.close()
            if _no_room(e):                                       # full or read-only: no other folder helps
                raise _refused(beside, str(e)) from e
            raise _SpoolUnusable(str(e)) from e                   # can't lock there (some FUSE, network mounts)
        except OSError as e:                                      # full, read-only, not ours: no folder helps
            self.close()
            raise _refused(beside, e.strerror or str(e)) from e

    def _open(self, where: str) -> None:
        import sqlite3
        self._db = sqlite3.connect(where)
        self._db.execute("PRAGMA journal_mode=OFF")             # scratch: nothing to recover
        self._db.execute("PRAGMA synchronous=OFF")
        self._db.execute("CREATE TABLE rows (seq INTEGER PRIMARY KEY, line BLOB NOT NULL)")
        self._db.execute("CREATE TABLE carry (checksum TEXT PRIMARY KEY, size INTEGER NOT NULL, "
                         "owner INTEGER NOT NULL) WITHOUT ROWID")

    def _using(self):
        import sqlite3
        from contextlib import contextmanager

        @contextmanager
        def guard():
            try:
                yield
            except sqlite3.Error as e:
                where = self.path if self.path is not None else f"the temporary folder ({_sqlite_tmpdir()})"
                raise ValueError(f"couldn't use the export's working file in {where} ({e}) — "
                                 "nothing was written; free space or check the disk there, and try again") from e
        return guard()

    def keep_fresh(self) -> None:
        """Touch the spool (at most once a minute): with no journal, reading
        never changes its mtime, and a live spool must never look like a
        killed export's leftover (`_stale_spools`), however long the tar."""
        import os
        import time
        now = time.monotonic()
        if self.path is None or now - self._touched < FRESH_EVERY:
            return
        self._touched = now
        try:
            os.utime(self.path)
        except OSError:  # noqa: S110 — only the stale-spool note depends on it
            pass

    def add_rows(self, rows: Iterable[tuple]) -> None:
        import json
        if not self._rows:
            return
        lines = [(json.dumps({"p": p, "c": c, **({"r": r} if r else {}), **({"s": s} if s is not None else {}),
                              **({"k": list(k)} if k else {})}) + "\n").encode() for p, c, r, s, k in rows]
        self.rows_bytes += sum(map(len, lines))
        self.keep_fresh()
        with self._using():
            self._db.executemany("INSERT INTO rows (line) VALUES (?)", ((ln,) for ln in lines))
            self._db.commit()

    def carry(self, sizes: dict[str, int], owner: int) -> None:
        """The first root to carry a file sends it; the last one says its size."""
        with self._using():
            self._db.executemany("INSERT INTO carry (checksum, size, owner) VALUES (?, ?, ?) "
                                 "ON CONFLICT (checksum) DO UPDATE SET size = excluded.size",
                                 ((c, s, owner) for c, s in sizes.items()))
            self._db.commit()

    def totals(self) -> tuple[int, int]:
        with self._using():
            n, total = self._db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM carry").fetchone()
        return n, total

    def _paged(self, sql: str, first):
        after = first
        while True:
            with self._using():
                page = self._db.execute(sql, (after,)).fetchall()
            if not page:
                return
            self.keep_fresh()
            yield from page
            after = page[-1][0]

    def lines(self) -> Iterator[bytes]:
        for _seq, line in self._paged("SELECT seq, line FROM rows WHERE seq > ? ORDER BY seq LIMIT 1000", 0):
            yield line

    def carried(self) -> Iterator[tuple[str, int, int]]:
        """checksum, size, owner — in checksum order."""
        yield from self._paged("SELECT checksum, size, owner FROM carry WHERE checksum > ? "
                               "ORDER BY checksum LIMIT 1000", "")

    def close(self) -> None:
        from mmw.core import disk_io
        if self._db is not None:
            self._db.close()
            self._db = None
        if self.path is not None:
            try:
                disk_io.ops.unlink(self.path, missing_ok=True)
            except OSError:  # noqa: S110 — already closing; a stray spool is said by the next export
                pass


SPOOL_SUFFIX = ".spool"
STALE_SPOOL = 24 * 3600            # seconds: an older spool beside a bundle was left by a killed export
FRESH_EVERY = 60                   # seconds: how often a live export touches its spool


PROBE_BYTES = 4 * 65536            # a few SQLite pages, written once to the new spool file and taken back


def _probe_room(fd: int) -> None:
    """Write a few pages to the new spool file and take them back, so a full
    disk, a quota (EDQUOT) or a read-only mount arrives as the OSError it is
    and is refused. SQLite reports every failed write but ENOSPC as "disk I/O
    error", which Python 3.10 can't tell from a folder it only can't lock in:
    this write is how they are told apart there."""
    import os
    left = PROBE_BYTES
    while left:
        left -= os.write(fd, b"\0" * left)
    os.ftruncate(fd, 0)


def _no_room(e) -> bool:
    """An SQLite error that means the folder can't take the bundle at all
    (full, read-only, failing writes) — not one only SQLite has (it can't
    lock there)."""
    text = str(e).lower()
    code = getattr(e, "sqlite_errorcode", None)               # Python 3.11+
    if code is not None:
        return code == 778 or code & 0xFF in (13, 8)                          # SQLITE_IOERR_WRITE, FULL, READONLY
    # Python 3.10: no code. "disk I/O error" is a failed lock as often as a failed write, and the probe
    # (`_probe_room`) has already shown the disk takes writes: it falls back, as a lock failure must.
    return "disk is full" in text or "readonly database" in text


def _refused(beside: Path, why: str) -> ValueError:
    return ValueError(f"can't write the bundle's working spool in {beside.parent} ({why}) — "
                      "nothing was written; free space or check the disk there, or write the bundle elsewhere")


class _SpoolUnusable(Exception):
    """The bundle's folder can't hold an SQLite database (some FUSE or
    network mounts can't lock one): the spool goes to the temporary folder.
    A folder that can't be written at all is refused instead."""


def _sqlite_tmpdir() -> str:
    """Where SQLite puts a temporary database (its own order on unix)."""
    import os
    for d in (os.environ.get("SQLITE_TMPDIR"), os.environ.get("TMPDIR"), "/var/tmp", "/usr/tmp", "/tmp"):
        if d and os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK):
            return d
    return "."


def _stale_spools(final: Path) -> list[str]:
    """Spools a killed export left beside `final` (a day old or more): said,
    never removed — only the export that made a spool removes it."""
    import glob
    import time
    old = []
    for p in sorted(final.parent.glob(f"{glob.escape(final.name)}.*{SPOOL_SUFFIX}")):
        try:
            if time.time() - p.stat().st_mtime >= STALE_SPOOL:
                old.append(f"old spool left by an earlier export: {p} — delete it")
        except OSError:
            continue
    return old


def _open_spool(final: Path | None, dry_run: bool) -> tuple[_Spool, list[str]]:
    """Beside the bundle — the disk it goes to is sized for it — or, for
    stdout (`final` None), a dry run or a folder that can't hold it, the
    temporary folder."""
    if dry_run or final is None:
        return _Spool(rows=not dry_run), []
    if not final.parent.is_dir():
        raise ValueError(f"no folder {final.parent} — make it, or write the bundle elsewhere")
    notes = _stale_spools(final)
    try:
        return _Spool(rows=True, beside=final), notes
    except _SpoolUnusable as e:
        return _Spool(rows=True), notes + [f"the bundle's folder can't hold its working spool ({e}) — using "
                                           f"{_sqlite_tmpdir()} instead; it needs about the manifest's size there"]


class _Joined:
    """`head` then `lines`, read as one file: the manifest member, its size
    known up front, streamed from the spool into the tar."""

    def __init__(self, head: bytes, lines: Iterator[bytes]):
        self._buf, self._lines = head, lines

    def read(self, n: int = -1) -> bytes:
        got, have = [self._buf], len(self._buf)
        while (n < 0 or have < n) and (line := next(self._lines, None)) is not None:
            got.append(line)
            have += len(line)
        buf = b"".join(got)
        n = len(buf) if n < 0 else n
        self._buf = buf[n:]
        return buf[:n]


def default_name(network: str | None, target: str) -> str:
    """A name for `target`'s bundle; `network`: this mirror's (an adopted one may have none yet)."""
    import time
    return f"{network or 'mirror'}-to-{target or 'network'}-{time.strftime('%Y%m%d')}.tar"


def replaces(out: str) -> str | None:
    """What writing to `out` would replace, in words — asked first; None: nothing."""
    from mmw.core import disk_io
    path = Path(out).expanduser()
    if out == "-" or not disk_io.ops.exists(path) or disk_io.ops.is_dir(path):
        return None
    return f"{path} is an earlier bundle" if is_bundle(path) else f"{path} is there already, and is no bundle"


def is_bundle(path: Path) -> bool:
    import tarfile
    try:
        with tarfile.open(path, mode="r:") as tar:
            first = tar.next()
    except (OSError, tarfile.TarError):
        return False
    return first is not None and first.name == ".mmw/manifest.jsonl"


def export_bundle(mset, target: str, out: str, *, repos: set[str] | None = None, mode: str = "new",
                  since: str | None = None, dry_run: bool = False, progress=None,
                  stop_event=None, on_plan=None) -> ExportResult:
    """Write `target`'s bundle of this mirror's points to `out` (`-`: stdout).
    The ledger is written on each root only once the tar is whole.
    `on_plan(result)`: once it is planned, before anything is written — what
    is said is what is then written, from one plan.

    Each root's plan is taken a repository at a time: its rows go to a spool
    on disk and its points' files are let go before the next is asked for."""
    target = target.strip()
    if not target:
        raise ValueError("say which network it is for: --to NETWORK")
    known: list[str] = []
    for root in mset.roots:
        known += [t for t in root.export_targets() if t not in known]
    final = None if out == "-" else Path(out).expanduser()        # one path for the spool and the tar
    if final is not None and not dry_run and final.is_dir():
        raise ValueError(f"{final} is a folder — name the file to write: {final / default_name(mset.network, target)}")
    spool, notes = _open_spool(final, dry_run)
    notes += getattr(mset, "left_out", list)()                    # what a root out of reach has isn't sent
    try:
        return _export(mset, spool, target, out, final, known, notes, repos=repos, mode=mode, since=since,
                       dry_run=dry_run, progress=progress, stop_event=stop_event, on_plan=on_plan)
    finally:
        spool.close()


def _export(mset, spool: _Spool, target: str, out: str, final: Path | None, known: list[str], notes: list[str],
            *, repos, mode, since, dry_run, progress, stop_event, on_plan) -> ExportResult:
    import json
    import sys
    from contextlib import ExitStack, closing

    from mmw.core import disk_io
    from mmw.site.blobs import batches
    from mmw.core.publisher.manifest import ManifestHeader, blob_member, now_stamp
    from mmw.core.publisher.members import TarMembers
    from mmw.site.versionref import day
    settings = None
    extra: list = []                         # every root's foreign-deployed repositories' mirror entries
    header_points: dict = {}
    key_paths: set[str] = set()              # the rows' keys/ paths: a root's key never repeats one
    per_repo: dict[str, list[str]] = {}
    skipped: list[str] = []
    sent_rows: dict[str, list[tuple[str, str, str]]] = {}
    for owner, root in enumerate(mset.roots):
        keys: dict[str, str] = {}
        key_sizes: dict[str, int] = {}
        with closing(iter(root.export_plan_parts(target, sorted(repos) if repos else None, mode, since))) as parts:
            for part in parts:
                if "head" in part:
                    settings = settings or part["head"].get("settings")
                elif "send" in part:
                    spool.carry(part["send"], owner)
                elif "repo" in part:
                    _take_repo(part.pop("repo"), spool, root.info.name, header_points, key_paths, per_repo,
                               skipped, sent_rows, extra, keys, key_sizes, day)
                del part                     # its points and files go before the next is asked for
        rows = [(path, c, None, key_sizes.get(c), ()) for path, c in sorted(keys.items()) if path not in key_paths]
        key_paths.update(r[0] for r in rows)
        spool.add_rows(rows)
        spool.carry({c: key_sizes.get(c, 0) for _p, c in sorted(keys.items())}, owner)
    if extra:
        data = json.loads(settings or "{}")
        mirrors = data.setdefault("mirrors", [])
        mirrors += [m for m in extra if m not in mirrors]
        settings = json.dumps(data, sort_keys=True)
    points = sum(len(m["points"]) for m in header_points.values())
    files, total = spool.totals()
    result = ExportResult(out, target, points, files, total, skipped, per_repo, target not in known, known, notes)
    if not points:
        why = (f"; skipped (incomplete or deleted here): {', '.join(skipped)}" if skipped else "")
        if mode == "new":
            raise ValueError(f"nothing new for {target}{why} — --all sends everything again")
        raise ValueError(f"nothing to send to {target}{why}")
    if on_plan is not None:
        on_plan(result)
    if dry_run:
        return result
    network = mset.network
    stamp = now_stamp()
    header = ManifestHeader(network=network, created=stamp, previous=None, full=False,
                            file_count=files, format=3, points=header_points, settings=settings)
    fields = {k: v for k, v in header.__dict__.items() if v is not None or k == "previous"}
    head = (json.dumps(fields, sort_keys=True) + "\n").encode()
    if final is None:
        writer = TarMembers(sys.stdout.buffer)
    else:
        tmp = final.with_name(final.name + ".tmp")
        writer = TarMembers(disk_io.ops.open_file(tmp, "wb"), final_path=final, tmp_path=tmp)
    try:
        writer.add_blob(".mmw/manifest.jsonl", _Joined(head, spool.lines()), len(head) + spool.rows_bytes)
        with ExitStack() as open_:                   # each root's files over one connection
            readers = [open_.enter_context(r.blob_reader()) for r in mset.roots]
            for batch in batches(spool.carried()):
                for i, reader in enumerate(readers):
                    if asked := [c for c, _size, owner in batch if owner == i]:
                        reader.ask(asked)
                for c, size, owner in batch:
                    if stop_event is not None and stop_event.is_set():
                        raise ValueError("stopped — nothing written, nothing recorded as sent")
                    spool.keep_fresh()               # a long tar: the spool still looks live
                    with readers[owner].open(c) as (fh, there):
                        if there is not None and there < size:
                            raise ValueError(f"{c[:12]}… in {mset.roots[owner].info.name} is shorter than it should "
                                             "be — mmw site verify --repair there")
                        writer.add_blob(blob_member(c), fh, size)
                    if progress:
                        progress("file", name=blob_member(c), bytes=size)
        writer.commit()
    except BaseException:
        writer.abort()
        raise
    _record(mset, target, final, sent_rows, stamp)
    return result


def _take_repo(rx: dict, spool: _Spool, root_name: str, header_points: dict, key_paths: set[str],
               per_repo: dict, skipped: list[str], sent_rows: dict, extra: list, keys: dict,
               key_sizes: dict, day) -> None:
    """One repository of a root's plan: its rows to the spool; only what the
    header and the ledger need (no file maps) is kept."""
    skipped += [f"{rx['label']} {s}" for s in rx["skipped"]]
    if not rx["points"]:
        return
    sizes = rx.get("sizes") or {}
    extra += rx.get("extra_mirrors") or []
    for path, c in (rx.get("keys") or {}).items():
        keys[path] = c
        if c in sizes:
            key_sizes[c] = sizes[c]
    header_points[rx["key"]] = {"label": rx["label"], "bases": rx["bases"],
                                "points": [{k: v for k, v in pt.items() if k != "files"} for pt in rx["points"]]}
    holders: dict[tuple[str, str], list[int]] = {}
    for i, pt in enumerate(rx["points"]):
        for path, c in pt["files"].items():
            holders.setdefault((path, c), []).append(i)
    rows = [(p, c, rx["key"], sizes.get(c), tuple(k)) for (p, c), k in sorted(holders.items())]
    key_paths.update(p for p, *_ in rows if p.startswith("keys/"))
    spool.add_rows(rows)
    per_repo[rx["label"]] = [f"{pt['fields'].get('Suite') or 'files'} {day(pt['date'])}" for pt in rx["points"]]
    sent_rows.setdefault(root_name, []).extend((rx["key"], pt["ident"], content_ident(pt["files"]))
                                               for pt in rx["points"])


def _record(mset, target: str, final: Path | None, sent_rows: dict, stamp: str) -> None:
    """Every root records it, or none does: a root that can't (an ssh drop, a
    lock) undoes the others' records and the tar goes, so trying again
    sends the same — never "nothing new" from a root that wrote its record."""
    from mmw.core import disk_io
    roots = {r.info.name: r for r in mset.roots}
    recorded = []
    try:
        for name, sent in sent_rows.items():
            roots[name].record_export(target, sent, stamp)
            recorded.append(name)
    except BaseException as e:
        undone = []
        for name in recorded:
            try:
                roots[name].forget_export(target, stamp)
                undone.append(name)
            except Exception:  # noqa: BLE001 — said below
                pass
        if final is not None:
            disk_io.ops.unlink(final, missing_ok=True)
        stuck = sorted(set(recorded) - set(undone))
        if not isinstance(e, Exception):
            raise                                   # Ctrl-C stays Ctrl-C, after the undo
        gone = ("so it was removed; try again" if final is not None else
                "its records were undone: what it streamed counts as not sent, so the next export sends it again")
        raise ValueError(f"the bundle was written, but {next(n for n in sent_rows if n not in recorded)} "
                         f"couldn't record it ({e}) — {gone}"
                         + (f". {', '.join(stuck)} still record it as sent: --all sends it again" if stuck
                            else "")) from e
