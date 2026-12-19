"""One operator at a time: a lock file in the site's home, created
exclusively and holding who took it. SQLite's own locking is not trusted
over NFS, so every command that changes the site takes this first."""
import os
import re
import socket
import time
from pathlib import Path

from mmw.core import disk_io

LOCK = "lock"


class LockHeld(Exception):
    def __init__(self, holder: str):
        super().__init__(f"the site is in use by {holder} — wait for it, or if that run is "
                         "gone: mmw site verify --break-lock")
        self.holder = holder


def merge_pending_words(older: str, newer: str) -> str:
    """The refusal while a merge is unfinished — the TUI says it its own way
    (`MERGE_PENDING`)."""
    return (f"finish the interrupted merge first: mmw site merge {older} {newer} (or give it up: "
            f"mmw site merge {older} {newer} --abandon)")


def merge_apart_words(old: str, new: str, roots: tuple[str, str] | None, *, pending: bool) -> str:
    """The refusal when the two are not in one root (`roots`: older's and
    newer's; None: older isn't beside newer, wherever it went). With an
    unfinished merge, abandoning it first is what frees the move."""
    where = f"are in different roots ({roots[0]}, {roots[1]})" if roots else f"are not in one root ({old} isn't beside {new})"
    if not pending:
        return f"{old} and {new} {where} — move one beside the other first (mmw site move), then merge"
    return (f"{old} and {new} {where} — abandon this merge (mmw site merge {old} {new} --abandon: {new} keeps the "
            "points already carried), move one beside the other (mmw site move), then merge again")


# The refusal as text — a local MergePending, or an ssh root's relayed one.
MERGE_PENDING = re.compile(r"finish the interrupted merge first: mmw site merge (\S+) (\S+) \(or give it up: "
                           r"mmw site merge \S+ \S+ --abandon\)")


class MergePending(LockHeld):
    """Only the interrupted merge may write until older is forgotten — or
    the merge is abandoned."""
    def __init__(self, older: str, newer: str):
        self.older, self.newer = older, newer
        self.holder = f"mmw site merge {older} {newer}"
        Exception.__init__(self, merge_pending_words(older, newer))


class SiteLock:
    def __init__(self, home: Path, *, merging: tuple[str, str] | None = None):
        self.merging = merging
        self.path = Path(home) / LOCK

    def __enter__(self) -> "SiteLock":
        try:
            with disk_io.ops.open_file(self.path, "x") as fh:
                fh.write(f"{socket.gethostname()} {os.getpid()} "
                         f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
        except FileExistsError:
            try:
                holder = disk_io.ops.read_text(self.path).strip()
            except OSError:
                holder = "another run"
            raise LockHeld(holder) from None
        try:
            self._check_merge()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _check_merge(self) -> None:
        import sqlite3

        from mmw.site.db import DB_FILE, SiteDB, unreadable
        try:
            if (self.path.parent / DB_FILE).is_file():
                from mmw.site.merge import clear_unusable, gates, pair_of, read_pending
                with SiteDB(self.path.parent) as db:
                    record, why = read_pending(db)
                    if why is not None:          # no merge can finish it: it never gates, it is cleared
                        clear_unusable(db, record, why)  # (older's files a stopped merge removed: put back)
                    elif gates(record) and self.merging != pair_of(record):
                        raise MergePending(*pair_of(record))
        except sqlite3.DatabaseError as e:    # every locker reads it here — even one that never uses it
            if type(e) is not sqlite3.DatabaseError:
                raise                          # named already, or not damage: `error_words` says it
            raise unreadable(self.path.parent, e) from e

    def __exit__(self, *exc) -> None:
        disk_io.ops.unlink(self.path, missing_ok=True)


LIVE_AGE = 120      # seconds: a lock of unreadable owner younger than this may be a run still working

# What `lock_holder` can say of the run that holds the lock.
ALIVE, GONE, ELSEWHERE, UNKNOWN = "alive", "gone", "elsewhere", "unknown"


def lock_holder(home: Path) -> tuple[str, str] | None:
    """Who holds the site's lock, and what is known of that run: `ALIVE` or
    `GONE` — on this machine, its process looked at; `ELSEWHERE` — taken on
    another machine, whose processes nothing here can see (not waited for,
    never called gone); `UNKNOWN` — a lock that says nothing readable of its
    owner, or whose time is in the future (a clock apart). None: no lock."""
    path = Path(home) / LOCK
    try:
        text = disk_io.ops.read_text(path).strip()
        age = time.time() - disk_io.ops.stat(path).st_mtime
    except FileNotFoundError:
        return None
    except OSError:
        return "another run", UNKNOWN
    host, _, rest = text.partition(" ")
    pid = rest.split(" ", 1)[0]
    if host and pid.isdigit():
        if host != socket.gethostname():
            return text, ELSEWHERE
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return text, GONE
        except PermissionError:
            pass                                   # someone else's process: running
        return text, ALIVE
    if age < 0:                                    # a time ahead of ours: its age can't be told
        return text, UNKNOWN
    return text, ALIVE if age < LIVE_AGE else GONE


def break_lock(home: Path) -> bool:
    """Remove a stale lock; False when there was none."""
    return disk_io.ops.remove(Path(home) / LOCK) is not None
