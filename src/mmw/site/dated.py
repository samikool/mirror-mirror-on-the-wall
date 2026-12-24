"""Dated URLs: every held point of a suite, reachable at a read-only path
beside the live tree — `{base}/@YYYY-MM-DD/` — so a build can pin its
sources.list to a day and get exactly what existed then.

The tree at `@D` is what each suite of the repository had as of D (its
newest held, complete point dated on or before D): those points' files,
hardlinked from the root's store, so it costs inodes, not bytes. nginx
needs nothing new — the trees sit under each base it already serves.

A day is keyed by the points it is built from — their ids, and when the files
of one already here last changed (a wider selection, a repair) — so deciding
what changed never reads the points' files; a day's files are read only when it is
built, one day at a time. Every tree mmw builds carries a `.mmw-dated`
marker, and only marked trees are ever removed.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from mmw.core import disk_io

DATED_DIR = re.compile(r"\.?@\d{4}-\d{2}-\d{2}(\.building|\.old)?")
MARKER = ".mmw-dated"


def _day(stamp: str) -> str:
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"


def days(db, store, repo: str) -> dict[str, list[int]]:
    """`YYYY-MM-DD` → the ids of the points `repo`'s tree for that day is
    built from (each suite's newest held, complete point dated on or
    before it), for each day a held, complete point is dated."""
    from mmw.site.timeline import is_complete
    per_track = []
    for t in db.tracks(repo):
        if t.name == "keys":             # its keys/ files are no day's: the current ones verify every day
            continue
        pts = [p for p in db.points(t.id, waiting=False) if p.held and not is_complete(db, store, p.id)]
        if pts:
            per_track.append(sorted(pts, key=lambda p: (p.date, p.stamp)))
    out = {}
    for d in sorted({p.date[:8] for pts in per_track for p in pts}):
        chosen = [max((p for p in pts if p.date[:8] <= d), key=lambda p: (p.date, p.stamp), default=None)
                  for pts in per_track]
        out[_day(d)] = [p.id for p in sorted((c for c in chosen if c is not None), key=lambda p: (p.date, p.stamp))]
    return out


def _files(db, bases: list[str], point_ids: list[int], day: str) -> dict[str, dict[str, str]]:
    """`{base}/@day` → {path under it: checksum}; the newer point's file wins."""
    files: dict[str, str] = {}
    for pid in point_ids:                                        # oldest first
        files.update(db.point_files(pid))
    out: dict[str, dict[str, str]] = {}
    for rel, cs in files.items():
        base = next((b for b in bases if rel.startswith(b + "/")), None)
        if base is not None:
            out.setdefault(f"{base}/@{day}", {})[rel[len(base) + 1:]] = cs
    return out


def _points_key(db, point_ids: list[int]) -> str:
    """"2": trees from before `files_changed` was kept may lack what their
    points gained since, so each is rebuilt once."""
    parts = [f"{pid}@{db.files_changed(pid)}" for pid in point_ids]
    return hashlib.sha256(",".join(["2", *parts]).encode()).hexdigest()


def _ours(path: Path) -> bool:
    return (disk_io.ops.is_dir(path) and not disk_io.ops.is_symlink(path)
            and disk_io.ops.is_file(path / MARKER))


def _remove(path: Path) -> bool:
    if _ours(path):
        disk_io.ops.rmtree(path, ignore_errors=True)
        return True
    return False


def _build(root: Path, store, rel_dir: str, files: dict[str, str]) -> None:
    """Built aside, then swapped in: a client never sees half a day."""
    final = root / rel_dir
    tmp = final.with_name(f".{final.name}.building")
    old = final.with_name(f".{final.name}.old")
    disk_io.ops.rmtree(tmp, ignore_errors=True)
    disk_io.ops.served_dir(tmp)
    disk_io.ops.write_text(tmp / MARKER, "built by mmw: a dated tree of this repository\n")
    disk_io.ops.make_readable(tmp / MARKER)
    for rel, cs in sorted(files.items()):
        dest = tmp / rel
        disk_io.ops.served_dir(dest.parent)
        disk_io.ops.hardlink(store.path(cs), dest)
        disk_io.ops.make_readable(dest)
    if _ours(final):
        disk_io.ops.rmtree(old, ignore_errors=True)
        disk_io.ops.replace(final, old)
    disk_io.ops.replace(tmp, final)
    disk_io.ops.rmtree(old, ignore_errors=True)


def refresh(db, roots) -> bool:
    """Make every root's dated trees what its repositories' held points
    want (none with `dated = false`); whether any changed. A tree whose
    files aren't all in the store is left as it was."""
    changed = False
    every_base = {b for st in db.repo_states() for b in st.bases}
    for r in roots.all:
        root = Path(r.path)
        if not disk_io.ops.is_dir(root / ".mmw" / "store"):
            continue                                             # not mounted: left as it is
        store = roots.store(r)
        key = f"dated:{r.name}"
        before = json.loads(db.get_meta(key) or "{}")
        if before and not isinstance(next(iter(before.values())), dict):
            before = {}                                          # an earlier record's shape: rebuilt once
        after: dict[str, dict] = {}
        if roots.settings.dated:
            # Every repository-day's dirs. A dir two repositories share (an
            # adopted tree beside a synced one, one base) is built from both,
            # and again whenever one of them changes, arrives or leaves.
            wanted: dict[str, tuple] = {}                     # key → (bases, ids, day)
            trees_of: dict[str, dict[str, dict[str, str]]] = {}
            changed_keys: set[str] = set()
            for repo in sorted(roots.placed_in(db, r)):
                st = db.repo_state(repo)
                bases = sorted(st.bases, key=len, reverse=True)
                for d, ids in days(db, store, repo).items():
                    k = f"{repo}|{d}"
                    ids_key = _points_key(db, ids)
                    rec = before.get(k)
                    if rec and rec.get("ids") == ids_key and all(_ours(root / x) for x in rec.get("dirs", [])):
                        wanted[k] = (bases, ids, d)
                        after[k] = rec
                        continue
                    trees = _files(db, bases, ids, d)
                    if not all(store.has(cs) for f in trees.values() for cs in set(f.values())):
                        if rec:
                            after[k] = rec                       # a file is gone from the store: keep what is there
                        continue
                    wanted[k] = (bases, ids, d)
                    trees_of[k] = trees
                    after[k] = {"ids": ids_key, "dirs": sorted(trees)}
                    changed_keys.add(k)

            def sharers(recs: dict) -> dict[str, set[str]]:
                out: dict[str, set[str]] = {}
                for k, rec in recs.items():
                    for x in rec.get("dirs", []):
                        out.setdefault(x, set()).add(k)
                return out
            now_by_dir, before_by_dir = sharers(after), sharers(before)
            dirty = {x for k in changed_keys for x in after[k]["dirs"]}
            dirty |= {x for x, ks in now_by_dir.items() if ks != before_by_dir.get(x, set())}
            for rel_dir in sorted(dirty):
                merged: dict[str, str] = {}
                buildable = True
                for k in sorted(now_by_dir.get(rel_dir, ())):
                    if k not in wanted:                      # kept as it was (files missing): can't rebuild from it
                        buildable = False
                        break
                    if k not in trees_of:
                        bases, ids, d = wanted[k]
                        trees_of[k] = _files(db, bases, ids, d)
                    merged.update(trees_of[k].get(rel_dir, {}))
                if buildable and all(store.has(cs) for cs in set(merged.values())):
                    _build(root, store, rel_dir, merged)
                    changed = True
                else:                                        # not built: what changed is tried again next time
                    for k in now_by_dir.get(rel_dir, ()):
                        if k in changed_keys:
                            if k in before:
                                after[k] = before[k]
                            else:
                                after.pop(k, None)
        wanted_dirs = {x for rec in after.values() for x in rec["dirs"]}
        for rec in before.values():
            for x in rec.get("dirs", []):
                if x not in wanted_dirs and _remove(root / x):
                    changed = True
        # Marked trees nothing wants — a moved repository's, a build a crash cut short.
        for base in every_base:
            bdir = root / base
            if not disk_io.ops.is_dir(bdir) or disk_io.ops.is_symlink(bdir):
                continue
            for entry in disk_io.ops.iterdir(bdir):
                rel = f"{base}/{entry.name}"
                if DATED_DIR.fullmatch(entry.name) and rel not in wanted_dirs and _remove(entry):
                    changed = True
        if after != before:
            db.set_meta(key, json.dumps(after, sort_keys=True))
    return changed


def expected(db, roots, r) -> dict[str, str]:
    files = {}
    records = json.loads(db.get_meta(f"dated:{r.name}") or "{}")
    if not records:
        return files
    for repo in sorted(roots.placed_in(db, r)):
        bases = sorted(db.repo_state(repo).bases, key=len, reverse=True)
        for day, ids in days(db, roots.store(r), repo).items():
            rec = records.get(f"{repo}|{day}")
            if isinstance(rec, dict) and rec.get("ids") == _points_key(db, ids):
                for directory, rows in _files(db, bases, ids, day).items():
                    files.update({f"{directory}/{path}": cs for path, cs in rows.items()})
    return files


def valid_until(directory: Path):
    """The Valid-Until of the Release in `directory`, or None."""
    for name in ("Release", "InRelease"):
        try:
            text = disk_io.ops.read_text(directory / name, errors="replace")
        except OSError:
            continue
        found, until = _until_in(text)
        if found:
            return until
    return None


def _until_in(text: str):
    """(whether a Release or InRelease states a Valid-Until, when)."""
    from email.utils import parsedate_to_datetime
    for line in text.splitlines():
        if line.startswith("Valid-Until:"):
            try:
                until = parsedate_to_datetime(line.split(":", 1)[1].strip())
                return True, until if until.tzinfo else None
            except (TypeError, ValueError, OverflowError):
                return True, None
        if line[:1].isspace() or line.endswith(":"):
            break
    return False, None


REFUSED = "past its Valid-Until ({:%Y-%m-%d}): apt refuses it unless its sources line says [check-valid-until=no]"


def expired_point(db, store, point_id: int, now=None) -> str | None:
    """What to say when serving a point whose Release is past its Valid-Until;
    None: it isn't, or the site layer it is served through drops it."""
    from datetime import datetime, timezone
    track = db.track(db.point(point_id).track)
    layer = db.layer(track.repo)
    if layer is not None and layer.drop_valid_until:
        return None
    files = db.point_files(point_id)
    for name in ("Release", "InRelease"):
        cs = files.get(f"{track.name}/{name}")
        if cs is None or not store.has(cs):
            continue
        found, until = _until_in(disk_io.ops.read_text(store.path(cs), errors="replace"))
        if found:
            return REFUSED.format(until) if until and until < (now or datetime.now(timezone.utc)) else None
    return None


def urls(db, roots) -> list[tuple[str, str]]:
    """(repository label, `host/path/@YYYY-MM-DD/`) for each dated tree."""
    labels = {s.repo: s.label for s in db.repo_states()}
    out = []
    for r in roots.all:
        for k, rec in sorted(json.loads(db.get_meta(f"dated:{r.name}") or "{}").items()):
            if isinstance(rec, dict):
                out += [(labels.get(k.split("|", 1)[0], "?"), x + "/") for x in rec.get("dirs", [])]
    return sorted(out, key=lambda x: (x[0], x[1]))


def expired(db, roots, now=None) -> list[tuple[str, str]]:
    """(label, dated URL) of each dated tree holding a Release past its
    `Valid-Until`: apt refuses those unless told not to check."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    root_of = {}
    for r in roots.all:
        for k, rec in json.loads(db.get_meta(f"dated:{r.name}") or "{}").items():
            if isinstance(rec, dict):
                for x in rec.get("dirs", []):
                    root_of[x] = Path(r.path)
    out = []
    for label, url in urls(db, roots):
        tree = root_of.get(url.rstrip("/"))
        dists = tree / url / "dists" if tree is not None else None
        if dists is None or not disk_io.ops.is_dir(dists):
            continue
        for suite in disk_io.ops.iterdir(dists):
            until = valid_until(suite)
            if until and until < now:
                out.append((label, url))
                break
    return out


def sources_line(url: str, suite: str, components: list[str]) -> str:
    """The sources.list line that pins a client to a dated URL."""
    return " ".join(["deb", url, suite, *(components or ["main"])])
