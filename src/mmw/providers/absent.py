"""Files upstream lists and doesn't have, or has with the wrong bytes.

A file answered with 404 or 410 fails its sync once: it may be back in a
minute. So does one whose bytes don't match the checksum upstream states
(where none is stated: that aren't a package or a manifest at all). When the
next sync is told the same, the file is left out — selection goes on as if
upstream didn't list it — and that is said. Otherwise one lost or broken file
would hold back every later point of its source. It is asked for again at
every sync, so one that turns up, or is put right, is taken. A fetch that
failed any other way is never left out, and a web page in place of the file
is somebody's proxy, not the file.

Whether a wrong file is still wrong takes reading it whole. That is done once,
and then only when its ETag (or date) or size changes, or a week has gone by:
a cache may put its copy right and call it the same.

What is left out is remembered in the unit's own refs (`paths` below), beside
its history: a stopped sync changes neither.
"""
import hashlib
import json
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path

import httpx

GONE = (404, 410)
# More than this many at once is a file server (or a proxy) that is broken,
# not files that are gone or wrong: then none is left out, and the sync goes on failing.
LIMIT = 200
READ_AGAIN = 7      # days after which an unchanged wrong file is read whole again


@dataclass(frozen=True)
class Wrong:
    """A file that isn't what upstream says it is."""
    url: str
    stated: str                 # the sha256 it should have; "": none stated, it should read as `reads_as`
    reads_as: str = ""
    read: str = ""              # the day it was last read whole; "": only the failed sync did
    marks: tuple[str, ...] = ()     # what the server called the bytes read then (`_marks`)


@dataclass(frozen=True)
class LeftOut:
    gone: frozenset[str] = frozenset()                      # URLs
    wrong: dict[tuple[str, str], Wrong] = field(default_factory=dict)      # by URL and stated checksum

    def __len__(self) -> int:
        return len(self.gone) + len(self.wrong)

    def __or__(self, other: "LeftOut") -> "LeftOut":
        # (One read whole before says more than a failure alone.)
        wrong = dict(self.wrong)
        for key, w in other.wrong.items():
            if key not in wrong or w.read > wrong[key].read:
                wrong[key] = w
        return LeftOut(self.gone | other.gone, wrong)

    def has(self, url: str, stated: str = "") -> bool:
        """Is this file one of them? A wrong one only while the same checksum is stated."""
        return url in self.gone or (url, stated) in self.wrong

    def only(self, files) -> "LeftOut":
        """Those among `files`: (url, stated checksum) pairs."""
        files = set(files)
        urls = {url for url, _stated in files}
        return LeftOut(self.gone & urls, {k: w for k, w in self.wrong.items() if k in files})

    def said(self, upstream: str, names: dict[str, str]) -> list[str]:
        """What to say of them. `names`: what to call each URL."""
        gone = [names.get(u, u) for u in self.gone]
        unlike = [names.get(w.url, w.url) for w in self.wrong.values() if w.stated]
        unreadable = [names.get(w.url, w.url) for w in self.wrong.values() if not w.stated]
        return [f"{len(which)} file(s) {upstream} {what}: {some(which)}" for which, what in (
            (gone, "lists but doesn't have, left out until it does"),
            (unlike, "serves with other bytes than the checksum it states, left out until they match"),
            (unreadable, "serves broken, left out until they can be read")) if which]


def dump(left: LeftOut) -> bytes:
    # (An mmw that knows only the URLs passes the rest over.)
    return json.dumps([*sorted(left.gone), *(asdict(left.wrong[k]) for k in sorted(left.wrong))]).encode()


def _load(raw: bytes | None) -> LeftOut:
    try:
        rows = json.loads(raw) if raw else []
        wrong = [Wrong(**{**r, "marks": tuple(r["marks"])}) for r in rows if isinstance(r, dict)]
        return LeftOut(frozenset(r for r in rows if isinstance(r, str)), {(w.url, w.stated): w for w in wrong})
    except (ValueError, TypeError, KeyError):
        return LeftOut()


def _failed(failures) -> LeftOut:
    """Those of a sync's failures that may be left out."""
    from mmw.core.downloader import MISMATCH, MISREAD
    gone, wrong = set(), {}
    for f in failures:
        package, error = f["package"], str(f.get("error", ""))
        url = package["url"]
        if error.startswith(tuple(f"http {code}" for code in GONE)):
            gone.add(url)
        elif package.get("checksum_known") and package.get("checksum"):
            if error.startswith(MISMATCH) and package.get("checksum_type") == "sha256":
                wrong[url, package["checksum"]] = Wrong(url, package["checksum"])
        elif error.startswith(MISREAD) and package.get("reads_as"):
            wrong[url, ""] = Wrong(url, "", package["reads_as"])
    return LeftOut(frozenset(gone), wrong)


def candidates(pool, unit: str, path: str) -> LeftOut:
    """The files `unit`'s last sync was told don't exist or found wrong, or left out for it."""
    from mmw.core import disk_io
    saved = pool.retry_plan(unit)
    found = _failed(saved[1] if saved else ())
    blob = pool.resolve(unit, path)
    try:
        found |= _load(disk_io.ops.read_bytes(blob) if blob is not None else None)
    except OSError:
        pass
    held = pool.batch_contains([stated for _url, stated in found.wrong if stated]) if found.wrong else set()
    # (The right bytes came from elsewhere: nothing to ask for.)
    return replace(found, wrong={k: w for k, w in found.wrong.items() if w.stated not in held})


def source_candidates(mirror_dir, units, path: str) -> LeftOut:
    """`candidates` of every unit of a source, before its sync opens the pool."""
    from mmw.core.pool import Pool
    found = LeftOut()
    if mirror_dir is None:
        return found
    try:
        with Pool(Path(mirror_dir), read_only=True) as pool:
            for name in units:
                found |= candidates(pool, name, path)
        return found
    except Exception:  # noqa: BLE001 — no pool yet, or one that can't be read: nothing is known of any file
        return LeftOut()


def _marks(resp) -> tuple[str, ...]:
    """What the server calls the bytes it is about to send; () when it doesn't say."""
    named = resp.headers.get("etag") or resp.headers.get("last-modified")
    return (named, resp.headers.get("content-length", "")) if named else ()


def _is_wrong(resp, w: Wrong, stop) -> bool | None:
    """Read whole: are these the wrong bytes? None: that isn't the file at all, or it was stopped."""
    from mmw.core.downloader import misread
    from mmw.core.http import is_web_page
    if resp.headers.get("content-type", "").startswith("text/html"):
        return None
    digest, size, start = hashlib.sha256(), 0, b""
    with tempfile.NamedTemporaryFile() as tmp:
        for chunk in resp.iter_bytes():
            if stop is not None and stop.is_set():
                return None
            start = start if len(start) >= 1024 else start + chunk[:1024]
            size += len(chunk)
            digest.update(chunk)
            if not w.stated:
                tmp.write(chunk)
        tmp.flush()
        if is_web_page(start):
            return None
        return digest.hexdigest() != w.stated if w.stated else misread(Path(tmp.name), w.reads_as, size) is not None


def still(client, asked: LeftOut, *, threads: int = 8, stop_event=None,
          say: Callable[[str], None] | None = None) -> LeftOut:
    """Which of `asked` upstream still doesn't have, or still serves wrong.
    Asked with GET (not every server answers HEAD alike), without reading more
    of the body than it takes to tell."""
    from mmw.core import net
    from mmw.core.http import request_scope
    if not asked or len(asked) > LIMIT:
        return LeftOut()
    stop = stop_event if stop_event is not None else net.stop_signal.get()     # (the threads below don't inherit it)
    today = date.today()

    def is_gone(url: str) -> bool:
        with client.stream("GET", url) as resp:
            return resp.status_code in GONE

    def ask(w: Wrong) -> Wrong | str | None:
        """As it is to be remembered; its URL when it is gone; None when it isn't to be left out."""
        with client.stream("GET", w.url) as resp:
            if resp.status_code in GONE:
                return w.url if w.read else None
            if resp.is_success:
                marks = _marks(resp)
                if marks and marks == w.marks and 0 <= (today - date.fromisoformat(w.read)).days < READ_AGAIN:
                    return w
                wrong = _is_wrong(resp, w, stop)
                if wrong is not None:
                    return replace(w, read=today.isoformat(), marks=marks) if wrong else None
        return w if w.read else None            # it couldn't be told now: as it was

    def one(what: str | Wrong):
        if stop is not None and stop.is_set():
            return None
        try:
            with request_scope(stop):
                return (what if is_gone(what) else None) if isinstance(what, str) else ask(what)
        except InterruptedError:
            return None                         # stopped: what comes next notices
        except (httpx.HTTPError, OSError, ValueError):
            return what if isinstance(what, Wrong) and what.read else None

    unread = sum(not w.read for w in asked.wrong.values())
    if unread and say:
        say(f"reading {unread} file(s) again whose bytes were wrong at the last sync…")
    todo = [*sorted(asked.gone), *(asked.wrong[k] for k in sorted(asked.wrong))]
    with ThreadPoolExecutor(max(1, min(threads, len(todo)))) as pool:
        found = [f for f in pool.map(one, todo) if f is not None]
    return LeftOut(frozenset(f for f in found if isinstance(f, str)),
                   {(f.url, f.stated): f for f in found if isinstance(f, Wrong)})


def some(names, limit: int = 5) -> str:
    names = sorted(set(names))
    return ", ".join(names[:limit]) + (f" (+{len(names) - limit} more)" if len(names) > limit else "")
