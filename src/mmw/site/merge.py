"""One archive held here under two URLs, made one repository.

The far side's half of `mmw merge` (see `mmw.core.repo_merge`): `older`'s
points join `newer`'s tracks, their paths re-prefixed from older's base to
newer's (a point is its upstream Release, so an identical one is kept once,
or widened); `newer` serves what its timeline then chooses; and only then
do `older`'s paths stop being served and `older` is forgotten. Proof first,
as there: another URL scheme, or an identical Release — a suite name in
common only is asked about, nothing in common refused.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from mmw.core.repo_merge import PROOF_SAID
from mmw.site.db import ALIAS


@dataclass(frozen=True)
class SiteMergePlan:
    older: str
    newer: str
    points: int
    tracks: dict[str, str]
    proof: str | None
    already: bool = False


@dataclass
class SiteMergeResult:
    plan: SiteMergePlan
    moved: int = 0
    same: int = 0
    lines: list[str] = field(default_factory=list)


def _plan(db, older: str, newer: str) -> SiteMergePlan:
    from mmw.core.repos import rebase_files, repository_identity, same_release_identity
    o, n = db.repo_state(older), db.repo_state(newer)
    if o is None:
        return SiteMergePlan(older, newer, 0, {}, None, already=True)
    old_base = o.bases[0] if o.bases else ""
    new_base = n.bases[0] if n.bases else old_base
    o_tracks, n_tracks = db.tracks(older), db.tracks(newer)
    tracks = {t.name: next(iter(rebase_files({t.name: ""}, old_base, new_base))) if t.name else ""
              for t in o_tracks}
    idents = lambda ts: {p.ident for t in ts for p in db.points(t.id, stubs=True)}  # noqa: E731
    # A suite's name says something only within one archive: Ubuntu and Docker both have a noble.
    alike = any((a.codename or a.suite) == (b.codename or b.suite) and not (a.origin and b.origin and a.origin != b.origin)
                for a in o_tracks if a.codename or a.suite for b in n_tracks)
    if repository_identity(older) == repository_identity(newer):
        proof = "identity"
    elif same_release_identity(idents(o_tracks), idents(n_tracks)):
        proof = "release"
    elif alike:
        proof = "fields"
    else:
        proof = None
    count = sum(len(db.points(t.id, stubs=True)) for t in o_tracks)
    return SiteMergePlan(older, newer, count, tracks, proof)


PENDING = "merge-in-progress"     # meta: a merge between its carry and its last step (see merge_site_repositories)
NOTES = "merge-notes"             # meta: what became of a merge record nobody finished, until status said it
DROPPED = "dropped"               # the record's phase once older is forgotten: the database is one again


def read_pending(db) -> tuple[dict | None, str | None]:
    """The unfinished merge's record, and why it can't stand (None: it can):
    "unreadable" (another format, damaged), "newer-gone" (an older mmw, which
    ignores the record, removed the repository it was merging into)."""
    raw = db.get_meta(PENDING)
    if not raw:
        return None, None
    try:
        record = json.loads(raw)
        saved = SiteMergePlan(**record["plan"])
        _well_typed(record, saved)
    except (ValueError, TypeError, KeyError, AttributeError):
        return {"raw": raw}, "unreadable"
    if db.repo_state(saved.newer) is None:
        return record, "newer-gone"
    return record, None


def _well_typed(record: dict, saved: SiteMergePlan) -> None:
    """A record every later step can use as it stands — ValueError when not
    (another format, a hand edit, damage): it is cleared, never half-used."""
    ok = (isinstance(saved.older, str) and isinstance(saved.newer, str) and isinstance(saved.tracks, dict)
          and all(isinstance(k, str) and isinstance(v, str) for k, v in saved.tracks.items())
          and isinstance(record["old_label"], str)
          and all(isinstance(record[k], int) and not isinstance(record[k], bool) for k in ("moved", "same"))
          and isinstance(record.get("phase", ""), str))
    if ok and record.get("phase") == DROPPED:
        ok = isinstance(record.get("nginx_before"), dict)
    if not ok:
        raise ValueError("merge record of another shape")


def gates(record: dict | None) -> bool:
    """Whether the record still stops every other writer: until older is
    forgotten, the two repositories hold one history twice."""
    return bool(record) and record.get("phase") != DROPPED


def names_older(record: dict, ref: str) -> bool:
    """Whether `ref` is the record's older repository: its key, or its label
    in any case — as labels are matched everywhere else."""
    return ref == record["plan"]["older"] or ref.lower() == record["old_label"].lower()


def pair_of(record: dict) -> tuple[str, str]:
    return record["plan"]["older"], record["plan"]["newer"]


def _held(db, roots, repo: str) -> str:
    """What `repo` was left holding — from what is there, its served files
    put back where a stopped merge had removed them (`_serve_again`)."""
    st = db.repo_state(repo)
    if st is None:
        return "is no longer here"
    count = sum(len(db.points(t.id, stubs=True)) for t in db.tracks(repo) if t.name)
    if st.serving is None:
        return f"keeps its {count} point(s), none served"
    again = _serve_again(db, roots, repo)
    return f"keeps its {count} point(s)" + ("; " + "; ".join(again) if again else ", served as before")


def clear_unusable(db, record: dict, why: str, roots=None) -> str:
    """Forget a record no merge can finish, saying what each repository was
    left holding: the next command says it, and status until it has."""
    if why == "unreadable":
        text = ("an unfinished merge's record could not be read, so it was cleared — every repository keeps what "
                "it holds now (one may also hold copies of another's points: mmw site status shows them); "
                "to make two repositories one, run the merge again: mmw site merge OLD NEW")
        repo = None
    else:
        from mmw.site.ops import _roots
        older, newer = pair_of(record)
        label = record["old_label"]
        text = (f"the merge of {label} into {newer} was left unfinished, and {newer} is no longer here — "
                f"{label} {_held(db, roots or _roots(db.home), older)}; the merge record was cleared")
        repo = older if db.repo_state(older) is not None else None
    add_note(db, repo, text)
    db.delete_meta(PENDING)                      # commits the note with it
    return text


def add_note(db, repo: str | None, text: str, *, commit: bool = False) -> None:
    notes = _notes(db)
    notes.append({"repo": repo, "text": text, "told": False})
    db.set_meta(NOTES, json.dumps(notes), commit=commit)


def _notes(db) -> list[dict]:
    try:
        notes = json.loads(db.get_meta(NOTES) or "[]")
        return [n for n in notes if isinstance(n, dict) and isinstance(n.get("text"), str)]
    except ValueError:
        return []


def untold_notes(db) -> list[str]:
    """The notes no command has said yet, marked said (status still shows them)."""
    notes = _notes(db)
    fresh = [n["text"] for n in notes if not n.get("told")]
    if fresh:
        db.set_meta(NOTES, json.dumps([{**n, "told": True} for n in notes]))
    return fresh


def notes(db) -> list[tuple[str | None, str]]:
    return [(n.get("repo"), n["text"]) for n in _notes(db)]


def plan(home: Path, older: str, newer: str) -> SiteMergePlan:
    """What merging would do — read only. An `older` no longer here (merged
    already) is `already`."""
    from mmw.site.db import SiteDB
    from mmw.site.ops import resolve_repo
    with SiteDB(home) as db:
        n = resolve_repo(db, newer)
        pending, why = read_pending(db)
        if pending and why is None:               # one that can't stand is cleared by the next writer
            saved = SiteMergePlan(**pending["plan"])
            if n == saved.newer and names_older(pending, older):
                return saved
            if gates(pending):
                from mmw.site.lock import merge_pending_words
                raise ValueError(merge_pending_words(saved.older, saved.newer))
        try:
            o = resolve_repo(db, older)
        except LookupError:
            return SiteMergePlan(older, n, 0, {}, None, already=True)
        if o == n:
            raise ValueError("that is one repository already")
        return _plan(db, o, n)


def describe(p: SiteMergePlan) -> str:
    moves = ", ".join(f"{a} → {b}" for a, b in sorted(p.tracks.items()) if a != b) or "the same paths"
    return (f"{p.older} into {p.newer}: {p.points} point(s), {moves} — "
            f"{PROOF_SAID.get(p.proof, 'nothing shows they are one repository')}")


def _carry_marks(db, old, new, old_base: str, new_base: str, *, joined: bool) -> None:
    """The marks `old` carries by its track and ident — differing from its
    Release (its paths re-prefixed), adopted unverified, its Release not yet
    checked — re-keyed to `new`, the point it became, before older's track
    goes (and its marks with it). Uncommitted, with the merge.

    `joined`: newer held that Release already ("same"): its point keeps its
    own verdict, as adopting it again would — a differing path is still
    marked (the union), and only a bad signature older found is carried, over
    newer's "unverified" or none (a bad signature always wins); "unverified"
    and an unchecked Release are not, newer having said its own word on them."""
    from mmw.core.repos import rebase_files
    from mmw.site.adopt import unverified_key
    from mmw.site.timeline import UNCHECKED
    marked = db.unmatched(old)
    if marked:
        db.mark_unmatched(new, rebase_files(marked, old_base, new_base), commit=False)
    unverified = db.get_meta(unverified_key(old))
    if unverified is not None:
        theirs = db.get_meta(unverified_key(new))
        if not joined or (unverified.startswith("bad:") and not (theirs or "").startswith("bad:")):
            db.set_meta(unverified_key(new), unverified, commit=False)
    unchecked = db.get_meta(f"{UNCHECKED}{old.track}:{old.ident}")
    if unchecked is not None and not joined:
        db.set_meta(f"{UNCHECKED}{new.track}:{new.ident}", unchecked, commit=False)


def _carry_history(db, result, o, n, store):
    """Copy points, marks, pins and retirement in the caller's transaction."""
    from mmw.core.repos import rebase_files
    from mmw.site.recipe import MADE, carried
    from mmw.site.tracks import PointDraft
    p = result.plan
    old_base = o.bases[0] if o.bases else ""
    new_base = n.bases[0] if n.bases else old_base
    had = {t.name for t in db.tracks(p.newer)}
    for t in db.tracks(p.older):
        mapped: dict[int, int] = {}
        tid = db.ensure_track(p.newer, p.tracks[t.name],
                              {k: v for k, v in (("Origin", t.origin), ("Label", t.label), ("Suite", t.suite),
                                                 ("Codename", t.codename)) if v}, commit=False)
        for point in db.points(t.id, stubs=True):
            files = rebase_files(db.point_files(point.id), old_base, new_base)
            sizes = db.blob_sizes(files.values())
            draft = PointDraft(p.tracks[t.name], point.ident, point.date, {}, files)
            there = db.point_by_ident(tid, point.ident)
            if there is not None and there.held and not point.held:
                mapped[point.id] = there.id           # deleted there, kept here: its file list is no news
                result.same += 1
                continue
            pid, status = db.import_point(tid, draft, sizes, point.stamp, point.snap_label, commit=False,
                                          available=store.has)
            mapped[point.id] = pid
            if status.startswith("kept:"):
                raise ValueError(f"{status.split(':', 1)[1]} differs between {o.label} and {n.label} inside one "
                                 "Release — the store or one of them is damaged; mmw site verify")
            if point.bundle:
                db.note_bundle(pid, point.bundle, commit=False)
            _carry_marks(db, point, db.point(pid), old_base, new_base, joined=status != "new")
            if status == "new":
                result.moved += 1
            else:
                result.same += 1
            if not point.held and status in ("new", "refilled"):
                db.stub_point(pid, commit=False)
        # Preserve retirement and pins together with the points they name.
        networks = db.track_networks(t.id)
        if p.tracks[t.name] not in had:
            db.restore_track_presence(tid, networks, t.gone, listed=db.track_listed(t.id), commit=False)
        elif networks:
            have = db.track_networks(tid)
            db.restore_track_presence(tid, {**networks, **have}, db.track(tid).gone,
                                      listed={**db.track_listed(t.id), **db.track_listed(tid)}, commit=False)
            db._update_track_retirement(p.newer)
        if t.pinned in mapped and db.track(tid).pinned is None:
            db.set_pin(tid, mapped[t.pinned], commit=False)
        carried(db, tid, {i.split(":", 2)[2]: v for i, v in db.metas(f"{MADE}{t.id}:").items()}, t.recipe)
        there_brought = db.newest_brought(tid)
        for network, ident in db.newest_brought(t.id).items():
            if network not in there_brought:
                db.set_meta(f"brought:{tid}:{network}", ident, commit=False)
    # Its networks' next bundles still name it by its own address.
    for key in (p.older, *o.aliases):
        db.set_meta(f"{ALIAS}{key}", p.newer, commit=False)


def merge_site_repositories(home: Path, older: str, newer: str, *, dry_run: bool = False,
                            confirmed: bool = False) -> SiteMergeResult:
    from mmw.site.ops import _session
    p = plan(home, older, newer)
    result = SiteMergeResult(p)
    if p.already:
        result.lines.append(f"{older} and {newer} are already one repository")
        return result
    if p.proof is None:
        raise ValueError(f"nothing shows they are one repository ({p.older}, {p.newer}): no identical Release, "
                         "no suite of one Origin in common — merging them would mix two archives' histories")
    if p.proof == "fields" and not confirmed:
        raise PermissionError(f"{p.older} and {p.newer}: {PROOF_SAID['fields']}")
    if dry_run:
        return result
    with _session(home, merging=(p.older, p.newer)) as (db, roots):
        o, n = db.repo_state(p.older), db.repo_state(p.newer)
        pending, _why = read_pending(db)          # one that can't stand was cleared by the lock
        from mmw.site.lock import merge_apart_words
        if o is not None and n is not None and roots.of(o).name != roots.of(n).name:
            # Moved since the carry (by an older mmw), the record stops the move — abandoning it doesn't.
            raise ValueError(merge_apart_words(o.label, n.label, (roots.of(o).name, roots.of(n).name),
                                               pending=pending is not None))
        if gates(pending) and o is None:
            # Older went before it was forgotten here — into another root, or removed by an older mmw: finishing
            # would say it is part of newer. The record stays until abandoned.
            raise ValueError(merge_apart_words(pending["old_label"], n.label, None, pending=True))
        if pending is None and o is None:
            result.lines.append(f"{older} and {newer} are already one repository")
            return result
        if pending is None:
            if n is None or _plan(db, p.older, p.newer) != p:
                raise ValueError("the repositories changed while the merge was being planned — run the merge again")
            try:
                _carry_history(db, result, o, n, roots.store(roots.of(n)))
                pending = {"plan": asdict(p), "old_label": o.label, "moved": result.moved, "same": result.same}
                db.set_meta(PENDING, json.dumps(pending))  # commit the points, pins and record together
            except BaseException:
                # Undo the uncommitted carry here: both repositories stay as they were, whatever closing
                # the database would do with an open transaction.
                db.rollback()
                raise
        elif o is not None:
            # An older mmw ignores the record: points it added to older since the carry would go with older.
            # Carried again — what is there already is "same" — they join newer first.
            fresh = _plan(db, p.older, p.newer).tracks
            again = SiteMergeResult(replace(p, tracks={**fresh, **p.tracks}))
            try:
                _carry_history(db, again, o, n, roots.store(roots.of(n)))
                pending["moved"] += again.moved
                db.set_meta(PENDING, json.dumps(pending))
            except BaseException:
                db.rollback()
                raise
        result.moved, result.same = pending["moved"], pending["same"]
        if o is not None:
            _fold(db, roots, result, pending, o, n)
        result.lines.extend(finish(db, roots, pending))
    return result


def _fold(db, roots, result: SiteMergeResult, pending: dict, o, n) -> None:
    """Serve newer, stop serving older's own paths, and forget older — the
    record's phase moved on in older's own commit."""
    from mmw.core import disk_io
    from mmw.core.served_tree import _prune_empty_parents
    from mmw.site.ops import _reserve
    from mmw.site.timeline import follow_up
    p = result.plan
    # Placeholders and pending Releases the merged points settle — after the pins carry, which they follow.
    result.lines.extend(follow_up(db, roots.store(roots.of(n)), p.newer))
    switched = _reserve(db, roots, p.newer)
    served_new = set(db.served_files(db.repo_state(p.newer).serving.id, db.repo_overlay(p.newer))) \
        if db.repo_state(p.newer).serving else set()
    root = roots.of(o)
    if o.serving is not None and db.repo_state(p.newer).serving is not None:
        network = set(db.network_files())
        for rel in sorted(set(db.served_files(o.serving.id, db.repo_overlay(p.older))) - served_new - network):
            target = Path(root.path) / rel
            if disk_io.ops.remove(target) is not None:
                _prune_empty_parents(str(root.path), str(target.parent))
    result.lines.extend(switched.warnings)
    # Retain the previous nginx digests across a crash after the files were written.
    pending["nginx_before"] = {r.name: roots.generated(db, r) for r in roots.all}
    pending["phase"] = DROPPED                     # the database is one again: nothing more is gated
    db.set_meta(PENDING, json.dumps(pending), commit=False)
    db.drop_repo(p.older)


def finish(db, roots, pending: dict, *, keep_note: bool = False) -> list[str]:
    """The steps after older is forgotten — nginx settled, the pages
    rendered — and the record gone: by the merge, or by the next session
    (`ops._session`) when the merge didn't get that far."""
    from mmw.site.apply import settle_nginx
    from mmw.site.ops import _render
    lines = []
    changed = settle_nginx(db, roots)
    if changed or pending["nginx_before"] != {r.name: roots.generated(db, r) for r in roots.all}:
        pending["nginx_changed"] = True
        db.set_meta(PENDING, json.dumps(pending))
    if pending.get("nginx_changed"):
        lines.append("nginx config changed — recreate nginx on the serving host "
                     "(docker compose … up -d --force-recreate)")
    _render(roots, db)
    n = db.repo_state(pending["plan"]["newer"])
    lines.append(f"{pending['old_label']} is now {n.label if n else pending['plan']['newer']}: "
                 f"{pending['moved']} point(s) moved, {pending['same']} already there")
    if keep_note:                  # said later: the note lands in the record's own commit, never after it
        add_note(db, pending["plan"]["newer"], "the interrupted merge finished: " + "; ".join(reversed(lines)))
    db.delete_meta(PENDING)
    return lines


FINISH_INSTEAD = "it would finish the merge instead"       # what abandoning a merge past the drop says it would do


def abandon(home: Path, older: str, newer: str, *, dry_run: bool = False) -> list[str]:
    """Give up an unfinished merge: newer keeps the points already carried,
    older keeps its own and is served as before — one history held twice,
    consistent, until the merge is run again. Once older is forgotten there
    is nothing to give up: the merge is finished instead. `dry_run`: what
    it would do, nothing changed."""
    from mmw.site.db import SiteDB
    from mmw.site.ops import _session
    with SiteDB(home) as db:
        pending, why = read_pending(db)
    if pending is None or why is not None:
        return [f"no unfinished merge of {older} into {newer} here — nothing to abandon"]
    pair = pair_of(pending)
    if not (_names(home, pair[1], newer) and names_older(pending, older)):
        raise ValueError(f"the unfinished merge here is {pending['old_label']} into {pair[1]}: "
                         f"mmw site merge {pair[0]} {pair[1]} --abandon")
    if dry_run:
        with SiteDB(home) as db:
            new_label, old_label = db.repo_state(pair[1]).label, pending["old_label"]
            if not gates(pending):
                return [f"{old_label} is already part of {new_label} — nothing to abandon; {FINISH_INSTEAD}"]
            here = db.repo_state(pair[0]) is not None
        return [f"would abandon the merge of {old_label} into {new_label}: {new_label} would keep the "
                f"{pending['moved'] + pending['same']} point(s) already carried, and "
                + (f"{old_label} its own, served as before" if here else
                   f"{old_label} — not in this root — whatever it holds where it is")]
    with _session(home, merging=pair) as (db, roots):
        pending, why = read_pending(db)
        if pending is None or why is not None:
            return [f"no unfinished merge of {older} into {newer} here — nothing to abandon"]
        new_label = db.repo_state(pair[1]).label
        if not gates(pending):
            return [f"{pending['old_label']} is already part of {new_label} — nothing to abandon; finished the merge "
                    "instead", *finish(db, roots, pending)]
        db.delete_meta(PENDING)
        return _abandoned(db, roots, pending, new_label)


def _abandoned(db, roots, pending: dict, new_label: str) -> list[str]:
    """What abandoning left, from what is there."""
    old_label, older = pending["old_label"], pending["plan"]["older"]
    carried = f"{new_label} keeps the {pending['moved'] + pending['same']} point(s) already carried"
    if db.repo_state(older) is None:
        return [f"abandoned the merge of {old_label} into {new_label}: {carried}; {old_label} is not in this root "
                "(moved away, or removed) — whatever it holds stays where it is; to make them one, bring it "
                f"beside {new_label} (mmw site move) and run the merge again"]
    return [f"abandoned the merge of {old_label} into {new_label}: {carried}, and {old_label} keeps its own — the "
            f"history is held twice until you run the merge again: mmw site merge {old_label} {new_label}",
            *_serve_again(db, roots, older)]


def _names(home: Path, key: str, ref: str) -> bool:
    from mmw.site.db import SiteDB
    from mmw.site.ops import resolve_repo
    with SiteDB(home) as db:
        try:
            return resolve_repo(db, ref) == key
        except LookupError:
            return False


def _serve_again(db, roots, repo: str) -> list[str]:
    """Put back what older served that the merge had already removed."""
    from mmw.core import disk_io
    from mmw.site.apply import place_served_file
    from mmw.site.ops import _render
    st = db.repo_state(repo)
    if st is None or st.serving is None:
        return []
    try:
        roots.check_mounted(roots.of(st))
    except OSError:                  # nothing to put back into, and nothing to render over
        return [f"root {roots.of(st).name} ({roots.of(st).path}) isn't mounted — mount it, then run "
                f"mmw site verify --repair: it puts {st.label}'s files back"]
    root, store = Path(roots.of(st).path), roots.store(roots.of(st))
    back, lacking = 0, 0
    try:
        for rel, checksum in sorted(db.served_files(st.serving.id, db.repo_overlay(repo)).items()):
            if disk_io.ops.exists(root / rel):
                continue
            if not store.has(checksum):
                lacking += 1
                continue
            place_served_file(store, root, rel, checksum, network=False)
            back += 1
        _render(roots, db)
    except OSError as e:
        return [f"couldn't serve all of {st.label} again ({e.strerror or e}) — mmw site verify --repair puts "
                "its files back"]
    lines = [f"put back {back} of {st.label}'s served file(s) the merge had removed"] if back else []
    if lacking:
        lines.append(f"{lacking} of {st.label}'s served file(s) could not be put back: its store lacks them — mmw "
                     "site verify lists them; mmw site verify --repair puts back what the store holds, and a bundle "
                     "or adopt carrying them brings back the rest")
    return lines
