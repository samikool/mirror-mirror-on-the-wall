"""PyPI and VS Code kept merged: the last merge plus each network's new points.

A merge only grows. Of one file (or one extension version for one platform)
that several points name, the newest of them says everything: its bytes,
whether it is yanked, what it needs. So the merge keeps, beside the pages it
is made of, from which day each word is (`dates`): a point that arrives late
adds what nobody else had and never talks over a newer one. What leaves it:
what is blocked, and an extension the newest malicious list names.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from copy import deepcopy

from mmw.core import disk_io
from mmw.core.compress import gzipped
from mmw.site.recipe import MADE, Plan, Recipe, current, input_of, made, parts_said, raws

PYPI_DATES = "pypi-data/merged.json.gz"
VSCODE_DATES = "vscode-gallery/merged.json.gz"
CATALOG = "vscode-gallery/catalog.json"
UPDATES = "vscode-gallery/updates.json"


def _load(store, checksum: str | None, empty):
    if checksum is None:
        return empty
    data = disk_io.ops.read_bytes(store.path(checksum))
    return json.loads(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)


def _pack(data) -> bytes:
    return gzipped(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def _spread(value, names) -> dict[str, str]:
    """The date of each of `names`: one for all, or each its own."""
    return dict.fromkeys(names, value) if isinstance(value, str) else {n: value.get(n, "") for n in names}


def _gather(dates: dict):
    """One date when all are the same (what `_spread` takes apart)."""
    found = {v if isinstance(v, str) else "" for v in dates.values()}
    return next(iter(found)) if len(found) == 1 and "" not in found else dates


def _dates_file(repo: str) -> str:
    return PYPI_DATES if repo == "pypi" else VSCODE_DATES


class _Merge:
    """A merge being made: its files, and from when each word on them is."""

    def __init__(self, db, store, point, *, whole: bool = True):
        self.store, self.date = store, point.date
        self.files = db.point_files(point.id)
        dates = self.files.pop(self.DATES, None)
        self.dates = _load(store, dates, {}) if made(db, point) is not None else {}
        self.clashes: list[tuple[str, str]] = []          # (what, its line)
        self.left: list[str] = []                         # lines: what left it by itself

    def _paths(self, paths) -> dict[str, str]:
        return {p: self.dates.get("paths", {}).get(p, self.date) for p in paths}

    def fold_paths(self, other: "_Merge") -> None:
        """What no package names (a list, the renderer): the newer one's."""
        mine, theirs = self._paths(self.others()), other._paths(other.others())
        for p, date in theirs.items():
            if p not in mine or (date >= mine[p] and other.readable(p)):
                self.files[p], mine[p] = other.files[p], date
        self.dates["paths"] = mine

    def readable(self, _path: str) -> bool:
        return True


# ── PyPI ─────────────────────────────────────────────────────────────────────

def _served(record: dict) -> str:
    return record["url"].split("://", 1)[-1]


class PypiMerge(_Merge):
    """`shards`: key → its projects, read when they are needed; a shard both
    sides have byte for byte is never read."""
    DATES = PYPI_DATES

    def __init__(self, db, store, point):
        from mmw.providers.pypi.simple import SHARD_DIR
        super().__init__(db, store, point)
        self.at = {p.rsplit("/", 1)[1].split(".", 1)[0]: p for p in self.files if p.startswith(SHARD_DIR + "/")}
        self.checksums = {k: self.files.pop(p) for k, p in self.at.items()}
        self.read: dict[str, dict] = {}
        self.when: dict = {k: self.dates.get("shards", {}).get(k, self.date) for k in self.checksums}
        self.changed: set[str] = set()

    def others(self) -> list[str]:
        return [p for p in self.files if not p.startswith("files.pythonhosted.org/")]

    def shard(self, key: str) -> dict:
        if key not in self.read:
            self.read[key] = _load(self.store, self.checksums.get(key), {"projects": {}})["projects"]
        return self.read[key]

    def _project_dates(self, key: str, name: str, filenames) -> dict[str, str]:
        of = self.when.get(key, self.date)
        return _spread(of if isinstance(of, str) else of.get(name, self.date), filenames)

    def _split(self, key: str) -> dict:
        """The shard's dates by project, to change some."""
        of = self.when.get(key, self.date)
        if isinstance(of, str):
            of = self.when[key] = dict.fromkeys(self.shard(key), of)
        return of

    def fold(self, other: "PypiMerge", only=None) -> None:
        from mmw.providers.pypi.simple import shard_key
        gone: set[str] = set()                            # paths whose file lost its name to another's bytes
        take = set() if only is not None else None        # only these projects: the paths they bring
        for key in sorted({shard_key(n) for n in only} if only is not None else other.checksums):
            if only is None and self.checksums.get(key) == other.checksums.get(key) and key not in self.changed \
                    and isinstance(self.when.get(key), str) and isinstance(other.when[key], str):
                self.when[key] = max(self.when[key], other.when[key])
                continue
            for name, entry in other.shard(key).items():
                if only is not None and name not in only:
                    continue
                self._fold_project(key, name, entry, other, gone, take)
        for path, cs in other.files.items():
            if path.startswith("files.pythonhosted.org/") and (take is None or path in take):
                self.files.setdefault(path, cs)
        if gone:
            for p in gone:
                self.files.pop(p, None)
                self.files.pop(p + ".metadata", None)
        if only is None:
            self.fold_paths(other)
            self.date = max(self.date, other.date)

    def _fold_project(self, key, name, entry, other, gone, take) -> None:
        shard, dates = self.shard(key), self._split(key)
        have = shard.get(name)
        mine = {f["filename"]: f for f in have["files"]} if have else {}
        when = self._project_dates(key, name, mine) if have else {}
        theirs = other._project_dates(key, name, [f["filename"] for f in entry["files"]])
        out = dict(mine)
        for f in entry["files"]:
            fn, date = f["filename"], theirs[f["filename"]]
            if take is not None:
                take |= {_served(f), _served(f) + ".metadata"}
            old = mine.get(fn)
            if old is None:
                out[fn], when[fn] = f, date
                continue
            newer = date >= when[fn]
            win, lose = (f, old) if newer else (old, f)
            if win["sha256"] != lose["sha256"]:
                self.clashes.append((f"{fn} {' '.join(sorted((win['sha256'][:12], lose['sha256'][:12])))}",
                                     f"{fn} came with two contents — the newer point's is served"))
                gone.add(_served(lose))
            elif win.get("metadata") is None and lose.get("metadata"):
                win = {**win, "metadata": lose["metadata"]}         # the same wheel: what it says of itself
            out[fn] = win
            when[fn] = max(when[fn], date)
        files = [out[fn] for fn in sorted(out)]
        dates[name] = _gather(when)
        if have and files == have["files"]:
            return
        self.changed.add(key)
        if files == entry["files"]:
            shard[name] = entry
        else:
            from mmw.providers.pypi.simple import entry_of
            from mmw.site.pypi_layer import _records_of
            shard[name] = entry_of(name, *_records_of({"name": name, "files": files}))

    def drop(self, names) -> list[str]:
        from mmw.providers.pypi.simple import shard_key
        found = []
        for name in sorted(names):
            key = shard_key(name)
            if key not in self.checksums and key not in self.read or name not in self.shard(key):
                continue
            self._split(key).pop(name, None)
            for f in self.shard(key).pop(name)["files"]:
                self.files.pop(_served(f), None)
                self.files.pop(_served(f) + ".metadata", None)
            self.changed.add(key)
            found.append(name)
        return found

    def finish(self, maker) -> dict[str, str]:
        """Its files, without the dates."""
        from mmw.providers.pypi.simple import SHARD_DIR, shards
        out = dict(self.files)
        for key in set(self.checksums) | self.changed:
            if key not in self.changed:
                out[self.at[key]] = self.checksums[key]
            elif self.read.get(key):
                (body,) = shards(list(self.read[key].values())).values()
                out[f"{SHARD_DIR}/{key}.json.gz"] = maker.add(body)
            else:
                self.when.pop(key, None)
        self.dates["shards"] = {k: _gather(v) if isinstance(v, dict) else v for k, v in self.when.items()}
        return out


# ── VS Code ──────────────────────────────────────────────────────────────────

def _version_id(v: dict) -> str:
    return f"{v.get('version')}|{v.get('targetPlatform') or 'universal'}"


class VscodeMerge(_Merge):
    DATES = VSCODE_DATES

    def __init__(self, db, store, point):
        super().__init__(db, store, point)
        self.catalog = {f"{e['publisher']['publisherName']}.{e['extensionName']}".lower(): e
                        for e in _load(store, self.files.pop(CATALOG, None), [])}
        self.updates = _load(store, self.files.pop(UPDATES, None), {})
        self.whens = {i: self.dates.get("extensions", {}).get(i, self.date) for i in self.catalog}
        self.builds = {f"{i}/{q}": self.dates.get("builds", {}).get(f"{i}/{q}", self.date)
                       for i, qs in self.updates.items() for q in qs}

    def others(self) -> list[str]:
        from mmw.providers.vscode.publish import GALLERY_HOST, STATIC_HOSTS
        return [p for p in self.files if (h := p.split("/", 1)[0]) != STATIC_HOSTS[0] and not GALLERY_HOST.fullmatch(h)]

    def readable(self, path: str) -> bool:
        return path != _list_path() or _listed(self.store, self.files.get(path)) is not None

    @staticmethod
    def _assets(v: dict) -> list[str]:
        from mmw.providers.vscode.provider import asset_repo_path
        return [p for f in v.get("files", []) if (p := asset_repo_path(f.get("source", "")))]

    def _dates(self, ident: str) -> dict[str, str]:
        return _spread(self.whens[ident], ["", *(_version_id(v) for v in self.catalog[ident]["versions"])])

    def fold(self, other: "VscodeMerge", only=None) -> None:
        mine_of: dict[str, bool] = {}                     # a path both have with other bytes → mine stays
        differ = {p for p, cs in other.files.items() if self.files.get(p, cs) != cs}
        take: set[str] = set()
        for ident, ext in other.catalog.items():
            if only is not None and ident not in only:
                continue
            if only is not None:
                take |= {p for v in ext["versions"] for p in self._assets(v)}
            have = self.catalog.get(ident)
            if have is None:
                self.catalog[ident], self.whens[ident] = ext, other.whens[ident]
                continue
            when, theirs = self._dates(ident), other._dates(ident)
            versions = {_version_id(v): v for v in have["versions"]}
            for v in ext["versions"]:
                vid = _version_id(v)
                stays = vid in versions and theirs[vid] < when[vid]
                for p in self._assets(v) if differ else ():
                    if p in differ:
                        mine_of[p] = stays
                        what = f"{ident} {v.get('version')} {v.get('targetPlatform') or 'universal'}"
                        both = " ".join(sorted((self.files[p][:12], other.files[p][:12])))
                        self.clashes.append((f"{what} {both}", f"{what} came with two contents — the newer "
                                             "point's is served"))
                if not stays:
                    versions[vid], when[vid] = v, theirs[vid]
            top = ext if theirs[""] >= when[""] else have
            when[""] = max(theirs[""], when[""])
            from mmw.providers.vscode.publish import _version_key
            order = sorted(versions.values(), key=lambda v: str(v.get("targetPlatform") or ""))
            merged = {**top, "versions": sorted(order, key=_version_key, reverse=True)}
            self.catalog[ident] = ext if merged == ext else have if merged == have else merged
            self.whens[ident] = _gather(when)
        listed = {p for p in other.others()}
        for p, cs in other.files.items():
            if p in listed or (only is not None and p not in take):
                continue
            if p not in self.files or not mine_of.get(p, other.date < self.date):
                self.files[p] = cs
        if only is not None:
            return
        for ident, qualities in other.updates.items():
            for quality, theirs in qualities.items():
                at, slot = f"{ident}/{quality}", self.updates.setdefault(ident, {})
                have, date = slot.get(quality), other.builds[f"{ident}/{quality}"]
                if have is None:
                    slot[quality], self.builds[at] = theirs, date
                    continue
                newer = date >= self.builds[at]
                old, new = (have, theirs) if newer else (theirs, have)
                slot[quality] = {**new, "builds": {**old["builds"], **new["builds"]}}
                self.builds[at] = max(self.builds[at], date)
        self.fold_paths(other)
        self.date = max(self.date, other.date)
        flagged = _listed(self.store, self.files.get(_list_path())) or set()
        for ident in self.drop(flagged):
            from mmw.site.versionref import day
            self.left.append(f"{ident} is on the malicious list of {day(self.dates['paths'][_list_path()])} — "
                             "gone from the merge")

    def drop(self, names) -> list[str]:
        found = [i for i in sorted(names) if i in self.catalog]
        for ident in found:
            for v in self.catalog.pop(ident)["versions"]:
                for p in self._assets(v):
                    self.files.pop(p, None)
            self.whens.pop(ident)
        return found

    def finish(self, maker) -> dict[str, str]:
        out = dict(self.files)
        out[CATALOG] = maker.add(json.dumps([self.catalog[i] for i in sorted(self.catalog)], sort_keys=True).encode())
        out[UPDATES] = maker.add(json.dumps(self.updates, sort_keys=True).encode())
        self.dates["extensions"], self.dates["builds"] = self.whens, self.builds
        return out


def _list_path() -> str:
    from mmw.providers.vscode.provider import MALICIOUS_URL, asset_repo_path
    return asset_repo_path(MALICIOUS_URL)


def _listed(store, checksum: str | None) -> "set[str] | None":
    """The ids a malicious list names; None: there is none, or it isn't one."""
    from mmw.providers.vscode.provider import _malicious_ids
    if checksum is None:
        return None
    try:
        return _malicious_ids(disk_io.ops.read_bytes(store.path(checksum)))
    except (OSError, ValueError):
        return None


# ── the plan ─────────────────────────────────────────────────────────────────

def network_of(db, track, point) -> str:
    """The network whose bundle brought a point ("": adopted here)."""
    if point.bundle:
        return point.bundle.partition(" ")[2]
    return next((n for n, ident in db.newest_brought(track.id).items() if ident == point.ident), "")


def plan_union(db, store, track, recipe: Recipe, *, days=(), returning=(),
               cached: bool = False) -> Plan | None:
    """The last merge plus each network's points since — or, for one that
    starts, `days`, else each network's newest. `returning`: packages just
    unblocked, brought back from any point still here."""
    from mmw.site.timeline import is_complete
    recipe = deepcopy(recipe)
    newest = input_of(db, store, track, cached=cached)
    base = current(db, track) if recipe.last else None
    if base is not None and is_complete(db, store, base.id, cached=cached):
        base = None
    if newest is None and base is None and not days:
        return None
    by_network: dict[str, list] = {}
    for p in raws(db, db.points(track.id, waiting=False)) if newest is not None else ():        # newest first
        if (p.date, p.stamp) <= (newest.date, newest.stamp) and not is_complete(db, store, p.id):
            by_network.setdefault(network_of(db, track, p), []).append(p)
    folding: list[tuple] = []
    for network, points in by_network.items():
        since = tuple(recipe.folded.get(network, ())) if base is not None else ()
        if since:
            folding += [(network, p) for p in points if (p.date, p.stamp) > since]
        elif not days:
            folding.append((network, points[0]))
    if days:
        base, folding = None, [(network_of(db, track, p), p) for p in days]
    if base is None:
        recipe.folded, recipe.parts = {}, {}
    folding.sort(key=lambda np: (np[1].date, np[1].stamp, np[1].id))
    for network, p in folding:
        recipe.folded[network] = max(tuple(recipe.folded.get(network, ("", ""))), (p.date, p.stamp))
        recipe.parts[network] = recipe.folded[network][0]
    if days:                                       # what is here and wasn't named stays out: only later points join
        for network, points in by_network.items():
            recipe.folded[network] = max(tuple(recipe.folded.get(network, ("", ""))), (points[0].date, points[0].stamp))
    recipe.folded = {n: list(v) for n, v in recipe.folded.items()}
    if base is not None and not folding and not returning and recipe.blocked == recipe.in_force:
        return Plan(recipe, base)
    if base is None and not folding:
        return None
    recipe.in_force = list(recipe.blocked)
    parts = dict(recipe.parts)
    p = Plan(recipe, lines=[f"combined: {parts_said({n or 'adopted': d for n, d in parts.items()})}"])
    p.write = lambda maker: _write(db, store, track, p, base, [x for _n, x in folding], returning, parts, maker)
    return p


def _write(db, store, track, p: Plan, base, folding, returning, parts, maker):
    from mmw.site.tracks import content_ident
    from mmw.site.versionref import day
    kind = PypiMerge if track.repo == "pypi" else VscodeMerge
    recipe = p.recipe
    first, *rest = [base, *folding] if base is not None else folding
    merge = kind(db, store, first)
    for point in rest:
        merge.fold(kind(db, store, point))
    if returning:
        from mmw.site.timeline import is_complete
        for point in db.points(track.id, waiting=False):
            if point.id != first.id and not is_complete(db, store, point.id):
                merge.fold(kind(db, store, point), only=set(returning))
    merge.drop(recipe.blocked)
    for what, line in merge.clashes:
        if what not in recipe.said:
            recipe.said.append(what)
            p.lines.append(line)
    p.lines += merge.left
    files = merge.finish(maker)
    for point in folding[-1:]:
        if db.point_files(point.id) == files:
            return point                               # it has everything: served as it came
    if lacking := next((f for f, cs in files.items() if not maker.has(cs)), None):
        raise ValueError(f"{lacking} is not in the store — bring it with a full bundle")
    ident = MADE + content_ident(files).split(":", 1)[1]        # the same content on another day is that point again
    files = {**files, merge.DATES: maker.add(_pack(merge.dates))}
    return ident, max(merge.date, *parts.values()), files, {
        "tracked": True, "parts": parts, "from": sorted({day(d) for d in parts.values()}), "blocked": recipe.blocked}


class _Look:
    """A `Maker` that writes nothing: for a preview."""

    def __init__(self, store):
        self.store, self.new, self.sizes, self.warnings = store, set(), {}, []

    def add(self, body: bytes) -> str:
        cs = hashlib.sha256(body).hexdigest()
        self.new.add(cs)
        return cs

    def has(self, checksum: str) -> bool:
        return checksum in self.new or self.store.has(checksum)


def says(db, store, track, old: Recipe | None, p: Plan, label: str) -> list[str]:
    """What carrying `p` out changes for clients."""
    from mmw.core.point_diff import diff, packages_of
    from mmw.site.ops import _served_points
    if p.point is not None:
        return [f"{label}: nothing new to combine — every network's newest point is in it already"]
    got = p.write(_Look(store))
    after = got[2] if isinstance(got, tuple) else db.point_files(got.id)
    served = _served_points(db, track.repo).get(track.id)
    change = diff(packages_of(db.point_files(served) if served else {}, lambda _p: None),
                  packages_of(after, lambda _p: None))
    lines = [f"{label}: what each network sends is served together from now on, until it is blocked or the merge is "
             "started again."] if old is None or not p.recipe.last else [f"{label}:"]
    lines += [f"  {line}" for line in p.lines]
    for word, rows, at in (("served in addition", change.added, 3), ("no longer served", change.removed, 2),
                           ("served in a newer version", change.upgraded, 3), ("in an older one", change.downgraded, 3)):
        if rows:
            some = ", ".join(f"{r[0]} {r[at]}".strip() for r in rows[:5])
            lines.append(f"  {len(rows)} package{'s' * (len(rows) != 1)} {word}: {some}"
                         + (f" and {len(rows) - 5} more" if len(rows) > 5 else ""))
    before = set(old.blocked) if old else set()
    if new := sorted(set(p.recipe.blocked) - before):
        lines.append(f"  blocked until it is unblocked, also if a bundle brings it: {', '.join(new)}")
    if back := sorted(before - set(p.recipe.blocked)):
        lines.append(f"  unblocked: {', '.join(back)} — what no point here has comes with the next bundle that does")
    return lines
