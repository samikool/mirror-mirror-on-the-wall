"""Timelines: a repository's points imported, one chosen per track, the
choice built into a state (a version) for the switch.

Merging two histories is a union: a point is one upstream Release, so the
same one from anywhere is the same point, and dates order them. Nothing is
refused for arriving out of order; a point whose files are not all here is
kept, reported incomplete, and not served until they come.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import SimpleNamespace

from mmw.core import disk_io
from mmw.core.snapshots import repo_digests
from mmw.core.apt_index import release_body
from mmw.site.db import CLASHES
from mmw.site.tracks import (
    _fields, placeholder_blob, release_date, release_ident, split_tracks, track_suite, untied_sources,
)


@dataclass
class TrackOutcome:
    track: str
    suite: str | None
    point: int | None
    date: str
    status: str          # new | same | widened | refilled | repaired | kept | incomplete | conflict
    missing: int = 0
    note: str = ""


def _reader(store, rows: dict[str, str]):
    def read(path: str) -> bytes | None:
        cs = rows.get(path)
        if cs is None or not store.has(cs):
            return None
        with disk_io.ops.open_rb(store.path(cs)) as fh:
            return fh.read()
    return read


def _absent(db, store, point_id: int) -> list[str]:
    return [cs for cs in set(db.point_files(point_id).values()) if not store.has(cs)]


def is_complete(db, store, point_id: int, arrived: set[str] = frozenset(), *, cached: bool = True) -> int:
    """How many of the point's files are not here (0: complete) — `arrived`
    (with a bundle still being applied) counts as here. A point whose files
    are all in the store is remembered complete until its files or the store
    change; one complete only by counting `arrived` never is. `cached=False`
    looks again — what is about to be served always does."""
    if cached and db.known_complete(point_id):
        return 0
    absent = _absent(db, store, point_id)
    if not absent:
        db.set_complete(point_id, True)
    return sum(1 for cs in absent if cs not in arrived)


def _suite(fields: dict[str, str], track: str) -> str | None:
    named = {"name": track, "suite": fields.get("Suite"), "codename": fields.get("Codename")}
    return track_suite(named) if any(named.values()) else None


def import_rows(db, store, repo: str, label: str, bases: list[str], rows: dict[str, str],
                sizes: dict[str, int], stamp: str, snap_label: str | None,
                arrived: set[str], *, own: bool = True,
                network: str | None = None, said: list[str] | None = None) -> list[TrackOutcome]:
    """Split one repository's complete file list into points and add each
    to its track. `own` allows updates to the repository's label and bases.
    `network` records presence when these rows are a network's selection."""
    out: list[TrackOutcome] = []
    here: list[int] = []                 # complete in the store itself, not only by what arrived
    drafts = [_named(store, d) for d in split_tracks(rows, bases, _reader(store, rows), stamp)]
    try:
        if own or db.repo_state(repo) is None:
            db.ensure_repo(repo, label, bases, commit=False)
        for d in drafts:
            tid = db.ensure_track(repo, d.track, d.fields, commit=False)
            pid, status = db.import_point(tid, d, sizes, stamp, snap_label, commit=False,
                                           available=lambda cs: store.has(cs) or cs in arrived)
            suite = _suite(d.fields, d.track)
            note = "; ".join(d.warnings)
            if status.startswith("kept:"):
                note, status = status.split(":", 1)[1], "kept"
            absent = _absent(db, store, pid)
            if not absent:
                here.append(pid)
            missing = sum(1 for cs in absent if cs not in arrived)
            out.append(TrackOutcome(d.track, suite, pid, d.date, "incomplete" if missing and status != "kept" else status,
                                    missing, note))
        if network is not None:
            db.set_present(repo, {d.track for d in drafts}, network=network, created=stamp, commit=False)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    for pid in here:                     # its files had landed: marked only now the import is in
        db.set_complete(pid, True)
    lines = follow_up(db, store, repo)
    _rejoined(db, repo, zip(drafts, out))
    if said is not None:
        said.extend(lines)
    return out


def _rejoined(db, repo: str, outcomes) -> None:
    """An outcome of a part that waited and has just joined its point names
    that point: `(draft, outcome)` pairs."""
    tracks = {t.name: t.id for t in db.tracks(repo)}
    for d, o in outcomes:
        if o.point is not None and db.point(o.point) is None:
            into = db.point_by_ident(tracks[d.track], d.ident)
            o.point, o.status, o.missing = (into.id if into else None), "widened", 0


def _read_blob(store, cs: str) -> bytes:
    with disk_io.ops.open_rb(store.path(cs)) as fh:
        return fh.read()


def _release_matches(store, draft) -> bool | None:
    """Whether a `release:` point's Release is the one its ident names —
    True / False, or None when it can't be told yet (its InRelease isn't
    here). A Release's ident is its own checksum; an InRelease's is read.
    A placeholder (its InRelease unread where it was made) names its
    InRelease's checksum."""
    want = draft.ident.split(":", 1)[1]
    release, inrelease = f"{draft.track}/Release", f"{draft.track}/InRelease"
    blob = placeholder_blob(draft.ident)
    if blob is not None:
        return draft.files.get(inrelease) == blob
    if release in draft.files:
        return draft.files[release] == want
    if inrelease in draft.files:
        cs = draft.files[inrelease]
        if not store.has(cs):
            return None
        return release_ident(None, _read_blob(store, cs)) == draft.ident
    return False


def real_ident(store, draft) -> str:
    """The draft's ident — for a placeholder whose InRelease is in the
    store, the real one, read from it."""
    return _named(store, draft).ident


def _release_of(store, blob: str, fallback: str) -> tuple[str, str, dict[str, str], bool]:
    """(ident, date, fields, dated) of the Release in an InRelease blob —
    dated by its Date:, else `fallback` (dated False)."""
    data = _read_blob(store, blob)
    text = release_body(data).decode("utf-8", "replace")
    date, why = release_date(text, fallback)
    return release_ident(None, data), date, _fields(text), why is None


def _named(store, draft):
    """The draft, a placeholder whose InRelease is in the store named, dated
    and described by its Release."""
    blob = placeholder_blob(draft.ident)
    if blob is None or not store.has(blob):
        return draft
    ident, date, fields, dated = _release_of(store, blob, draft.date)
    warnings = tuple(w for w in draft.warnings if not w.endswith("ordered by when it arrived")) if dated \
        else draft.warnings
    return replace(draft, ident=ident, date=date, fields=fields or draft.fields, warnings=warnings)


def point_phrase(label: str, suite: str, date: str) -> str:
    """How a line names a point: "Debian bookworm 2026-11-01"."""
    from mmw.site.versionref import day
    return f"{label} {suite} {day(date)}"


def _point_said(db, repo: str, track, date: str) -> str:
    state = db.repo_state(repo)
    return point_phrase(state.label if state else repo, track_suite(track), date)


def upgrade_placeholders(db, store, repo: str, said: list[str] | None = None) -> int:
    """Name each of the repository's placeholder points whose InRelease is
    now in the store by its real Release (dated by it, its track described
    by it) — joining that Release's point when the track has it (a path the
    two hold differently stays as the Release's point has it: said in
    `said`). How many were renamed."""
    n = 0
    for t in db.tracks(repo):
        for p in db.points(t.id, stubs=True):
            blob = placeholder_blob(p.ident)
            if blob is not None and store.has(blob):
                ident, date, fields, _ = _release_of(store, blob, p.date)
                db.ensure_track(repo, t.name, fields, commit=False)
                clashes: list[str] = []
                db.reident_point(p.id, ident, date=date, clashes=clashes, available=store.has)
                n += 1
                if said is not None:
                    said.extend(f"{_point_said(db, repo, t, date)}: {path} differs between its placeholder and "
                                "the Release's point it joined — kept this mirror's copy" for path in clashes)
    return n


def follow_up(db, store, repo: str) -> list[str]:
    """After an import has committed: name the placeholders now readable and
    check the Releases now checkable. Lines to say; a failure here is a
    warning line, never a failed import (it runs again with the next one)."""
    lines: list[str] = []
    for step in (lambda: upgrade_placeholders(db, store, repo, lines),
                 lambda: [db.join_waiting(t.id, store.has) for t in db.tracks(repo)],
                 lambda: lines.extend(check_pending_releases(db, store, repo))):
        try:
            step()
        except Exception as e:                    # noqa: BLE001 — the import is in; this is a follow-up
            db.rollback()
            state = db.repo_state(repo)
            lines.append(f"{state.label if state else repo}: could not finish checking its Releases "
                         f"({type(e).__name__}: {e}) — it is tried again with the next import")
    return lines


UNCHECKED = "release-unchecked:"     # meta key prefix; + f"{track id}:{ident}"


def check_pending_releases(db, store, repo: str) -> list[str]:
    """Check each point of the repository whose Release couldn't be checked
    when it arrived (its InRelease wasn't in the store), now its InRelease
    is. A point whose Release isn't the one it was recorded with is marked
    (it shows as differing from its Release); either way the mark is
    cleared. Lines to say."""
    marked = db.metas(UNCHECKED)
    if not marked:
        return []
    lines: list[str] = []
    cleared: list[str] = []
    for t in db.tracks(repo):
        for p in db.points(t.id, stubs=True):
            key = f"{UNCHECKED}{p.track}:{p.ident}"
            if key not in marked:
                continue
            draft = SimpleNamespace(ident=p.ident, track=t.name, files=db.point_files(p.id))
            ok = _release_matches(store, draft)
            if ok is None:
                continue                          # its InRelease still isn't here
            if ok is False:
                db.mark_unmatched(p, {f"{t.name}/InRelease": p.ident}, commit=False)
                lines.append(f"{_point_said(db, repo, t, p.date)}: its Release isn't the one it was "
                             "recorded with — marked: its recorded Release and its InRelease disagree; delete "
                             "that point here (mmw site delete) and bring it again (a bundle with that point, "
                             "or adopt a good copy)")
            cleared.append(key)
    db.delete_metas(cleared)
    return lines


def _with_sources(store, points) -> list:
    """Points an older mmw split: a Debian suite's source files, sent with the
    files no Release names, join the suite's point (`untied_sources`)."""
    points = list(points)
    donors: dict[str, set[str]] = {}
    for d, *_ in points:
        if not d.track and any(p.endswith(".dsc") for p in d.files):
            for path, cs in d.files.items():
                donors.setdefault(path, set()).add(cs)
    if not donors:
        return points
    out = []
    for d, *rest in points:
        found = untied_sources(d.files, d.track, _reader(store, d.files), donors) if d.track else {}
        out.append((replace(d, files={**d.files, **{p: cs for p, (cs, _i) in found.items()}}) if found else d, *rest))
    return out


SOURCES_TIED = "sources-tied"


def tie_sources(db, roots) -> None:
    """Once: the source files of Debian suites recorded by an older mmw join
    their suites' points, so serving an earlier day serves its sources too.
    What is served now is placed again where it lacked some."""
    if db.get_meta(SOURCES_TIED):
        return
    from mmw.site.ops import _served_points
    from mmw.site.switch import switch_in
    for st in db.repo_states():
        root = roots.of(st)
        try:
            roots.check_mounted(root)
        except (OSError, ValueError):
            return                              # its store isn't here: the next run finds it
        store = roots.store(root)
        donors: dict[str, set[str]] = {}
        tracks = db.tracks(st.repo)
        for p in (p for t in tracks if not t.name for p in db.points(t.id)):
            files = db.point_files(p.id)
            if any(path.endswith(".dsc") for path in files):
                for path, cs in files.items():
                    if store.has(cs):
                        donors.setdefault(path, set()).add(cs)
        if not donors:
            continue
        for t in tracks:
            for p in db.points(t.id) if t.name else ():
                files = db.point_files(p.id)
                found = untied_sources(files, t.name, _reader(store, files), donors)
                if found:
                    db.add_files(p.id, {path: cs for path, (cs, _i) in found.items()})
        served = _served_points(db, st.repo)
        if served:
            vid, _said = ensure_state(db, store, st.repo, served)
            if vid != st.serving.id:
                switch_in(db, roots, st.repo, vid, held=st.held)
            db.drop_unused_states(st.repo)
    db.set_meta(SOURCES_TIED, "1")


def import_points(db, store, repo: str, label: str, bases: list[str], points, sizes: dict[str, int],
                  arrived: set[str], said: list[str] | None = None) -> list[TrackOutcome]:
    """Points that arrive already split (a far side's export, format 3):
    each checked — a Release point must carry the Release its ident names,
    else it alone is refused — then added to its track. Never retires a
    suite. `points`: [(PointDraft, stamp, snap_label)]."""
    points = _with_sources(store, points)
    out: list[TrackOutcome] = []
    here: list[int] = []                 # complete in the store itself, not only by what arrived
    unchecked: list[str] = []            # points whose Release can't be checked until its InRelease is here
    try:
        if db.repo_state(repo) is None:
            db.ensure_repo(repo, label, bases, commit=False)
        for d, stamp, snap_label in points:
            matches = _release_matches(store, d) if d.ident.startswith("release:") else True
            if matches is False:
                out.append(TrackOutcome(d.track, _suite(d.fields, d.track), None, d.date, "conflict",
                                        note="its Release does not match its digest"))
                continue
            d = _named(store, d)
            suite = _suite(d.fields, d.track)
            tid = db.ensure_track(repo, d.track, d.fields, commit=False)
            pid, status = db.import_point(tid, d, sizes, stamp, snap_label, commit=False,
                                           available=lambda cs: store.has(cs) or cs in arrived)
            if matches is None:
                unchecked.append(f"{UNCHECKED}{tid}:{d.ident}")
            note = ""
            if status.startswith("kept:"):
                note, status = status.split(":", 1)[1], "kept"
            absent = _absent(db, store, pid)
            if not absent:
                here.append(pid)
            missing = sum(1 for cs in absent if cs not in arrived)
            out.append(TrackOutcome(d.track, suite, pid, d.date, "incomplete" if missing and status != "kept" else status,
                                    missing, note))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    for pid in here:                     # its files had landed: marked only now the import is in
        db.set_complete(pid, True)
    for key in unchecked:
        db.set_meta(key, "1")
    lines = follow_up(db, store, repo)
    _rejoined(db, repo, zip((d for d, *_ in points), out))
    if said is not None:
        said.extend(lines)
    return out


def _now() -> str:
    from mmw.core.publisher.manifest import now_stamp
    return now_stamp()


def site_lag(db) -> str | None:
    """The site's lag setting (None: none, or no settings beside this database)."""
    from mmw.site.home import load_site
    try:
        return load_site(db.home).lag
    except (FileNotFoundError, ValueError):
        return None


def lag_of(site: str | None, track) -> str | None:
    """A suite's lag: its own ("none" clears the site's), else the site's."""
    own = getattr(track, "lag", None)
    if own:
        return None if own == "none" else own
    return site


def _cutoff(lag: str, now: str) -> str:
    from datetime import datetime, timedelta, timezone
    from mmw.site.home import MAX_DAYS          # a suite's own lag may be from before there was a limit
    at = datetime.strptime(now, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    return (at - timedelta(days=min(int(lag[:-1]), MAX_DAYS))).strftime("%Y%m%dT%H%M%SZ")


def lagging(db) -> bool:
    """Whether any suite here serves with a lag — so time alone can move it."""
    if site_lag(db):
        return True
    return any(t.lag and t.lag != "none" for st in db.repo_states() for t in db.tracks(st.repo))


def choose(db, store, repo: str, *, lag: str | None = None,
           now: str | None = None) -> tuple[dict[int, int], list[str]]:
    """{track id: point id}: the pinned point, else the newest complete one —
    with a lag, the newest complete one at least that old; none old enough
    keeps what the suite serves, or (serving nothing) takes its oldest.
    A track with no complete point is left out. `lag`: the site's (read
    from its settings when not given; "none" for no lag)."""
    from mmw.site.recipe import current, offered
    chosen: dict[int, int] = {}
    warnings: list[str] = []
    site = site_lag(db) if lag is None else (None if lag == "none" else lag)
    served: dict[int, int] | None = None
    for t in db.tracks(repo):
        if t.gone and t.pinned is None:
            continue                         # all contributing networks dropped this track
        if t.pinned is not None:
            pinned = db.point(t.pinned)
            if pinned is not None and pinned.held and not is_complete(db, store, pinned.id, cached=False):
                chosen[t.id] = pinned.id
                continue
        combined = current(db, t)
        if combined is not None and not is_complete(db, store, combined.id, cached=False):
            chosen[t.id] = combined.id       # its recipe says (`recipe.update` has brought it up to date)
            if t.pinned is not None:
                warnings.append(f"{track_suite(t)}: the pinned point is not "
                                f"complete here — serving {combined.date[:8]} instead")
            continue
        behind = lag_of(site, t)
        points = offered(db, t, db.points(t.id, waiting=False))
        if behind is None or t.pinned is not None:
            # Newest first: the first complete one is it — no need to look further.
            pick = next((p for p in points if not is_complete(db, store, p.id, cached=False)), None)
        else:
            cutoff = _cutoff(behind, now or _now())
            complete = [p for p in points if not is_complete(db, store, p.id, cached=False)]
            pick = next((p for p in complete if p.date <= cutoff), None)
            if pick is None and complete:
                if served is None:
                    state = db.repo_state(repo)
                    served = {} if state is None or state.serving is None else {
                        pt.track: pt.id for pt in map(db.point, db.state_points(state.serving.id)) if pt}
                here = served.get(t.id)
                # Nothing old enough: keep what the suite serves, else its oldest.
                pick = next((p for p in complete if p.id == here), None) or complete[-1]
        if pick is not None:
            if t.pinned is not None:
                warnings.append(f"{track_suite(t)}: the pinned point is not "
                                f"complete here — serving {pick.date[:8]} instead")
            chosen[t.id] = pick.id
    return chosen, warnings


def state_files(db, point_ids) -> tuple[dict[str, str], list[str]]:
    """What serving these points puts in the root (path -> checksum), and
    the paths two of them disagree on (the newer point's wins)."""
    points = sorted((db.point(i) for i in point_ids), key=lambda p: (p.date, p.stamp, p.ident))
    files: dict[str, str] = {}
    warnings: list[str] = []
    for p in points:
        for path, cs in db.point_files(p.id).items():
            if path in files and files[path] != cs:
                warnings.append(f"{path} differs between two suites — serving the one from {p.date[:8]}")
            files[path] = cs
    return files, warnings


def ensure_state(db, store, repo: str, chosen: dict[int, int]) -> tuple[int, list[str]]:
    """The version serving exactly `chosen`, built when new. Two tracks
    naming one path with different files: the newer point's wins."""
    ids = sorted(chosen.values())
    state = db.repo_state(repo)
    files, warnings = state_files(db, ids)
    digest = repo_digests(list(files.items()), {repo: state.bases})[repo]
    found = db.state(repo, ids, digest)
    if found is not None:
        return found.id, []
    sizes = db.blob_sizes(files.values())
    points = sorted((db.point(i) for i in ids), key=lambda p: (p.date, p.stamp, p.ident))
    newest = max(points, key=lambda p: p.stamp) if points else None
    vid = db.add_state(repo, state.label, state.bases, ids, digest,
                       newest.stamp if newest else "", newest.snap_label if newest else None,
                       [(p, cs, sizes.get(cs, 0)) for p, cs in files.items()])
    # Kept with the state: status goes on saying it for as long as it is served.
    db.set_meta(f"{CLASHES}{repo}", json.dumps({**{k: v for k, v in _clashes(db, repo).items()
                                                   if int(k) != vid and db.version_by_id(int(k)) is not None},
                                                **({str(vid): warnings} if warnings else {})}))
    return vid, warnings


def _clashes(db, repo: str) -> dict[str, list[str]]:
    try:
        return json.loads(db.get_meta(f"{CLASHES}{repo}") or "{}")
    except ValueError:
        return {}


def served_clashes(db, repo: str) -> list[str]:
    """What `ensure_state` said of the state the repository serves: paths two
    of its suites name with different contents."""
    state = db.repo_state(repo)
    if state is None or state.serving is None:
        return []
    return _clashes(db, repo).get(str(state.serving.id), [])


def _backup_control(db, roots):
    """Each local control directory only — the stores are siblings, never copied."""
    from mmw.core import disk_io
    from mmw.site.home import root_home
    homes = list(dict.fromkeys([db.home, *(root_home(r.path) for r in roots.all)]))
    backups = []
    for home in homes:
        if not disk_io.ops.is_dir(home):
            continue
        target = home.with_name("site.before-timelines")
        disk_io.ops.copy_tree_once(home, target, ignore=("lock", "site.db-journal"))
        backups.append(str(target))
    return backups


def migrate(db, roots, *, backup=None) -> bool:
    """Give a site from before timelines its tracks and points: every kept
    version's files, oldest first, split and imported; a held repository
    pins each track to what it serves. Once."""
    if db.get_meta("timeline"):
        return False
    states = db.repo_states()
    # A fresh empty root has nothing old to convert, so needs no old-database notice.
    backups = (backup or _backup_control)(db, roots) if any(db.versions(st.repo) for st in states) else []
    network = db.home_network() if states else None
    for st in states:
        store = roots.store(roots.of(st))
        versions = sorted(db.versions(st.repo), key=lambda v: v.number)
        for v in versions:
            rows = db.version_files(v.id)
            sizes = db.blob_sizes(rows.values())
            outcomes = import_rows(db, store, st.repo, st.label, st.bases, rows, sizes, v.stamp,
                                   v.snap_label, set())
            ids = [o.point for o in outcomes if o.point is not None and o.status != "conflict"]
            db.set_state_points(v.id, ids)
            if st.held and st.serving is not None and st.serving.id == v.id:
                for o in outcomes:
                    if o.point is not None and o.status != "conflict":
                        db.set_pin(db.point(o.point).track, o.point)
        if versions:
            db.restore_legacy_selection(st.repo, {o.track for o in outcomes}, network=network)
    if backups:
        db.set_meta("timeline_conversion_notice", json.dumps(backups))
    db.set_meta("timeline", "1")
    return True
