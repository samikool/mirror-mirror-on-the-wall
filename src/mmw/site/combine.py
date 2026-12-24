"""Selections: which slice of a suite each point covers, and combining
slices from different days into one served point, kept up from then on.

A point is one upstream `Release` with the files this mirror holds of it —
some architectures and components. Two points of the same `Release` merge
by union (phase 1). Points from different days stay separate; combining
them (amd64 from the 2nd, arm64 from the 1st) needs a `Release` upstream
never signed, so mmw writes one, re-signs it with a site key, and serves
that key beside the repository — and says so before doing it.
"""
from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from dataclasses import dataclass, field

from mmw.core import disk_io
from mmw.site.recipe import (
    MADE, UNIONS, Plan, Recipe, again_command, carry_out, current, describe, input_of, line_of_days, made, parts_said, plan, raws,
)

# A component's slice: its binary-ARCH or source indexes — and its
# debian-installer/binary-ARCH ones, which go with that architecture's.
_SLICE = re.compile(r"([^/]+)/(debian-installer/)?(binary-([^/]+)|source)/")
_SIGNATURES = ("Release", "InRelease", "Release.gpg")
# Other files of one architecture: dists/noble/Contents-amd64.gz,
# main/cnf/Commands-amd64.xz, main/dep11/Components-amd64.yml.gz, main/installer-amd64/…
_OF_ARCH = re.compile(r"(?:([^/]+)/)?(?:[^/]+/)*(?:Contents|Commands|Components)-(?:udeb-)?([a-z0-9][a-z0-9-]*)(?:\.[^/]*)?")
_INSTALLER = re.compile(r"([^/]+)/installer-([^/]+)/")


def selection(files: dict[str, str], track: str) -> dict[str, list[str]]:
    """{"arches": [...], "components": [...]} the point's indexes cover."""
    arches, comps = set(), set()
    prefix = track + "/" if track else ""
    for path in files:
        if not path.startswith(prefix) or "/by-hash/" in path:
            continue
        m = _SLICE.match(path[len(prefix):])
        name = path.rsplit("/", 1)[-1]
        if m and name.startswith(("Packages", "Sources")):
            if m.group(2):                  # installer indexes: their arch's main ones say it
                continue
            comps.add(m.group(1))
            arches.add(m.group(4) or "source")
    return {"arches": sorted(arches), "components": sorted(comps)}


def slices(files, track: str) -> list[str]:
    """The "component/binary-ARCH" and "component/source" whose indexes these files hold."""
    prefix = track + "/" if track else ""
    out = set()
    for path in files:
        m = _SLICE.match(path[len(prefix):]) if path.startswith(prefix) else None
        if m and not m.group(2) and _is_index(path[len(prefix):]):
            out.add(f"{m.group(1)}/{m.group(3)}")
    return sorted(out)


def arch_of(piece: str) -> str:
    return piece.rsplit("/", 1)[1].removeprefix("binary-")


def _selection_of(db, point_id: int, track: str) -> dict[str, list[str]]:
    """A point's slice — worked out from its files once, then kept: also
    which pairs of the two there are ("slices")."""
    import sqlite3
    got = db.point_selection(point_id)
    if got is None or "slices" not in got:
        files = db.point_files(point_id)
        got = {**selection(files, track), "slices": slices(files, track)}
        try:
            db.set_point_selection(point_id, got)
        except sqlite3.OperationalError:            # a busy database (an apply): worked out again next time
            pass
    return got


def narrowed(db, repo: str, before: dict[int, int], after: dict[int, int]) -> list[str]:
    """One line per track whose point in `after` covers fewer architectures or
    components than its point in `before` ({track id: point id} each), and
    how to serve both again."""
    from mmw.site.ops import suite_of
    from mmw.site.versionref import day
    state = db.repo_state(repo)
    label = state.label if state is not None else repo
    out = []
    for tid, new_id in sorted(after.items()):
        old_id = before.get(tid)
        track = db.track(tid)
        if old_id is None or old_id == new_id or track is None or not track.name:
            continue
        old, new = _selection_of(db, old_id, track.name), _selection_of(db, new_id, track.name)
        lost_arches = [a for a in old["arches"] if a not in new["arches"]]
        lost_comps = [c for c in old["components"] if c not in new["components"]]
        if not lost_arches and not lost_comps:
            continue
        has = ",".join(new["arches"]) or "nothing"
        if lost_comps:
            has += " · " + ",".join(new["components"])
        lost = ",".join(lost_arches + lost_comps)
        suite = suite_of(track)
        new_day, old_day = day(db.point(new_id).date), day(db.point(old_id).date)
        fix = (f"mmw site combine '{label}' {new_day} {old_day} --track {suite} --key KEY serves both from now on "
               "(re-signed with this site's key)")
        recipe = Recipe.of(track)
        if recipe is not None:                      # kept combined, without what went
            more = [*(f"--arch {a}" for a in [*recipe.arches, *lost_arches]),
                    *(f"--component {c}" for c in [*recipe.components, *lost_comps] if lost_comps)]
            fix = f"mmw site combine '{label}' --track {suite} {' '.join(more)} keeps it too"
        out.append(f"{suite} now serves {has} — {old_day} also had {lost}: {fix}")
    return out


def narrowing(db, repo: str) -> list[str]:
    """What `narrowed` says of each track's served point against the newest
    older held point of that track that covers more."""
    from mmw.site.ops import _served_points
    served = _served_points(db, repo)
    lines = []
    for tid, pid in served.items():
        track = db.track(tid)
        if track is None or not track.name or track.recipe:      # a recipe says itself what it keeps
            continue
        mine = _selection_of(db, pid, track.name)
        date = db.point(pid).date
        wider = next((p.id for p in db.points(tid, waiting=False) if p.id != pid and p.date < date
                      and (set(_selection_of(db, p.id, track.name)["arches"]) - set(mine["arches"])
                           or set(_selection_of(db, p.id, track.name)["components"]) - set(mine["components"]))),
                     None)
        if wider is not None:
            lines += narrowed(db, repo, {tid: wider}, {tid: pid})
    return lines


def notes(db, repo: str) -> dict[int, str]:
    """Point id → what it covers ("amd64,arm64 · main"), what it has that
    what its suite serves lacks, and whether mmw signed it (combined)."""
    from mmw.site.ops import _served_points
    served = _served_points(db, repo)
    out = {}
    for t in db.tracks(repo):
        if not t.name:
            pts = db.points(t.id, waiting=False)
            line = {p.id for p in line_of_days(db, pts)}
            for p in pts:
                if p.id not in line:
                    out[p.id] = "in that day's combined point"
                elif of := made(db, p):
                    out[p.id] = f"combined from {parts_said({n or 'adopted': d for n, d in of['parts'].items()})}"
            continue
        pts = db.points(t.id, waiting=False)
        if not pts:
            continue
        line = {p.id for p in line_of_days(db, pts)}
        sel = {p.id: _selection_of(db, p.id, t.name) for p in pts}
        # Compared with what is served (it may not be the newest): else the newest.
        base_id = served.get(t.id) if served.get(t.id) in sel else pts[0].id
        base = sel[base_id]
        for p in pts:
            s = sel[p.id]
            words = [f"{','.join(s['arches']) or '—'} · {' '.join(s['components']) or '—'}"]
            extra = [a for a in s["arches"] if a not in base["arches"]] + \
                    [c for c in s["components"] if c not in base["components"]]
            if p.id != base_id and extra:
                words.append(f"has {', '.join(extra)}; what is served doesn't" if base_id != pts[0].id
                             else f"has {', '.join(extra)}; the newest doesn't")
            if of := made(db, p):
                words.append(f"mmw-signed ({of['key']}), combined from "
                             + (parts_said(short_slices(dates_by_slice(db, p, t))) if "slices" in of
                                else ", ".join(of["from"])))
            elif p.id not in line:
                words.append("in that day's combined point")
            out[p.id] = " · ".join(words)
    return out


@dataclass
class CombineResult:
    point: int | None
    suite: str
    key: str | None
    key_url: str | None
    sources: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def dates_by_slice(db, point, track) -> dict[str, tuple[str, str, str]]:
    """Each slice a point has: (date, stamp, ident) of the upstream point it is from."""
    of = made(db, point)
    if of is None:
        return {s: (point.date, point.stamp, point.ident) for s in _selection_of(db, point.id, track.name)["slices"]}
    if "slices" in of:
        return {s: tuple(v) for s, v in of["slices"].items()}
    oldest = min(of["from"]).replace("-", "") + "T000000Z"       # by an older mmw, which kept only the days
    return {s: (oldest, "", "") for s in _selection_of(db, point.id, track.name)["slices"]}


def short_slices(dates: dict[str, tuple]) -> dict[str, str]:
    """{architecture: date}, or by component too where its components differ."""
    by_arch: dict[str, dict[str, str]] = {}
    for piece, (date, *_x) in dates.items():
        by_arch.setdefault(arch_of(piece), {})[piece.rsplit("/", 1)[0]] = date
    out = {}
    for arch, comps in by_arch.items():
        if len({d[:8] for d in comps.values()}) == 1:
            out[arch] = max(comps.values())
        else:
            out.update({f"{arch} {c}": d for c, d in comps.items()})
    return out


@dataclass
class _Source:
    """One point slices are taken from."""
    point: object
    dates: dict[str, tuple]           # slice → (date, stamp, ident)
    made: dict | None
    files: dict[str, str] = field(default_factory=dict)
    parsed: tuple = ()

    def date_of(self, rel: str) -> tuple:
        """When the file `rel` of no slice is from."""
        if self.made is not None:
            return tuple(self.made.get("paths", {}).get(rel) or ("", ""))
        return self.point.date, self.point.stamp


def plan_slices(db, store, track, recipe: Recipe, *, again: bool = False, cached: bool = False) -> Plan | None:
    """Each slice of the recipe from the newest day that has it, up to the
    point the suite would serve by itself. That point has them all: it is
    the result as it is. `again`: a key made anew under the same name signs."""
    from mmw.site.timeline import is_complete
    from mmw.site.versionref import day
    recipe = deepcopy(recipe)
    newest = input_of(db, store, track, cached=cached)
    if newest is None:
        return None
    last = current(db, track)
    if last is not None and is_complete(db, store, last.id, cached=cached):
        last = None
    until = (newest.date, newest.stamp)
    best: dict[str, tuple] = {}                          # slice → (its date, stamp, rank, source)
    for p in db.points(track.id, waiting=False):
        of = made(db, p)
        if (of is None and (p.date, p.stamp) > until) or is_complete(db, store, p.id):
            continue
        src = _Source(p, dates_by_slice(db, p, track), of)
        for piece, (date, stamp, ident) in src.dates.items():
            if (date, stamp) > until:
                continue
            rank = 1 if of is None else 0
            if last is not None and p.id == last.id and of is not None:
                # As good as the day it is from — unless that one gained files or was mended since.
                there = db.point_by_ident(track.id, ident)
                rank = 2 if there is None or db.files_changed(there.id) == of.get("seen", {}).get(ident, "") else 0
            if piece not in best or (date, stamp, rank) > best[piece][:3]:
                best[piece] = (date, stamp, rank, src)
    own = set(_selection_of(db, newest.id, track.name)["slices"])
    if not best:
        from mmw.site.ops import suite_of
        raise ValueError(f"{suite_of(track)} has no architecture or component slices to combine — a flat "
                         "repository is one slice: serve the point you want instead")
    wanted = own | {p for p in best if arch_of(p) in recipe.arches and p.rsplit("/", 1)[0] in recipe.components}
    chosen = {p: best[p] for p in sorted(wanted)}
    lines = [f"no point here has {a} yet — it joins when one does" for a in recipe.arches
             if a not in {arch_of(p) for p in best}]
    if wanted == own and all(v[:2] == until for v in chosen.values()):
        return Plan(recipe, newest, lines=[*lines, f"{day(newest.date)} has every slice: served as it is, with "
                                                   "upstream's signature"])
    of = made(db, last) if last is not None else None
    if of is not None and set(of.get("slices", ())) == wanted and of["key"] == recipe.key \
            and all(v[3].point.id == last.id for v in chosen.values()) \
            and not (again and _fingerprint(db, recipe.key) != of.get("fingerprint")):
        return Plan(recipe, last)
    parts = short_slices({p: v for p, v in chosen.items()})
    return Plan(recipe, lines=[*lines, f"combined: {parts_said(parts)}"],
                write=lambda maker: _write(db, store, track, recipe, chosen, maker))


def _fingerprint(db, key: str | None) -> str | None:
    from mmw.core.signing import Keyring
    keyring = Keyring(db.home)
    try:
        return next((k.fingerprint for k in keyring.list() if k.name == key), None)
    finally:
        keyring.stop_agent()


def no_key(key: str | None) -> ValueError:
    return ValueError(f"no signing key {key!r} here — make one (mmw site signing-key generate {key}) "
                      "or import one (mmw site signing-key import NAME --file KEY)")


def _named_pool(store, src: _Source, track: str, pieces: set[str], base: str) -> dict[str, str]:
    """The pool files of `src` those of its slices name — every one it has
    when all its slices are taken (or an index can't be read)."""
    from mmw.site.tracks import _DECOMPRESS, _index_lines, _indexes, _referenced
    prefix = track + "/"
    pool = {p: cs for p, cs in src.files.items() if not p.startswith(prefix) and "/mmw-keys/" not in p}
    if pieces >= set(src.dates) and src.made is None:
        return pool
    held = {p: cs for p, cs in src.files.items()
            if p.startswith(prefix) and _slice_of(p[len(prefix):]) in pieces}
    names: set[str] = set()
    for stem, variants in _indexes(held, track).items():
        for v in variants:
            ext = v[len(stem):]
            if ext not in _DECOMPRESS:
                continue
            data = disk_io.ops.read_bytes(store.path(held[v]))
            names |= _referenced(_index_lines(data, ext), stem.rsplit("/", 1)[-1], base)
            break
        else:
            return pool
    return {p: cs for p, cs in pool.items() if p in names}


def _slice_of(rel: str) -> str | None:
    m = _SLICE.match(rel)
    # An installer's indexes are their architecture's slice: one day for both.
    return f"{m.group(1)}/{m.group(3)}" if m else None


def _write(db, store, track, recipe: Recipe, chosen: dict[str, tuple], maker) -> tuple:
    """The combined point of `chosen` (slice → (date, stamp, rank, source)):
    each slice's files and its lines of the Release from its own source, what
    belongs to no slice from the newest, a new Release signed with the key."""
    from mmw.core.keys import dearmor
    from mmw.core.signing import Keyring, SigningError
    from mmw.site.versionref import day
    st = db.repo_state(track.repo)
    base = next((b for b in sorted(st.bases, key=len, reverse=True)
                 if track.name.startswith(b + "/") or track.name == b), None)
    if base is None:
        from mmw.site.ops import suite_of
        raise ValueError(f"{suite_of(track)} isn't under any base of {st.label} — "
                         f"pick a suite it serves (mmw site history {st.label})")
    prefix = track.name + "/"
    # Newest first; of one day, upstream's own before a combined one.
    sources = sorted({v[3].point.id: v[3] for v in chosen.values()}.values(),
                     key=lambda s: (max((v[0], v[1]) for v in chosen.values() if v[3] is s), s.made is None), reverse=True)
    for s in sources:
        s.files = db.point_files(s.point.id)
        s.parsed = _parse_release(_release_text(db, store, s.files, track.name).decode("utf-8", "replace"))
    arches = {arch_of(p) for s in sources for p in s.dates} | set(recipe.arches) | {
        a for s in sources for ln in s.parsed[0] if ln.startswith("Architectures:") for a in ln.split()[1:]}

    def owner(rel: str) -> tuple[bool, _Source | None]:
        """(whether `rel` belongs to a slice, the source that slice is from)."""
        piece = _slice_of(rel)
        if piece is None:
            m = _INSTALLER.match(rel) or _OF_ARCH.fullmatch(rel)
            if m is None or m.group(2) not in arches:
                return False, None
            mine = f"binary-{m.group(2)}"
            piece = f"{m.group(1)}/{mine}" if m.group(1) else next(
                (p for p in sorted(chosen, key=lambda p: (not p.startswith("main/"), p)) if p.endswith("/" + mine)), "")
        got = chosen.get(piece)
        return True, got[3] if got else None

    suite_files: dict[str, str] = {}
    paths: dict[str, tuple] = {}                          # a file of no slice → when it is from
    taken: dict[str, _Source] = {}
    for s in sources:
        for path, cs in s.files.items():
            if not path.startswith(prefix):
                continue
            rel = path[len(prefix):]
            if "/by-hash/" in path or rel in _SIGNATURES:
                continue
            of_slice, mine = owner(rel)
            if of_slice:
                if mine is s:
                    suite_files[path] = cs
            elif rel not in paths or s.date_of(rel) > paths[rel]:
                suite_files[path], paths[rel], taken[rel] = cs, s.date_of(rel), s
    pool: dict[str, str] = {}
    for s in sources:
        pieces = {p for p, v in chosen.items() if v[3] is s}
        for path, cs in _named_pool(store, s, track.name, pieces, base).items():
            if pool.setdefault(path, cs) != cs:
                maker.warnings.append(f"{path} differs between the days combined — serving the newest's; "
                                      "an older slice naming it will not verify it")
    # The new Release: each path's lines from the Release of the point it comes from.
    header, order, _ = sources[0].parsed
    body = ""
    for section in order:
        body += f"{section}:\n"
        for rel in sorted({r for s in sources for r in s.parsed[2].get(section, {})}):
            of_slice, src = owner(rel)
            if not of_slice:
                src = taken.get(rel) or next(s for s in sources if rel in s.parsed[2].get(section, {}))
            line = src.parsed[2].get(section, {}).get(rel) if src is not None else None
            if line is not None:
                body += line + "\n"
    sel = selection(suite_files, track.name)
    text = "\n".join(header) + "\n"
    if binary := [a for a in sel["arches"] if a != "source"]:
        text = _set_field(text, "Architectures", " ".join(binary))
    if sel["components"]:
        text = _set_field(text, "Components", " ".join(sel["components"]))
    for gone in ("Valid-Until", "Acquire-By-Hash", "Signed-By"):
        text = _set_field(text, gone, None)
    release = (text + body).encode()
    keyring = Keyring(db.home)
    try:
        key = next((k for k in keyring.list() if k.name == recipe.key), None)
        if key is None:
            raise no_key(recipe.key)
        signed = keyring.clearsign(recipe.key, release), keyring.detach_sign(recipe.key, release)
        public = dearmor(keyring.public_armor(recipe.key))
    except SigningError as e:
        raise ValueError(f"signing with {recipe.key!r} failed: {e}") from None
    finally:
        keyring.stop_agent()
    files = {**pool, **suite_files}
    for rel, data in ((f"{prefix}Release", release), (f"{prefix}InRelease", signed[0]),
                      (f"{prefix}Release.gpg", signed[1]), (f"{base}/mmw-keys/{recipe.key}.gpg", public)):
        files[rel] = maker.add(data)
    if lacking := next((p for p, cs in files.items() if not store.has(cs)), None):
        raise ValueError(f"{lacking} is not in the store — bring it with a full bundle")
    # Dated as the newest day it holds: a later upstream Release still outranks it.
    date = max(v[0] for v in chosen.values())
    seen = {}
    for *_when, s in chosen.values():
        if s.made is None:
            seen[s.point.ident] = db.files_changed(s.point.id)
        else:
            seen.update(s.made.get("seen", {}))
    return (f"{MADE}{hashlib.sha256(release + key.fingerprint.encode()).hexdigest()}", date, files,
            {"key": recipe.key, "fingerprint": key.fingerprint, "tracked": True, "seen": seen,
             "from": sorted({day(v[0]) for v in chosen.values()}),
             "slices": {p: v[3].dates[p] for p, v in chosen.items()}, "paths": paths})


def _release_text(db, store, files: dict[str, str], track: str) -> bytes:
    from mmw.core.apt_index import release_body
    if f"{track}/Release" in files:
        return store.path(files[f"{track}/Release"]).read_bytes()
    return release_body(store.path(files[f"{track}/InRelease"]).read_bytes())


_HASH_SECTIONS = ("MD5Sum", "SHA1", "SHA256", "SHA512")


def _parse_release(text: str) -> tuple[list[str], list[str], dict[str, dict[str, str]]]:
    """(header lines, hash sections in order, section → {path: its line})."""
    header, order, sections, current = [], [], {}, None
    for ln in text.splitlines():
        if ln[:1].isspace():
            if current is not None:
                parts = ln.split()
                if len(parts) == 3:
                    sections[current][parts[2]] = ln
            continue
        name = ln.split(":", 1)[0]
        if ln.endswith(":") and name in _HASH_SECTIONS:
            current = name
            order.append(name)
            sections[name] = {}
        else:
            current = None
            header.append(ln)
    return header, order, sections


def _is_index(rel: str) -> bool:
    return "/by-hash/" not in rel and rel.rsplit("/", 1)[-1].startswith(("Packages", "Sources"))


def _set_field(text: str, name: str, value: str | None) -> str:
    lines, done = [], False
    for ln in text.splitlines():
        if ln.startswith(f"{name}:"):
            done = True
            if value is not None:
                lines.append(f"{name}: {value}")
            continue
        lines.append(ln)
    if not done and value is not None:
        at = next((i for i, ln in enumerate(lines) if ln.endswith(":") and not ln.startswith(" ")), len(lines))
        lines.insert(at, f"{name}: {value}")
    return "\n".join(lines) + "\n"


# ── asking for it, editing it, stopping it ───────────────────────────────────

def _track_for(db, repo: str, name: str | None, *, kept: bool):
    """The suite meant: `name`, or the only one it can be. `kept`: one with a recipe."""
    from mmw.site.ops import KEYS_TRACK, _track_named, suite_of
    label = db.repo_state(repo).label
    if repo in UNIONS:
        t = next((t for t in db.tracks(repo) if not t.name), None)
        if t is None:
            raise LookupError(f"{label} has no point here yet — apply a bundle first")
    elif name:
        t = _track_named(db, repo, name)
    else:
        tracks = [t for t in db.tracks(repo) if t.name and t.name != KEYS_TRACK]
        found = [t for t in tracks if t.recipe] if kept else tracks
        if kept and not found:
            raise LookupError(f"{label} isn't combined — mmw site combine '{label}' starts it")
        if len(found) != 1:
            raise LookupError(f"{label} has {len(found)} suites{' kept combined' if kept else ''} "
                              f"({', '.join(suite_of(t) for t in found) or 'none'}) — say which: --track SUITE")
        t = found[0]
    if kept and not t.recipe:
        raise LookupError(f"{label} {suite_of(t) if t.name else ''}".rstrip()
                          + f" isn't combined — {again_command(db, t, '')}".rstrip() + " starts it")
    return t


def _started(db, store, track, days, arches, components, key) -> tuple[Recipe, list]:
    """A new recipe (what was blocked stays blocked) and the points named."""
    from mmw.site.ops import _networks_newest, suite_of
    from mmw.site.timeline import is_complete
    from mmw.site.versionref import day, resolve_point
    points = db.points(track.id)
    old = Recipe.of(track)
    named = list({p.id: p for p in (resolve_point(raws(db, points) or points, w) for w in days)}.values())
    if days and track.name and len(named) < 2:
        raise ValueError("combining takes two or more points of the suite — name each by its date")
    for p in named:
        if not p.held or is_complete(db, store, p.id, cached=False):
            raise ValueError(f"{suite_of(track)} {day(p.date)} isn't complete here — its files are needed")
    if not track.name:
        return Recipe(blocked=old.blocked if old else []), named
    if not key:
        raise ValueError("a combined suite gets a Release mmw writes: say which signing key signs it (--key NAME)")
    if not named:
        newest = _networks_newest(db, track)
        named = [p for p in points if p.id in newest and not is_complete(db, store, p.id)]
        if len(named) < 2 and not arches:
            raise ValueError(f"name two or more days of {suite_of(track)} to combine, or what to keep (--arch NAME)")
    sels = [_selection_of(db, p.id, track.name) for p in named or raws(db, points)[:1]]
    return Recipe(arches=list(arches or sorted({a for s in sels for a in s["arches"]})),
                  components=list(components or sorted({c for s in sels for c in s["components"]})), key=key), named


def canonical(repo: str, name: str) -> str:
    """A package as the recipe blocks it: a PyPI project's normal name, an extension's id."""
    name = name.strip()
    if repo == "pypi":
        from packaging.utils import canonicalize_name
        return canonicalize_name(name)
    if name.count(".") != 1 or not all(name.split(".")):
        raise ValueError(f"{name!r} is no extension id — it is PUBLISHER.NAME, as in ms-python.python")
    return name.lower()


def change(home, ref: str, *, track: str | None = None, days=(), arches=None, components=None, key: str | None = None,
           block=(), unblock=(), again: bool = False, stop: bool = False, dry_run: bool = False,
           progress=None) -> CombineResult:
    """Start keeping a suite (or PyPI, VS Code) combined, edit its recipe
    (`arches`, `components`, `key`, `block`, `unblock`), bring it up to date
    now (`again`) or `stop`: then served. Without any of those: a start, from
    `days` or each network's newest point. `dry_run`: only `lines`, what it
    would change for clients."""
    from mmw.site.db import SiteDB
    from mmw.site.ops import _ensure_migrated, _render, _reserve, _roots, _session, resolve_repo, suite_of
    from mmw.site.versionref import day

    def phase(text: str) -> None:
        if progress:
            progress("phase", text=text)
    if dry_run:
        _ensure_migrated(home)
        with SiteDB(home) as db:
            repo = resolve_repo(db, ref)
            _t, _recipe, _plan, lines = _asked(db, _roots(home), repo, track, days, arches, components, key,
                                               block, unblock, again, stop)
            return CombineResult(None, suite_of(_t) if _t.name else "", None, None, [], lines)
    with _session(home) as (db, roots):
        repo = resolve_repo(db, ref)
        st = db.repo_state(repo)
        roots.check_mounted(roots.of(st))
        phase("reading what is combined")
        from mmw.site.timeline import follow_up
        settled = follow_up(db, roots.store(roots.of(st)), repo)       # a Release that can be checked by now
        t, recipe, p, _said = _asked(db, roots, repo, track, days, arches, components, key, block, unblock, again,
                                     stop, preview=False)
        lines: list[str] = []
        if stop:
            db.set_recipe(t.id, None)
            point = None
        else:
            phase("writing what is combined" + (f", signed with {recipe.key}" if recipe.key else ""))
            point = carry_out(db, roots, t, p)
            recipe, lines = p.recipe, p.lines
        phase("serving it")
        if progress:
            progress("switch", repo=repo)
        switched = _reserve(db, roots, repo, (lambda rel, *_k: progress("receive", bytes=1, name=rel))
                            if progress else None)
        phase("dated trees and pages")
        _render(roots, db)
        where = f"{st.label}  {suite_of(t)}" if t.name else st.label
        lines = [*(f"  {line}" for line in settled), *(f"  {where}: {w}" for w in (*lines, *switched.warnings))]
        pinned = db.track(t.id).pinned
        if point is not None and pinned is not None and pinned != point.id:
            option = f" --track {suite_of(t)}" if t.name else ""
            lines.append(f"  {where} is pinned to {day(db.point(pinned).date)} — serve the combined point: "
                         f"mmw site serve '{st.label}' {point.ident.split(':', 1)[1][:12]}{option}")
        elif st.held:
            lines.append(f"  {where}: held — stored, not served, until mmw site forward '{st.label}'")
        if point is None:
            now = _served_point(db, repo, t.id)
            lines.append(f"  {where}: no longer combined" + (f" — serving {day(now.date)}" if now else ""))
            return CombineResult(None, suite_of(t) if t.name else "", None, None, [], lines)
        of = made(db, point) or {}
        url = next((f for f in db.point_files(point.id) if f.endswith(f"/mmw-keys/{recipe.key}.gpg")), None) \
            if recipe.key else None
        return CombineResult(point.id, suite_of(t) if t.name else "", recipe.key, url,
                             of.get("from") or [day(point.date)], lines)


def _served_point(db, repo: str, track_id: int):
    from mmw.site.ops import _served_points
    pid = _served_points(db, repo).get(track_id)
    return db.point(pid) if pid else None


def _asked(db, roots, repo, track, days, arches, components, key, block, unblock, again, stop, *, preview=True):
    """(the suite, its recipe as asked, what that comes to, what it changes for clients)."""
    store = roots.store(roots.of(db.repo_state(repo)))
    unions = repo in UNIONS
    if unions and (arches or components or key or track):
        raise ValueError(f"{db.repo_state(repo).label} is merged by package: --arch, --component, --key and --track are "
                         "for APT suites")
    if not unions and (block or unblock):
        raise ValueError("--block and --unblock take a PyPI project or a VS Code extension; an APT suite keeps "
                         "architectures and components (--arch, --component)")
    kept = bool(again or stop or block or unblock)
    t = _track_for(db, repo, track, kept=kept)
    old, named = Recipe.of(t), []
    editing = kept or (not days and old is not None and bool(arches or components or key))
    if stop:
        return t, None, None, _says_stop(db, store, repo, t) if preview else []
    returning = []
    if editing:
        recipe = deepcopy(old)
        recipe.arches, recipe.components = list(arches or old.arches), list(components or old.components)
        recipe.key = key or old.key
        gone = {canonical(repo, n) for n in block}
        returning = sorted({canonical(repo, n) for n in unblock} & set(old.blocked))
        recipe.blocked = sorted((set(old.blocked) | gone) - {canonical(repo, n) for n in unblock})
    else:
        recipe, named = _started(db, store, t, days, arches, components, key)
    if not unions and _fingerprint(db, recipe.key) is None:
        raise no_key(recipe.key)
    p = plan(db, store, t, recipe, again=again, days=named, returning=returning)
    if p is None:
        raise ValueError(f"{db.repo_state(repo).label} has no complete point here to combine — "
                         "bring one with a full bundle")
    return t, recipe, p, _says(db, store, repo, t, old, p, days=named) if preview else []


def _says(db, store, repo: str, t, old: Recipe | None, p: Plan, days) -> list[str]:
    from mmw.site.ops import suite_of
    label = db.repo_state(repo).label
    if repo in UNIONS:
        from mmw.site.union import says
        return says(db, store, t, old, p, label)
    r = p.recipe
    lines = [f"{label} {suite_of(t)}: {', '.join(r.arches)} · {', '.join(r.components)} kept together from now on, each "
             "from the newest day that has it.", *(f"  {line}" for line in p.lines)]
    lost = _lost(db, repo, t, r)
    if lost:
        lines.append(f"  no longer served, once a newer day lacks it: {', '.join(lost)}")
    lines.append(f"A day that lacks one gets a new Release: it is no longer signed by upstream. It is re-signed with the "
                 f"site key {r.key!r}; clients need that key, served beside the repository at mmw-keys/{r.key}.gpg, "
                 "before they can use it. A day that has them all is served as it is: clients keep upstream's key too.")
    return lines


def _lost(db, repo: str, t, recipe: Recipe | None) -> list[str]:
    """What the suite serves that `recipe` doesn't keep."""
    now = _served_point(db, repo, t.id)
    if now is None:
        return []
    sel = _selection_of(db, now.id, t.name)
    return [a for a in sel["arches"] if a not in recipe.arches] + \
           [c for c in sel["components"] if c not in recipe.components]


def _says_stop(db, store, repo: str, t) -> list[str]:
    from mmw.core.point_diff import diff
    from mmw.site.ops import suite_of
    from mmw.site.recipe import input_of
    from mmw.site.versionref import day
    label = db.repo_state(repo).label
    now, then = _served_point(db, repo, t.id), input_of(db, store, t, lag="none")
    name = f"{label} {suite_of(t)}" if t.name else label
    if then is None:
        return [f"{name} is no longer combined; what it serves stays: no other point here is complete."]
    lines = [f"{name} serves its newest point again ({day(then.date)}); the combined points stay in its history."]
    if now is None or now.id == then.id:
        return lines
    if t.name:
        a, b = (_selection_of(db, x.id, t.name) for x in (now, then))
        lost = [x for k in ("arches", "components") for x in a[k] if x not in b[k]]
    else:
        from mmw.core.point_diff import packages_of
        lost = [f"{n} {v}".strip() for n, _a, v, _w in
                diff(*(packages_of(db.point_files(x.id), lambda _p: None) for x in (now, then))).removed]
    if lost:
        some = ", ".join(lost[:5]) + (f" and {len(lost) - 5} more" if len(lost) > 5 else "")
        lines.append(f"  no longer served: {some}")
    return lines


def combine(home, ref: str, suite: str, whens: list[str], key: str, progress=None) -> CombineResult:
    """Two or more days of a suite served together, and kept so."""
    return change(home, ref, track=suite, days=whens, key=key, progress=progress)


def recipes(home, ref: str | None = None) -> list[dict]:
    """Every recipe here (`ref`: that repository's), for `--list` and the TUI."""
    from mmw.site.db import SiteDB
    from mmw.site.ops import _roots, resolve_repo, suite_of
    out = []
    roots = _roots(home)
    with SiteDB(home) as db:
        only = resolve_repo(db, ref) if ref else None
        for st in db.repo_states():
            if only is not None and st.repo != only:
                continue
            for t in db.tracks(st.repo):
                r = Recipe.of(t)
                if r is not None:
                    out.append({"repo": st.repo, "label": st.label, "suite": suite_of(t) if t.name else "",
                                "arches": r.arches, "components": r.components, "key": r.key, "blocked": r.blocked,
                                "error": r.error, "lines": describe(db, roots.store(roots.of(st)), t)})
    return out
