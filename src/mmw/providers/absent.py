"""Files upstream lists but says it doesn't have.

A file answered with 404 or 410 fails its sync once: it may be back in a
minute. When the next sync is told the same, the file is left out — selection
goes on as if upstream didn't list it — and that is said. Otherwise one lost
file would hold back every later point of its source. It is asked for again at
every sync, so one that turns up is taken. A fetch that failed any other way
is never left out.

What is left out is remembered in the unit's own refs (`paths` below), beside
its history: a stopped sync changes neither.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

GONE = (404, 410)
# More than this many at once is a file server (or a proxy) that is broken,
# not files that are gone: then none is left out, and the sync goes on failing.
LIMIT = 200


def dump(urls) -> bytes:
    return json.dumps(sorted(urls)).encode()


def _load(raw: bytes | None) -> set[str]:
    try:
        return {u for u in json.loads(raw) if isinstance(u, str)} if raw else set()
    except (ValueError, TypeError):
        return set()


def candidates(pool, unit: str, path: str) -> set[str]:
    """The URLs `unit`'s last sync was told don't exist, or left out for it."""
    from mmw.core import disk_io
    saved = pool.retry_plan(unit)
    urls = {f["package"]["url"] for f in (saved[1] if saved else ())
            if str(f.get("error", "")).startswith(tuple(f"http {code}" for code in GONE))}
    blob = pool.resolve(unit, path)
    try:
        return urls | _load(disk_io.ops.read_bytes(blob) if blob is not None else None)
    except OSError:
        return urls


def source_candidates(mirror_dir, units, path: str) -> set[str]:
    """`candidates` of every unit of a source, before its sync opens the pool."""
    from mmw.core.pool import Pool
    if mirror_dir is None:
        return set()
    try:
        with Pool(Path(mirror_dir), read_only=True) as pool:
            return set().union(*(candidates(pool, name, path) for name in units))
    except Exception:  # noqa: BLE001 — no pool yet, or one that can't be read: nothing is known to be gone
        return set()


def still_gone(client, urls, *, threads: int = 8, stop_event=None) -> set[str]:
    """Which of `urls` upstream still answers with 404 or 410. Asked with GET
    (not every server answers HEAD alike), without reading the body."""
    if not urls or len(urls) > LIMIT:
        return set()

    def gone(url):
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            with client.stream("GET", url) as resp:
                return resp.status_code in GONE
        except httpx.HTTPError:
            return False
    ordered = sorted(urls)
    with ThreadPoolExecutor(max(1, min(threads, len(ordered)))) as pool:
        return {url for url, is_gone in zip(ordered, pool.map(gone, ordered)) if is_gone}


def some(names, limit: int = 5) -> str:
    names = sorted(set(names))
    return ", ".join(names[:limit]) + (f" (+{len(names) - limit} more)" if len(names) > limit else "")
