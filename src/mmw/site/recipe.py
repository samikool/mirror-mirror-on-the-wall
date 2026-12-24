"""Kept combined: a suite (or PyPI, or VS Code) served as the last combined
result plus each new point, for as long as its recipe stands.

A recipe says what to keep, never which days: an APT suite's architectures
and components and the key that signs the result; for PyPI and VS Code that
the networks' points are merged, and what is blocked. It is a column of the
suite's row, so it goes where the suite goes, and an older mmw never sees it.

`update` brings the result up to date before anything switches; `choose`
(`mmw.site.timeline`) then serves `Recipe.last`. When it can't be made — the
key is gone, a file is missing, the disk is full — the last result goes on
being served, and the apply and the status say why until it can.
The points themselves are made by `mmw.site.combine` (APT) and
`mmw.site.union` (PyPI, VS Code).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from mmw.core import disk_io

MADE = "combined:"                # an ident's prefix, and the meta key's: + f"{track id}:{ident}"
UNIONS = ("pypi", "vscode")       # merged by package; any other repository by slice


@dataclass
class Recipe:
    arches: list[str] = field(default_factory=list)          # APT: what to keep
    components: list[str] = field(default_factory=list)
    key: str | None = None                                   # … and the site key that signs it
    blocked: list[str] = field(default_factory=list)         # PyPI projects, extension ids
    in_force: list[str] = field(default_factory=list)        # … as of the last result
    last: str | None = None                                  # the ident of what it came to
    folded: dict = field(default_factory=dict)               # merged: network → [date, stamp] it is in up to
    parts: dict = field(default_factory=dict)                # … → the day of what is in it
    said: list[str] = field(default_factory=list)            # merged: what was said once and is not again
    error: str | None = None                                 # why it could not be brought up to date

    @classmethod
    def of(cls, track) -> "Recipe | None":
        raw = getattr(track, "recipe", None)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})
        except (ValueError, TypeError):
            return None

    def text(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


def made(db, point) -> dict | None:
    """What a point combined here was made of; None: an upstream one (or one
    another far side combined: a point like any other here)."""
    if not point.ident.startswith(MADE):
        return None
    raw = db.get_meta(f"{MADE}{point.track}:{point.ident}")
    return json.loads(raw) if raw else None


def raws(db, points) -> list:
    return [p for p in points if made(db, p) is None]


def current(db, track):
    """The point the track's recipe came to, if it is here."""
    r = Recipe.of(track)
    p = db.point_by_ident(track.id, r.last) if r is not None and r.last else None
    return p if p is not None and p.held else None


def offered(db, track, points) -> list:
    """The points a track without a recipe may serve by itself: not one a
    recipe made that has since been stopped — unless nothing else is left."""
    if Recipe.of(track) is None:
        rest = [p for p in points if not (made(db, p) or {}).get("tracked")]
    else:
        rest = raws(db, points)
    return rest or points


def line_of_days(db, points) -> list:
    """The points (any order) as one line of days: where a day has a combined
    point, that one stands for what it was made from."""
    days: dict[str, list] = {}
    for p in points:
        if made(db, p) is not None:
            days.setdefault(p.date[:8], []).append(p)
    best = {d: max(ps, key=lambda p: (p.date, p.stamp, p.id)).id for d, ps in days.items()}
    return [p for p in points if best.get(p.date[:8], p.id) == p.id]


def input_of(db, store, track, *, lag: str | None = None, now: str | None = None, cached: bool = False):
    """The newest upstream point the track would serve without its recipe or
    a pin: what the recipe reaches up to. None: nothing complete. `cached`: as
    far as is known (for a listing), not looked at again."""
    from mmw.site.timeline import _cutoff, _now, is_complete, lag_of, site_lag
    behind = lag_of(site_lag(db) if lag is None else (None if lag == "none" else lag), track)
    cutoff = _cutoff(behind, now or _now()) if behind else None
    oldest = None
    for p in raws(db, db.points(track.id, waiting=False)):
        if is_complete(db, store, p.id, cached=cached or (cutoff is not None and p.date > cutoff)):
            continue
        if cutoff is None or p.date <= cutoff:
            return p
        oldest = p
    # Nothing old enough: what was made stays; for a start, the oldest there is.
    return None if current(db, track) is not None else oldest


class Maker:
    """New blobs of one combined point: taken back out of the store when the
    point doesn't come to be."""

    def __init__(self, store):
        self.store, self.new, self.sizes, self.warnings = store, [], {}, []

    def add(self, body: bytes) -> str:
        import hashlib
        import io
        cs = hashlib.sha256(body).hexdigest()
        if not self.store.has(cs):
            self.new.append(cs)
            self.store.add_stream(io.BytesIO(body), expect=cs)
        self.sizes[cs] = len(body)
        return cs

    def has(self, checksum: str) -> bool:
        return self.store.has(checksum)

    def undo(self, db, roots, root) -> None:
        if not self.new:
            return
        keep = roots.referenced(db, root)
        for cs in self.new:
            if cs not in keep:
                disk_io.ops.unlink(self.store.path(cs), missing_ok=True)


@dataclass
class Plan:
    """What a recipe comes to now. `point`: a point here that is it already;
    else `write(maker)` gives (ident, date, files, meta) of the one to make."""
    recipe: Recipe
    point: object = None
    write: object = None
    lines: list[str] = field(default_factory=list)


def plan(db, store, track, recipe: Recipe, *, again: bool = False, days=(), returning=(),
         cached: bool = False) -> Plan | None:
    """None: nothing complete here to combine yet."""
    if track.repo in UNIONS:
        from mmw.site.union import plan_union
        return plan_union(db, store, track, recipe, days=days, returning=returning, cached=cached)
    from mmw.site.combine import plan_slices
    return plan_slices(db, store, track, recipe, again=again, cached=cached)


def _errors() -> tuple:
    from mmw.core.signing import SigningError
    return OSError, ValueError, KeyError, LookupError, sqlite3.Error, SigningError


def carry_out(db, roots, track, p: Plan, *, bundle: str | None = None):
    """Make what `p` says, and keep the recipe with it: one commit. The point."""
    from mmw.core.publisher.manifest import now_stamp
    from mmw.site.space import full_at
    root = roots.of(db.repo_state(track.repo))
    maker, point = Maker(roots.store(root)), p.point
    try:
        with full_at(Path(root.path)):
            if point is None:
                got = p.write(maker)
                if isinstance(got, tuple):
                    ident, date, files, meta = got
                    sizes = {**db.blob_sizes(set(files.values()) - set(maker.sizes)), **maker.sizes}
                    pid = db.put_combined(track.id, ident, date, now_stamp(), files, sizes, json.dumps(meta), bundle)
                    point = db.point(pid)
                else:
                    point = got                    # it comes to a point that is here already
            p.lines += maker.warnings
            recipe = p.recipe
            recipe.last, recipe.error = point.ident, None
            db.set_recipe(track.id, recipe.text())
            if track.repo in UNIONS:
                from mmw.site.provider_tree import provider_bases, widen_bases
                widen_bases(db, track.repo, provider_bases(track.repo, db.point_files(point.id)))
    except BaseException:
        db.rollback()
        maker.undo(db, roots, root)
        raise
    return point


def update(db, roots, repo: str, *, bundle: str | None = None) -> list[str]:
    """Bring the repository's recipes up to date; the lines to say. Nothing is
    served differently until the caller switches."""
    from mmw.site.db import error_words
    from mmw.site.ops import suite_of
    lines: list[str] = []
    for t in db.tracks(repo):
        r = Recipe.of(t)
        if r is None or t.gone:
            continue
        pre = f"{suite_of(t)}: " if t.name else ""
        try:
            p = plan(db, roots.store(roots.of(db.repo_state(repo))), t, r)
            if p is None:
                continue
            before = r.last
            if p.point is None or p.point.ident != before or r.error or p.recipe.text() != t.recipe:
                carry_out(db, roots, t, p, bundle=bundle)
                if p.recipe.last != before:
                    lines += [f"{pre}{line}" for line in p.lines]
            _drop_superseded(db, repo, db.track(t.id))
        except _errors() as e:
            db.rollback()
            why = error_words(e) or type(e).__name__
            lines.append(f"! {pre}could not be combined again: {why} — what was combined last goes on being "
                         f"served; when that is mended: {again_command(db, t)}")
            if r.error != why:
                try:
                    db.set_recipe(t.id, Recipe(**{**asdict(Recipe.of(t)), "error": why}).text())
                except sqlite3.Error:              # as full as the disk: status finds it out of date itself
                    db.rollback()
    return lines


def again_command(db, track, option: str = "--again") -> str:
    from mmw.site.ops import suite_of
    st = db.repo_state(track.repo)
    which = f" --track {suite_of(track)}" if track.name else ""
    return f"mmw site combine '{st.label if st else track.repo}'{which} {option}"


def _drop_superseded(db, repo: str, track) -> None:
    """A combined point a later one of the same day replaced goes for good,
    unless it is still served, pinned, named, or what to roll back to."""
    from mmw.site.ops import _protected
    here = [p for p in db.points(track.id, stubs=True) if (made(db, p) or {}).get("tracked")]
    newest = {}
    for p in here:                                      # newest first
        newest.setdefault(p.date[:8], p.id)
    last = current(db, track)
    if last is not None:
        newest[last.date[:8]] = last.id
    for p in here:
        if newest[p.date[:8]] != p.id and _protected(db, repo, track, p, {}) is None:
            db.forget_point(p.id)


def carried(db, track_id: int, notes: dict[str, str], recipe: str | None) -> None:
    """What came with a track from another root or repository: what its
    combined points were made of ({ident: the note}) and its recipe — joined
    to one the track has. Uncommitted."""
    here = {p.ident: p.id for p in db.points(track_id, stubs=True)}
    for ident, raw in notes.items():
        if ident not in here or db.get_meta(f"{MADE}{track_id}:{ident}"):
            continue
        note = json.loads(raw)
        if "seen" in note:                       # as those points are here
            note["seen"] = {i: db.files_changed(here[i]) if i in here else v for i, v in note["seen"].items()}
        db.set_meta(f"{MADE}{track_id}:{ident}", json.dumps(note), commit=False)
    theirs = Recipe.of(_Row(recipe))
    if theirs is None:
        return
    mine = Recipe.of(db.track(track_id))
    if mine is not None:
        mine.arches = [*mine.arches, *(a for a in theirs.arches if a not in mine.arches)]
        mine.components = [*mine.components, *(c for c in theirs.components if c not in mine.components)]
    db.set_recipe(track_id, (mine or theirs).text(), commit=False)


@dataclass
class _Row:
    recipe: str | None


# ── what is said of a recipe ─────────────────────────────────────────────────

def _behind(date: str, newest: str) -> str:
    from datetime import datetime
    n = (datetime.strptime(newest[:8], "%Y%m%d") - datetime.strptime(date[:8], "%Y%m%d")).days
    return f", {n} day{'s' * (n != 1)} behind" if n > 0 else ""


def parts_said(parts: dict[str, str]) -> str:
    """{what: its date} → "amd64 2026-11-23 · arm64 2026-11-02, 21 days behind"."""
    from mmw.site.versionref import day
    newest = max(parts.values(), default="")
    return " · ".join(f"{name} {day(d)}{_behind(d, newest)}" for name, d in sorted(parts.items()))


def parts_of(db, track, recipe: Recipe) -> dict[str, str]:
    point = current(db, track)
    if track.repo in UNIONS:
        return {n or "adopted": d for n, d in recipe.parts.items()}
    if point is None:
        return {}
    from mmw.site.combine import dates_by_slice, short_slices
    return short_slices(dates_by_slice(db, point, track))


def describe(db, store, track) -> list[str]:
    """The status lines of a track's recipe: what it holds from which day, how
    far each part is behind, what is blocked, what keeps it from going on."""
    from mmw.site.versionref import day
    recipe = Recipe.of(track)
    if recipe is None or track.gone:
        return []
    from mmw.site.ops import suite_of
    head = f"{suite_of(track)}: combined" if track.name else "combined"
    point = current(db, track)
    said = parts_said(parts_of(db, track, recipe))
    if point is None:
        said = "its last result is not here"
    elif track.repo not in UNIONS and made(db, point) is None:
        said += f" — {day(point.date)} has every slice: upstream's own signature"
    elif recipe.key:
        said += f" — signed by {recipe.key}"
    lines = [f"{head}: {said}" + (f" · blocked: {', '.join(recipe.blocked)}" if recipe.blocked else "")]
    if recipe.error:
        lines.append(f"{head}, but not up to date: {recipe.error} — then: {again_command(db, track)}")
    else:
        try:
            p = plan(db, store, track, recipe, cached=True)
            if p is not None and (p.point is None or p.point.ident != recipe.last):
                lines.append(f"{head}, but not up to date — {again_command(db, track)}")
        except _errors() as e:
            lines.append(f"{head}, but not up to date: {e} — then: {again_command(db, track)}")
    return lines
