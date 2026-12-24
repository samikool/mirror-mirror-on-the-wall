"""`mmw site apply`: take a bundle (format 2) onto a site.

Nothing the site serves changes until the whole bundle is in: every member
goes into the store first, hashed on the way, and is matched against the
manifest; every file each repository's new version lists must then be in
the store. Only then are versions recorded and repositories switched — a
held one keeps serving what it served, its new version stored for later.
"""
import io
import json
import os
import tarfile
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from mmw.core import disk_io
from mmw.core.publisher.manifest import blob_member, iter_manifest_points, iter_manifest_v2
from mmw.core.snapshots import repo_digests
from mmw.core.served_tree import (
    MANIFEST_MEMBER, ROOT_PLACEHOLDER, TLS_PREFIX, _install_tls, _nginx_root_config,
    _prune_empty_parents, render_derived,
)
from mmw.site import ops
from mmw.site.db import ALIAS, SiteDB, bundle_key
from mmw.site.home import lag_words, load_site, save_settings
from mmw.site.lock import SiteLock
from mmw.site.reader import SourceError, open_source
from mmw.site.store import ChecksumMismatch, Store
from mmw.site.roots import Roots
from mmw.site.switch import resume_switches, switch_in
from mmw.site.timeline import (
    choose, ensure_state, import_points, import_rows, lag_of, migrate, site_lag, tie_sources,
)
from mmw.site.tracks import PointDraft, content_ident


# v1 bundles carried mmw's runtime; mmw comes from its installer now, and
# the far side updates from the installer next to a bundle (site/update.py).
RUNTIME_PREFIX = ".mmw/runtime/"
SIGNING_PREFIX = ".mmw/signing/"           # carried private keys: name.asc
RUNTIME_NOTE = "this bundle carries an mmw runtime — ignored; install mmw from its installer file"


class ApplyError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class MaybeUnmounted(ApplyError):
    """A location that held a root of a mirror on this machine is there but
    empty: an unmounted share's mount point looks exactly like that, so
    nothing is written unless the person says to (`apply_anyway`)."""

    def __init__(self, locations: list[str]):
        self.locations = locations
        super().__init__(5, f"{', '.join(locations)} held a mirror on this machine but is empty now — if it's a "
                            "share that isn't mounted, mount it; if you emptied it on purpose, apply anyway. "
                            "Nothing was written")


class UnadoptedMirror(MaybeUnmounted):
    """Where the bundle would go there is a mirror mmw has no copy of:
    applying would replace its files. Asked about, as `MaybeUnmounted` is."""

    def __init__(self, found: dict[str, list[str]]):
        self.locations = sorted(found)
        where = "; ".join(f"{loc} ({', '.join(bases)})" for loc, bases in sorted(found.items()))
        adopt = " · ".join(f"mmw site adopt {loc}" for loc in self.locations)
        ApplyError.__init__(self, 5, f"there is a mirror here already that mmw didn't make: {where} — applying "
                                     f"would replace its files. Adopt it first ({adopt}), then apply again: its "
                                     "history is kept, and the bundle joins it. Nothing was written")


@dataclass
class ApplyResult:
    created: str = ""
    updated: list[str] = field(default_factory=list)
    stored_held: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)          # repo -> why: nothing of it was taken
    refused_suites: dict[str, list[str]] = field(default_factory=dict)   # repo -> "suite date" refused
    network_changed: bool = False
    actions: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)    # stored and held: a stop came before their switch
    incomplete: dict[str, list] = field(default_factory=dict)   # repo -> TrackOutcomes stored, files missing
    foreign: bool = False
    skipped: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)    # --deploy names the bundle has no repository for


def members_of(src: str):
    """The bundle's members, with a damaged or cut-off source said as an `ApplyError`."""
    try:
        yield from open_source(src)
    except SourceError as e:
        raise ApplyError(e.code, str(e)) from None
    except (tarfile.ReadError, EOFError) as e:              # cut off inside a member
        raise ApplyError(5, f"bundle is truncated ({e}) — copy it again") from None


def place_served_file(store: Store, root: Path, rel: str, checksum: str, *, network: bool) -> None:
    """Put one file in the served tree. nginx's text files are written fresh,
    never hardlinked: the root is substituted into its configs, and an
    operator editing one in place must not rewrite the stored copy behind
    every other link. Everything else is a hardlink into the store."""
    if network and rel.startswith("nginx/") and not rel.endswith(".tar"):
        data = disk_io.ops.read_bytes(store.path(checksum))
        if _nginx_root_config(rel):
            data = data.replace(ROOT_PLACEHOLDER.encode(), str(root).encode())
        disk_io.ops.atomic_write(root / rel, data, tmp_dir=store.place_tmp, served=True)
    else:
        store.place(checksum, root / rel)


def _size(store: Store, checksum: str, sizes: dict[str, int]) -> int:
    if checksum not in sizes:
        sizes[checksum] = disk_io.ops.stat(store.path(checksum)).st_size
    return sizes[checksum]


def _names_full_disk(method):
    import functools

    @functools.wraps(method)
    def run(self, *args, **kw):
        from mmw.site.space import full_at
        with full_at(self.root):
            return method(self, *args, **kw)
    return run


class RootApply:
    """One root's apply, fed member by member: `begin` with its manifest,
    `take` each member (or `take_blob`, a file another root received),
    then `finish` — check everything, record, then switch each hostname's
    repositories together. Holds the root's lock and database while open.

    `only`: the repositories to switch; the others are stored and held.
    `progress(event, **data)`: check, switch(repo, label), done. `stop_event`:
    before anything changes, a stop raises; once switching, the hostnames
    not reached yet are stored and held — a hostname never half-switched."""

    def __init__(self, home: Path, *, dry_run: bool = False, forward: set[str] | None = None,
                 forward_all: bool = False, only: set[str] | None = None, progress=None, stop_event=None,
                 say=print, network_files: bool = True, foreign_mirrors: dict | None = None,
                 foreign: bool = False, record: bool = True):
        """`network_files=False`: repositories only — a local instance's
        update (`site.local`) leaves the network files, settings and applied
        log exactly as the connected side's bundles made them (`record`
        False: it isn't one of the bundles applied here)."""
        self.record = record
        self.home = Path(home)
        self.dry_run, self.forward, self.forward_all, self.only = dry_run, set(forward or ()), forward_all, only
        self.progress, self.stop_event, self.say = progress, stop_event, say
        self.network_files = network_files
        # Another network's repositories deployed here: their nginx entries.
        self.foreign_mirrors = dict(foreign_mirrors or {})
        self.foreign = foreign                   # another network's bundle: repository history only
        self.points_bundle = False               # format 3: points
        self.selection = False                   # format 3 from this network's own connected side
        self.got: dict[str, tuple[str, int]] = {}
        self.links: dict[str, str] = {}
        self.tls: dict[str, bytes] = {}
        self.signing: dict[str, bytes] = {}      # carried keys: name → armour
        self.seen: set[str] = set()
        self.manifest_path = self.home / "incoming-manifest.jsonl"
        self._manifest = False
        self.expected: dict[str, str] | None = None     # path → checksum, shared by a set's roots
        self._foreign_input = None
        self._kept_members: set[str] | None = None

    def __enter__(self) -> "RootApply":
        self.settings = load_site(self.home)
        self.roots = Roots(self.settings)
        self.root = Path(self.roots.primary.path)
        self.store = self.roots.store(self.roots.primary)
        self._lock = SiteLock(self.home).__enter__()
        try:
            self.db = SiteDB(self.home).__enter__()
            if not self.dry_run:
                self.store.sweep_tmp()
                migrate(self.db, self.roots)
                resume_switches(self.db, self.roots)
                tie_sources(self.db, self.roots)
        except BaseException:
            if getattr(self, "db", None) is not None:
                self.db.close()
            self._lock.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc) -> None:
        disk_io.ops.unlink(self.manifest_path, missing_ok=True)
        try:
            self.db.__exit__(*exc)
        finally:
            self._lock.__exit__(*exc)

    def begin(self, manifest: bytes) -> None:
        from mmw.site import identity
        disk_io.ops.write_bytes(self.manifest_path, manifest)
        try:
            head, _rows = iter_manifest_v2(self.manifest_path)
            mine = self.settings.network
            known = identity.known_from_db(self.db)
            same = identity.match(known, head, foreign=mine is not None and head.network != mine)
        except (ValueError, KeyError, TypeError, AttributeError):
            known, same = [], identity.Matches()  # malformed: check() says so
        if same.mapping:                          # arriving keys as they are here
            manifest = identity.rekeyed_manifest(manifest, same.mapping, same.rebase)
            disk_io.ops.write_bytes(self.manifest_path, manifest)
        self._known = known
        self._aliases = dict(same.mapping)
        self._identity_lines = same.lines
        self._claimable = same.adopted
        self._manifest = True
        network = self.settings.network
        if self.network_files and network is not None:
            with io.BytesIO(manifest) as stream:
                incoming = json.loads(stream.readline()).get("network")
            if incoming != network:
                header, original = iter_manifest_v2(self.manifest_path)
                rows = list(original)
                _check_paths(p for p, _c, _r in rows)
                _check_points(header)
                result = ApplyResult()
                header, kept, _, mirrors = _foreign(network, {st.repo for st in self.db.repo_states()} | self._claimable,
                                              header,
                                              [(p, c, r, None) for p, c, r in rows], set(), result,
                                              deployed_before=_deployed_before(db=self.db), aliases=same.mapping,
                                              **_served_keys(db=self.db))
                self.foreign_mirrors.update(mirrors)
                self._foreign_input = (header, [(p, c, r) for p, c, r, _size in kept], result)
                self._kept_members = set(_member_checksums(header, kept))
                self.foreign = True
                self.network_files = False

    @_names_full_disk
    def take(self, m) -> None:
        """One member of the bundle (never the manifest: that is `begin`)."""
        if self.foreign and m.name.startswith((TLS_PREFIX, SIGNING_PREFIX, RUNTIME_PREFIX)):
            return
        if m.name.startswith(TLS_PREFIX):
            self.tls[m.name[len(TLS_PREFIX):]] = m.fh.read()
        elif m.name.startswith(SIGNING_PREFIX):
            self.signing[m.name[len(SIGNING_PREFIX):].removesuffix(".asc")] = m.fh.read()
        elif m.name.startswith(RUNTIME_PREFIX):
            self.seen.add("runtime")
        elif m.name.startswith(".mmw/"):
            return                              # an older bundle's own control files
        elif m.kind == "link":
            self.links[m.name] = m.linkname
        elif self.dry_run or (self._kept_members is not None and m.name not in self._kept_members):
            self.got[m.name] = disk_io.ops.hash_fh(m.fh)
        else:
            want = self._expected().get(m.name)
            try:
                self.got[m.name] = self.store.add_stream(m.fh, expect=want, size=m.size)
            except ChecksumMismatch:
                # Damaged on the way: refused here, before anything changed
                # anywhere, and nothing of it kept.
                raise ApplyError(2, f"{m.name} does not match the manifest — the bundle is damaged; copy it again") from None

    def _expected(self) -> dict[str, str]:
        """The manifest's checksum for each path (what the store may already
        have). A set hands every root its one shared map (`self.expected`)."""
        if self.expected is not None:
            return self.expected
        if getattr(self, "_want", None) is None and self._manifest:
            header, rows = iter_manifest_v2(self.manifest_path)
            self._want = _member_checksums(header, rows)
        return getattr(self, "_want", None) or {}

    @_names_full_disk
    def take_blob(self, name: str, checksum: str, size: int, from_root) -> None:
        """A member another root of the set received: its blob copied from there."""
        if not self.dry_run and not self.store.has(checksum) and from_root is not None:
            try:
                with from_root.export_blob(checksum) as fh:
                    self.store.add_stream(fh, expect=checksum)
            except ChecksumMismatch:
                raise ApplyError(2, f"{name} is damaged in another root's store — mmw site verify --repair") from None
        self.got[name] = (checksum, size)

    def _settle(self) -> None:
        for name, target in self.links.items():
            skipped_target = (self._kept_members is not None and name in self._kept_members
                              and target not in self._kept_members)
            if skipped_target or target not in self.got:
                raise ApplyError(2, f"bundle is malformed: {name!r} links to {target!r}, which it lacks")
            self.got[name] = self.got[target]
        if not self._manifest:
            raise ApplyError(2, "bundle is malformed: no .mmw/manifest.jsonl")

    def _import_keys(self) -> list[str]:
        if not self.signing:
            return []
        from mmw.core.signing import Keyring, SigningError
        keyring = Keyring(self.home)
        lines = []
        try:
            for name, armor in sorted(self.signing.items()):
                try:
                    said = keyring.import_carried(name, armor.decode())
                except SigningError as e:
                    said = f"signing key {name!r} not imported: {e}"
                if said:
                    lines.append(f"  {said}")
        finally:
            keyring.stop_agent()
        return lines

    def remember_as(self, aliases: dict[str, str]) -> None:
        """The keys the bundle came with for repositories here (a set matched
        them before each root saw its part): remembered once it commits."""
        self._aliases = {**self._aliases, **aliases}

    def switch_order(self, repos: dict) -> list[list[str]]:
        """The repositories grouped by hostname, each hostname whole, in order."""
        groups: dict[str, list[str]] = {}
        for repo, meta in repos.items():
            host = (meta.get("bases") or [repo])[0].split("/", 1)[0]
            groups.setdefault(host, []).append(repo)
        return list(groups.values())

    def finish(self) -> "ApplyResult":
        """Check everything, then (unless a dry run) record and switch."""
        result = self.check()
        return result if self.dry_run else self.commit()

    def check(self) -> "ApplyResult":
        """Everything checked against the manifest, nothing changed: each
        repository's new version is complete (or refused alone), and so are
        the network files. A set checks every root before any commits."""
        from mmw.site import identity
        self._want = None                          # the arrivals' map isn't needed past here
        self._settle()
        db, store, progress = self.db, self.store, self.progress
        got = self.got
        result = ApplyResult()
        header, rows = iter_manifest_v2(self.manifest_path)
        rows = list(rows)
        if (header.format or 1) < 2:
            raise ApplyError(5, 'this bundle was made for apply.py by an older mmw — bundle again with this one '
                                '(a tree apply.py already manages converts with `mmw site adopt PATH`)')
        _check_paths(p for p, _c, _r in rows)
        _check_points(header)
        held_by: dict[str, tuple[int, ...]] = {}
        if header.format == 3:
            # Only this network's own selection can apply its network files,
            # settings and keys. Any selection can record repository presence.
            self.points_bundle = True
            self.selection = bool(header.selection) and self.settings.network in (None, header.network)
            if not self.selection:
                self.network_files = False
            rows5 = _points_rows(self.manifest_path)
            _check_holders(header, rows5)
            held_by = {(p, c): k for p, c, _r, _s, k in rows5}
        result.created = header.created
        expected = _member_checksums(header, rows)
        for name, (checksum, _size_) in got.items():
            if name not in expected:
                raise ApplyError(2, f"bundle is malformed: {name!r} is not in its manifest")
            if expected[name] != checksum:
                raise ApplyError(2, f"{name} does not match the manifest — the bundle is damaged; "
                                    "copy it again")
        if header.file_count is not None and len(got) != header.file_count:
            raise ApplyError(5, f"bundle is truncated: expected {header.file_count} file(s), "
                                f"got {len(got)} — copy it again")
        by_repo: dict = {}
        for p, c, r in rows:
            by_repo.setdefault(r, []).append((p, c))
        if header.format != 3:
            for repo, meta in sorted((header.repos or {}).items()):
                if repo_digests(by_repo.get(repo, []), {repo: meta["bases"]})[repo] != meta["digest"]:
                    raise ApplyError(2, f"{meta['label']}: its files do not match the version the bundle names")
        if self._foreign_input is not None:
            header, rows, result = self._foreign_input
            result.created = header.created
            got = {name: value for name, value in got.items() if name in self._kept_members}
            by_repo = {}                      # the deployed repositories' keys/ files go with them (renamed too)
            for p, c, r in rows:
                by_repo.setdefault(r, []).append((p, c))
        sizes = {cs: size for cs, size in got.values()}

        def have(cs):
            # Arrived with this bundle (a dry run only hashed it), or in the store.
            return cs in sizes or store.has(cs)
        if progress:
            progress("check")

        # Check everything before writing anything: each repository's new
        # version is complete (or refused alone), and so are the network files.
        planned: dict[str, dict] = {}
        signatures = self._signatures = {}      # (repository, track, ident) → what the sending side found wrong
        self._problems = {}                     # …and in its own words: all it says of an older mmw's bundle
        for repo, pmeta in sorted((header.points or {}).items() if header.format == 3 else ()):
            mine = by_repo.get(repo, [])
            point_files: list[dict] = [{} for _ in pmeta["points"]]
            for p, c in mine:                             # each row to the points that hold it
                for i in held_by.get((p, c), ()):
                    if i < len(point_files):
                        point_files[i][p] = c
            drafts = []
            for i, pt in enumerate(pmeta["points"]):
                drafts.append((PointDraft(pt["track"], pt["ident"], pt["date"], pt.get("fields") or {},
                                          point_files[i]),
                               pt["stamp"], pt.get("snap_label")))
                signatures[repo, pt["track"], pt["ident"]] = pt.get("signature")
                self._problems[repo, pt["track"], pt["ident"]] = pt.get("problems") or []
            # Its rows no point holds (a deployed repository's keys/LABEL/):
            # files no Release claims, as their own content point.
            loose = {p: c for p, c in mine if not held_by.get((p, c))}
            if loose:
                # Their own track: never newer than, so never hiding, the repo's own loose files.
                drafts.append((PointDraft("keys", content_ident(loose), header.created, {}, loose),
                               header.created, header.created_label))
            planned[repo] = {"meta": {"label": pmeta["label"], "bases": pmeta["bases"],
                                      "changes": pmeta.get("changes")}, "rows": mine,
                             "points": drafts, "names": pmeta.get("labels") or []}
        for repo, meta in sorted((header.repos or {}).items() if header.format != 3 else ()):
            mine = by_repo.get(repo, [])
            # Out of order or missing its start: never refused — its points
            # join the timeline, and any whose files are not all here wait.
            planned[repo] = {"meta": meta, "rows": mine}
        # An older bundle of a network than one taken here (applied again, or late): its points join the
        # history, and what the newer one said of the network — suites, nginx, settings, keys — stays.
        taken = db.newest_taken(header.network)
        self.follows = header.previous is not None and header.previous == taken
        self.stale = bool((header.format != 3 or header.selection) and taken and header.created < taken
                          and not self.follows)
        if self.stale:
            self.network_files = False
            result.lines.append(older_line(header.network, header.created, taken))
        self.left = identity.left_out(self._known, header)
        # A root nothing was ever put in: whoever's bundle this is, the mirror is that network's now.
        self.fresh = not db.repo_states() and not db.applied()
        network = ({p: c for p, c, r in rows if r is None}
                   if (header.format != 3 or self.selection) and not self.stale else {})
        missing = [p for p, c in network.items() if not have(c)]
        if missing:
            raise ApplyError(3, f"{len(missing)} network file(s) are not here (first: {missing[0]}) — "
                                f"bring a full bundle: mmw bundle -n {header.network} --full")
        before = db.network_files()
        result.network_changed = not self.foreign and not self.stale and any(
            (before.get(p) != network.get(p)) for p in set(before) | set(network) if p.startswith("nginx/"))

        if self.dry_run:
            for repo, plan in planned.items():
                result.lines.append(f"  {plan['meta']['label']}  would take {len(plan['points'])} point(s)"
                                    if "points" in plan else f"  {plan['meta']['label']}  would go to v{plan['meta']['to']}")
                result.lines.extend(f"  {plan['meta']['label']}  {line}" for line in changes_said(plan['meta']))
                if any(t.recipe for t in db.tracks(repo)):
                    result.lines.append(f"  {plan['meta']['label']}  is kept combined: what it brings joins what is served")
            if "runtime" in self.seen:
                result.lines.append(f"  {RUNTIME_NOTE}")
        self._checked = (header, rows, result, planned, network, sizes)
        return result

    @staticmethod
    def _older_lines(db, repo: str, label: str, outcomes, chosen: dict[int, int], result) -> None:
        """A point this bundle brought that is older than what its track serves."""
        for o in outcomes:
            if o.point is None or o.status not in ("new", "widened", "refilled"):
                continue
            track = db.point(o.point).track
            if db.track(track).recipe:
                continue                          # what it has newer was combined in, and said
            serving = chosen.get(track)
            if serving is not None and serving != o.point and db.point(serving).date > o.date:
                result.lines.append(f"  {label}  {o.suite or 'files'} {_day(o.date)} stored (older than the "
                                    f"{_day(db.point(serving).date)} being served)")

    @_names_full_disk
    def commit(self, *, others_changed: bool = False) -> "ApplyResult":
        """Record the checked versions, place the network files, switch each
        hostname whole. A stop before anything changed anywhere raises; once
        another root of the set has changed (`others_changed`), a stop
        stores and holds instead."""
        header, rows, result, planned, network, sizes = self._checked
        db, roots, store, root, progress, stop_event = (self.db, self.roots, self.store, self.root,
                                                        self.progress, self.stop_event)
        say = self.say
        if stop_event is not None and stop_event.is_set() and not others_changed:
            raise ApplyError(5, "stopped before anything changed — what arrived is stored")
        if not self._lock.ours():
            raise ApplyError(5, "this site's lock was broken, or taken by another run, while this one waited — it "
                                "changed nothing here; apply the bundle again")
        # Nothing applied here before: nginx was never started for this root.
        self.first_time = not db.applied()
        # Carried signing keys first: a site layer re-signs as its repository switches.
        if not self.points_bundle or self.selection:
            result.lines.extend(self._import_keys())
        recorded: dict[str, list] = {}
        newest_before: dict[str, dict] = {}      # repo → its file track → network → the newest it had brought
        arrived = set(sizes)
        # Any network's bundle names what was adopted (an adopted tree is one
        # repository, whichever network brings it).
        every_base = [b for plan in planned.values() for b in plan["meta"]["bases"]]
        for arriving, here in self._aliases.items():
            if arriving != here and db.repo_state(here) is not None:
                db.set_meta(f"{ALIAS}{arriving}", here)
        for repo, plan in planned.items():
            _claim_adopted(db, repo, plan["meta"], result, every_base)
            if not self.foreign and not self.stale and (not self.points_bundle or self.selection):
                _rebase_to(db, repo, plan, result)   # only this network's own selection moves its host
        result.lines[:0] = [f"  {line}" for line in getattr(self, "_identity_lines", [])
                            if f"  {line}" not in result.lines]
        db.bringing = bundle_key(header.created, header.network) if self.record else None
        for repo, plan in planned.items():
            meta = plan["meta"]
            rows = dict(plan["rows"])
            known = {c: _size(store, c, sizes) for c in set(rows.values()) if c in sizes or store.has(c)}
            if "points" in plan:
                checked = []
                outcomes = import_points(db, store, repo, meta["label"], meta["bases"], plan["points"], known,
                                         arrived, checked)
                result.lines.extend(f"  {line}" for line in checked)
                if header.selection:
                    db.set_present(repo, {d.track for d, _st, _lb in plan["points"]}, network=header.network,
                                   created=header.created, follows=self.follows)
                _take_names(db, repo, plan["names"])
            else:
                checked = []
                outcomes = import_rows(db, store, repo, meta["label"], meta["bases"], rows, known,
                                       header.created, header.created_label, arrived, own=not self.foreign,
                                       network=header.network if not self.foreign else None, said=checked)
                result.lines.extend(f"  {line}" for line in checked)
            recorded[repo] = outcomes
            label = meta["label"]
            for (d, *_rest), o in zip(plan.get("points", ()), outcomes):
                said = _mark_signature(db, o, self._signatures.get((repo, d.track, d.ident)))
                if said:
                    result.lines.append(f"  ! {label}  {o.suite or 'files'} {_day(o.date)}: {said}")
                from mmw.core.signatures import problem
                verdict = self._signatures.get((repo, d.track, d.ident))
                for other in self._problems.get((repo, d.track, d.ident), ()):
                    if not verdict or other != problem(verdict):
                        result.lines.append(f"  ! {label}  {o.suite or 'files'} {_day(o.date)}: {other}")
            if self.selection and not self.stale:
                _own_keys(db, repo, header)
            newest_before[repo] = {t.id: db.newest_brought(t.id) for t in db.tracks(repo) if not t.name}
            for o in outcomes:
                if o.point is not None and o.status != "conflict":
                    db.note_brought(o.point, header.network)
                what = f"{o.suite or 'files'} {_day(o.date)}"
                if o.status == "conflict":
                    why = o.note if o.note.startswith("its ") else f"{o.note} differs inside one Release"
                    result.refused_suites.setdefault(repo, []).append(what)
                    if all(x.status == "conflict" for x in outcomes):
                        result.refused[repo] = why       # the repository as a whole: nothing of it taken
                    result.lines.append(f"  {label}  {what} refused: {why} — "
                                        "the bundle or this mirror is damaged; run mmw site verify")
                elif o.status == "incomplete" or (o.status == "kept" and o.missing):
                    if o.status == "kept":
                        result.lines.append(f"  {label}  {what}: kept this mirror's copy of {o.note} — "
                                            "mmw site verify --points shows which matches its Release")
                    result.incomplete.setdefault(repo, []).append(o)
                    fix = (f"mmw bundle -n {header.network} --repo '{label}' --full" if header.selection else
                           f"on {header.network}'s far side: mmw site bundle --to {self.settings.network} "
                           f"--repo '{label}' --all" if self.points_bundle else
                           f"mmw bundle -n {header.network} --repo '{label}' --full")
                    part = db.point(o.point).waiting
                    result.lines.append(
                        f"  {label}  {what} stored, incomplete: {o.missing} file(s) missing — "
                        + ("waiting beside the complete one of that day; " if part else "") + f"bring them: {fix}")
                elif o.status == "kept":
                    result.lines.append(f"  {label}  {what}: kept this mirror's copy of {o.note} — "
                                        "mmw site verify --points shows which matches its Release")

        db.bringing = None
        # A repository the network's earlier bundle listed and this one says
        # left: no longer this network's — retired once no network brings it.
        for repo in self.left if header.selection else ():
            state = db.repo_state(repo)
            if repo in planned or state is None or db.get_meta(f"moving_in:{repo}"):
                continue
            if header.network not in db.repo_networks(repo):
                # Noted by a run that was cut off before it switched: what no network sends still goes.
                if not any(t.gone and t.pinned is None for t, _d, _p in _served_by_track(db, state).values()):
                    continue
            elif not db.set_present(repo, set(), network=header.network, created=header.created,
                                    follows=self.follows):
                continue                           # an older bundle than the one that brought it
            still = any(not t.gone for t in db.tracks(repo))
            result.lines.append(f"  {state.label}  no longer in {header.network} — "
                                + (f"still served for {', '.join(sorted(db.repo_networks(repo)))}" if still
                                   else "stops being served"))
            planned[repo] = {"meta": {"label": state.label, "bases": state.bases}, "rows": []}
            if still and self.network_files:       # its hostname and keys were this network's: they stay with it
                planned[repo]["rows"] = _left_to_others(db, store, repo, network, header, self.foreign_mirrors)
            recorded[repo] = []

        if not self.network_files:
            result.network_changed = False     # nothing of the network's was touched
        if self.network_files:
            old = roots.network_files(db, roots.primary)
            served = _served_by_repos(db, set(old) - set(network))
            # A path a repository in this bundle holds is that repository's now
            # (an adopted tree's files start as the network's) — but until that
            # repository serves it, it stays the network's: kept, and recorded,
            # so a stop, hold or incomplete point never leaves it unserved, and
            # the bundle after the repository drops it removes it.
            claimed = {p for plan in planned.values() for p, _c in plan["rows"]}
            carried = {rel: cs for rel, cs in old.items()
                       if rel not in network and rel in claimed and rel not in served}
            keep = {**network, **carried}
            db.set_network_files(keep, {c: _size(store, c, sizes) for c in keep.values()})
            new = roots.network_files(db, roots.primary)
            for rel, checksum in sorted(new.items()):
                if old.get(rel) != checksum or not disk_io.ops.exists(root / rel):
                    place_served_file(store, root, rel, checksum, network=True)
            for rel in sorted(set(old) - set(new)):
                if rel in served:
                    continue                    # a repository serves it now: only the record goes
                try:
                    if disk_io.ops.remove(root / rel) is not None:
                        _prune_empty_parents(str(root), str((root / rel).parent))
                except OSError as exc:
                    result.lines.append(f'  {rel}: new network files installed; obsolete file could not be removed ({exc})')
        if header.settings and self.network_files:
            db.set_meta("settings", header.settings)
        if not self.settings.network and not self.foreign and (self.network_files or self.fresh) and header.network:
            # A new mirror, or one made by adopting what was here: its first bundle claims it.
            self.settings = self.settings.model_copy(update={"network": header.network})
            save_settings(self.home, self.settings)
        if self.foreign_mirrors:
            known = json.loads(db.get_meta("foreign_mirrors") or "{}")
            known.update(self.foreign_mirrors)
            db.set_meta("foreign_mirrors", json.dumps(known, sort_keys=True))
        # One root, the bundle's own nginx — until another network's
        # repository is deployed here: then nginx is generated, as for several.
        if generates_nginx(db, roots):
            result.network_changed = write_root_nginx(db, roots) or result.network_changed
        for name, data in sorted(self.tls.items() if not self.stale and (not self.points_bundle or self.selection)
                                 else ()):
            _install_tls(str(root), name, io.BytesIO(data))

        # What is kept combined takes the new points in now, before anything switches.
        from mmw.site.recipe import update
        for repo in recorded:
            result.lines.extend(f"  {planned[repo]['meta']['label']}  {line}" for line in update(
                db, roots, repo, bundle=bundle_key(header.created, header.network) if self.record else None))
        forward, stopped = self.forward, False
        for group in self.switch_order({r: planned[r]["meta"] for r in recorded}):
            # A hostname switches whole: Stop is looked at before each one.
            stopped = stopped or (stop_event is not None and stop_event.is_set())
            for repo in group:
                label, state = planned[repo]["meta"]["label"], db.repo_state(repo)
                served = _served_by_track(db, state)
                was = ", ".join(_day(d) for _t, d, _p in served.values()) if served else None
                chosen, warnings = choose(db, store, repo)
                result.lines.extend(f"  {label}  {w}" for w in warnings)
                # An empty state removes the last served tracks once they all retire.
                if not chosen and not (served and all(t.gone and t.pinned is None for t, _d, _p in served.values())):
                    continue                                   # nothing complete to serve yet
                vid, state_warnings = ensure_state(db, store, repo, chosen)
                result.lines.extend(f"  {label}  {w}" for w in state_warnings)
                self._older_lines(db, repo, label, recorded[repo], chosen, result)
                if state and state.serving is not None and state.serving.id == vid:
                    pinned = {t.id for t in db.tracks(repo) if t.pinned is not None}
                    if any(o.status in ("new", "refilled") and o.point is not None
                           and db.point(o.point).track in pinned for o in recorded[repo]):
                        result.stored_held.append(repo)
                        result.lines.append(f"  {label}  stored, still serving {was} (pinned — mmw site "
                                            f"forward '{label}' to move on)")
                    elif any(o.status in ("new", "refilled") and o.point is not None
                             and lag_of(site_lag(db), db.track(db.point(o.point).track))
                             for o in recorded[repo]):
                        lags = {lag_of(site_lag(db), db.track(db.point(o.point).track))
                                for o in recorded[repo] if o.point is not None} - {None}
                        result.lines.append(f"  {label}  stored, still serving {was} "
                                            f"({', '.join(lag_words(x) for x in sorted(lags))} — it moves "
                                            "on once a newer point is old enough)")
                    elif not any(o.status in ("new", "widened", "refilled", "repaired", "kept", "incomplete", "conflict")
                                 for o in recorded[repo]):
                        result.lines.append(f"  {label}  already serving this")
                    db.drop_unused_states(repo)
                    continue
                if stopped:
                    db.set_held(repo, True)
                    result.stopped.append(repo)
                    result.lines.append(f"  {label}  not switched (stopped) — stored, held")
                    db.drop_unused_states(repo)
                    continue
                if self.only is not None and repo not in self.only:
                    db.set_held(repo, True)
                    result.stored_held.append(repo)
                    result.lines.append(f"  {label}  stored, {f'still serving {was}' if was else 'not served'} (held)")
                    db.drop_unused_states(repo)
                    continue
                # A repository held only by its site layer (no key then, say)
                # tries again: a key this bundle carried may be the fix.
                layer_held = bool(db.get_meta(f"hold:{repo}"))
                if state and state.held and not layer_held and not self.forward_all and repo not in forward:
                    result.stored_held.append(repo)
                    result.lines.append(f"  {label}  stored, still serving {was} (held)")
                    db.drop_unused_states(repo)
                    continue
                if progress:
                    progress("switch", repo=repo, label=label)
                switched = switch_in(db, roots, repo, vid, held=False)
                if switched.held:
                    result.stored_held.append(repo)
                    result.lines.append(f"  {label}  stored, {f'still serving {was}' if was else 'not served'} "
                                        f"(held: {switched.held})")
                    db.drop_unused_states(repo)
                    continue
                result.updated.append(repo)
                now = _served_by_track(db, db.repo_state(repo))
                refreshed = {o.point: o.status for o in recorded[repo] if o.status in ("widened", "refilled")}
                for tid, (track, date, pid) in sorted(now.items(), key=lambda kv: kv[1][0].name):
                    _t, old, was_pid = served.get(tid, (None, None, None))
                    if was_pid != pid:
                        result.lines.append(f"  {label}  {_suite_of(track)} {_day(old) if old else 'full'} → "
                                            f"{_day(date)}")
                    elif pid in refreshed:
                        result.lines.append(f"  {label}  {_suite_of(track)} {_day(date)} {refreshed[pid]}")
                from mmw.site.combine import narrowed
                result.lines.extend(f"  {label}  {line}" for line in narrowed(
                    db, repo, {tid: p for tid, (_t, _d, p) in served.items()},
                    {tid: p for tid, (_t, _d, p) in now.items()}))
                lost = _gone_with(db, store, header.network, served, now, newest_before.get(repo, {}))
                if lost:
                    result.lines.append(f"  {label}  {lost}")
                result.lines.extend(f"  {w}" for w in switched.warnings)
                db.drop_unused_states(repo)

        if disk_io.ops.is_dir(root):
            render_derived(str(root), say=lambda m: say(f"  {m}"), keep=db.network_files())
        if self.record:
            db.record_applied(header.created, header.previous, "full" if header.full else "delta", header.network)
            if not self.stale and (header.format != 3 or header.selection):
                db.set_newest_taken(header.network, header.created)
        if self.settings.auto_clean:
            from mmw.site.ops import apply_retention
            apply_retention(db, roots, self.settings)
        else:
            from mmw.site.dated import refresh
            refresh(db, roots)
        from mmw.site.certs import tls_notes
        from mmw.site.identity import shared_bases
        result.lines.extend(f"  {line}" for line in shared_bases(db))
        result.actions.extend(tls_notes(self.home))
        if progress:
            progress("done")
        if result.network_changed:
            result.actions.append("nginx config changed — recreate nginx on the serving host "
                                  "(docker compose … up -d --force-recreate)")
        if "runtime" in self.seen:
            result.actions.append(RUNTIME_NOTE)
        return result


def _own_keys(db, repo: str, header) -> None:
    """The mirror's own network brings the repository: its keys are among
    that network's files, so ones another network's bundle left beside the
    repository (from when only that one brought it) are no longer served."""
    for t in db.tracks(repo):
        if t.name == ops.KEYS_TRACK and not t.gone:
            db.set_track_networks(t.id, (), header.created)
            if not db.track(t.id).gone:              # no network was ever noted for it
                db.set_track_networks(t.id, (header.network,), header.created)
                db.set_track_networks(t.id, (), header.created)


def _left_to_others(db, store: Store, repo: str, network: dict[str, str], header, foreign_mirrors: dict) -> list:
    """The mirror's own network dropped `repo`, which another still sends.
    Its mirror entry (what nginx serves its hostname by) and its keys came
    with the own network's files: kept with the repository from now on, as
    for one deployed from another network. The keys' rows (path, checksum)."""
    entries = _entries_of(db.get_meta("settings"), repo, db.repo_state(repo).aliases)
    if entries:
        foreign_mirrors[repo] = entries
    dirs = {f"keys/{name}/" for name in [*(d.get("label") for d in entries), db.repo_state(repo).label] if name}
    keys = {p: c for p, c in db.network_files().items()
            if p.startswith(tuple(dirs)) and p not in network and store.has(c)}
    if keys:
        draft = PointDraft(ops.KEYS_TRACK, content_ident(keys), header.created, {}, keys)
        import_points(db, store, repo, db.repo_state(repo).label, db.repo_state(repo).bases,
                      [(draft, header.created, None)], db.blob_sizes(keys.values()), set())
        track = next(t for t in db.tracks(repo) if t.name == ops.KEYS_TRACK)
        db.set_track_networks(track.id, db.repo_networks(repo) - {header.network}, header.created)
    return sorted(keys.items())


def _entries_of(settings: str | None, repo: str, aliases=()) -> list[dict]:
    """A repository's mirror entries in a bundle's recorded settings. One
    recorded under another address of it (`aliases`) is given the one it is
    served at here."""
    from mmw.site.mset import entry_key
    out = []
    for d in json.loads(settings or "{}").get("mirrors", []):
        key = entry_key(d)
        if key == repo:
            out.append(d)
        elif key in aliases:
            out.append({**d, "source": repo, "source_url": repo} if "://" in repo else d)
    return out


def _gone_with(db, store: Store, network: str, before: dict, now: dict, newest_before: dict) -> str | None:
    """PyPI and VS Code are one timeline, the newest point served whole. What
    another network's point had that this bundle's doesn't, said: how many
    packages stopped being served, and a few of their names. `before`, `now`:
    `_served_by_track`; `newest_before`: track → network → what it had brought."""
    from mmw.core.point_diff import diff
    for tid, (track, _date, pid) in now.items():
        old = before.get(tid)
        if track.name or old is None or old[2] == pid:
            continue
        ident = db.point(old[2]).ident
        theirs = sorted(n for n, i in newest_before.get(tid, {}).items()
                        if n != network and i == ident and db.track_networks(tid).get(n))
        if not theirs:
            continue
        gone = [f"{name} {version}".strip() for name, _a, version, _n in
                diff(_named_files(db, old[2]), _named_files(db, pid)).removed]
        if gone:
            whose = " and ".join(theirs)
            some = ", ".join(gone[:3]) + (f" and {len(gone) - 3} more" if len(gone) > 3 else "")
            return (f"{len(gone)} package{'s' * (len(gone) != 1)} from {whose} no longer served: {some} — the newest "
                    f"bundle's packages are served, not both networks' together: mmw site combine "
                    f"'{db.repo_state(track.repo).label}' serves both from now on")
    return None


def _named_files(db, point: int) -> dict:
    from mmw.core.point_diff import packages_of
    return packages_of(db.point_files(point), lambda _path: None)


def _take_names(db, repo: str, names: list[dict]) -> None:
    """The names the connected side gave (or cleared) on points this side
    has, by track and ident: theirs win over a name given here."""
    tracks = {t.name: t.id for t in db.tracks(repo)}
    for n in names:
        tid = tracks.get(n.get("track"))
        if tid is None:
            continue
        p = next((p for p in db.points(tid, stubs=True) if p.ident == n.get("ident")), None)
        if p is not None and p.snap_label != n.get("label"):
            db.set_snap_label(p.id, n.get("label"))


def _rebase_to(db, repo: str, plan: dict, result) -> None:
    """A repository held here at another host that this bundle shows is the
    same archive (an identical Release): its history moves to the bundle's
    base, and is served there from now on."""
    state = db.repo_state(repo)
    bases = plan["meta"].get("bases") or []
    if state is None or len(state.bases) != 1 or len(bases) != 1 or state.bases == bases:
        return
    arriving = {d.ident for d, *_rest in plan.get("points", [])}
    held = {p.ident for t in db.tracks(repo) for p in db.points(t.id, stubs=True)}
    from mmw.core.repos import same_release_identity
    if not same_release_identity(arriving, held):
        return
    old, new = state.bases[0], bases[0]
    db.rebase_repo(repo, old, new)
    result.lines.append(f"  {plan['meta']['label']}  served at {new} from now on — its history from {old} is "
                        f"kept as older points; clients pointed at {old} need {new}")


def _claim_adopted(db, repo: str, meta: dict, result, every_base: list[str] | None = None) -> None:
    """A repository new here that a tree adopted from apply.py already holds
    (`adopted:<base>`): it is that one, now named. The same bases first;
    else one whose every base lies under this repository's — a flat
    repository's Release in a subdirectory gives a deeper base than the
    connected side's — and only where no other repository in the bundle
    (`every_base`) has a longer base over it. Another adopted repository
    under the same bases is said, not merged."""
    from mmw.site.adopt import ADOPTED
    if db.repo_state(repo) is not None or not meta.get("bases"):
        return
    mine = list(meta["bases"])
    every = sorted(set(every_base or []) | set(mine), key=len, reverse=True)

    def owner(b: str) -> str | None:
        return next((m for m in every if b == m or b.startswith(m + "/")), None)
    adopted = [st for st in db.repo_states() if st.repo.startswith(ADOPTED) and st.bases]
    exact = [st for st in adopted if sorted(st.bases) == sorted(mine)]
    under = [st for st in adopted if st not in exact and all(owner(b) in mine for b in st.bases)]
    found = (exact or under)[:1]
    for st in found:
        db.rename_repo(st.repo, repo, meta["label"], mine)
        result.lines.append(f"  {meta['label']}  is the repository adopted at {', '.join(st.bases)}")
    for st in (exact + under)[1:]:
        result.lines.append(f"  {meta['label']}  another tree adopted at {', '.join(st.bases)} lies under it "
                            f"too — still served on its own ({st.repo}); remove it once "
                            f"{meta['label']} serves its files")


def _direct_members(src: str, stop_event):
    """Yield the manifest before payload, even for older unordered bundles."""
    from itertools import chain
    from shutil import copyfileobj
    from tempfile import TemporaryDirectory

    with ExitStack() as stack:
        members = stack.enter_context(closing(members_of(src)))
        first = next(members, None)
        if first is None:
            return
        if first.name == MANIFEST_MEMBER:
            yield first
            yield from members
            return

        # A file can be reopened. Only stdin needs to spool its early members.
        spool = Path(stack.enter_context(TemporaryDirectory(prefix="mmw-apply-"))) if src == "-" else None
        pending = []
        for m in chain((first,), members):
            if stop_event is not None and stop_event.is_set():
                raise ApplyError(5, "stopped before anything was applied")
            if m.name == MANIFEST_MEMBER:
                break
            if spool is not None:
                if m.kind == "file":
                    with disk_io.ops.open_file(spool / str(len(pending)), "wb") as fh:
                        copyfileobj(m.fh, fh)
                pending.append(replace(m, fh=None))
        else:
            raise ApplyError(2, "bundle is malformed: no .mmw/manifest.jsonl")

        if spool is None:
            if m.kind != "file":
                raise ApplyError(2, "bundle is malformed: .mmw/manifest.jsonl is not a file")
            manifest = m.fh.read()
            yield replace(m, fh=io.BytesIO(manifest))
            members.close()
            replay = stack.enter_context(closing(members_of(src)))
            checked_manifest = False
            for member in replay:
                if member.name == MANIFEST_MEMBER and not checked_manifest:
                    if member.kind != "file" or member.fh.read() != manifest:
                        raise ApplyError(2, "the bundle manifest changed while reading it")
                    checked_manifest = True
                else:
                    yield member
            if not checked_manifest:
                raise ApplyError(2, "the bundle manifest disappeared while reading it")
        else:
            yield m
            for i, member in enumerate(pending):
                if member.kind == "file":
                    with disk_io.ops.open_rb(spool / str(i)) as fh:
                        yield replace(member, fh=fh)
                else:
                    yield member
            yield from members


def apply_bundle(home: Path, src: str, *, forward: set[str] | None = None, forward_all: bool = False,
                 dry_run: bool = False, say=print, only: set[str] | None = None, progress=None,
                 stop_event=None) -> "ApplyResult":
    """Apply the bundle at `src` to the one root whose home is `home` (see
    `RootApply`). `progress` also gets receive(name, bytes) per member.
    Another network's bundle contributes history for repositories already here.
    An mmw runtime in this network's bundle is ignored, with a note."""
    with RootApply(home, dry_run=dry_run, forward=forward, forward_all=forward_all, only=only,
                   progress=progress, stop_event=stop_event, say=say) as ra:
        with _truncation(), closing(_direct_members(src, stop_event)) as members:
            for i, m in enumerate(members):
                if stop_event is not None and stop_event.is_set():
                    raise ApplyError(5, "stopped before anything was applied")
                if progress:
                    progress("receive", name=m.name, bytes=m.size)
                if i == 0:
                    if m.kind != "file":
                        raise ApplyError(2, "bundle is malformed: .mmw/manifest.jsonl is not a file")
                    ra.begin(m.fh.read())
                elif m.name == MANIFEST_MEMBER:
                    raise ApplyError(2, "bundle is malformed: more than one .mmw/manifest.jsonl")
                else:
                    ra.take(m)
        return ra.finish()


@contextmanager
def _truncation():
    """A bundle cut off inside a member (found while reading it) is said plainly."""
    try:
        yield
    except (tarfile.ReadError, EOFError) as e:
        raise ApplyError(5, f"bundle is truncated ({e}) — copy it again") from None

# ── planning, for the TUI's review ───────────────────────────────────────────

@dataclass(frozen=True)
class PlanRow:
    repo: str
    label: str
    from_number: int | None
    to_number: int
    files_sent: int
    bytes_sent: int
    serving_number: int | None
    held: bool
    unchanged: bool
    root: Path
    points: int | None = None        # format 3: how many points it brings
    to_date: str | None = None       # the newest date it brings (a stamp)
    serving_date: str | None = None  # the newest upstream date it serves (a stamp; else when it was stored)
    point_dates: tuple[tuple[str, str], ...] = ()  # arriving (suite/track, upstream date) pairs
    problems: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()    # per suite: 'jammy: brings 37 upgrades, …' (see `changes_said`)


@dataclass(frozen=True)
class ApplyPlan:
    created: str
    network: str
    rows: list
    network_files: int
    bytes: int


def _scan_sizes(src: str, scratch: Path) -> dict[str, int]:
    """Write the bundle's manifest to `scratch`; the sizes of its members (one pass)."""
    from mmw.core.served_tree import is_safe_path
    path = Path(src)
    sizes: dict[str, int] = {}
    if disk_io.ops.is_dir(path):
        manifest = path / MANIFEST_MEMBER
        if not disk_io.ops.exists(manifest):
            raise ApplyError(2, f"{path} is not a stage directory: it has no {MANIFEST_MEMBER}")
        disk_io.ops.write_bytes(scratch, disk_io.ops.read_bytes(manifest))
        for dirpath, _dirs, files in disk_io.ops.walk(path):
            for fn in files:
                rel = (Path(dirpath) / fn).relative_to(path).as_posix()
                sizes[rel] = disk_io.ops.stat(Path(dirpath) / fn).st_size
        return sizes
    try:
        with tarfile.open(path, mode="r:") as tar:
            found = False
            for m in tar:
                name = m.name[2:] if m.name.startswith("./") else m.name
                if name == MANIFEST_MEMBER and m.isreg():
                    disk_io.ops.write_bytes(scratch, tar.extractfile(m).read())
                    found = True
                elif m.isreg() and is_safe_path(name):
                    sizes[name] = m.size
    except (tarfile.ReadError, EOFError, OSError) as e:
        raise ApplyError(5, f"{path} is not a bundle, or is truncated: {e}") from None
    if not found:
        raise ApplyError(2, f"{path} has no {MANIFEST_MEMBER} — it is not an mmw bundle")
    return sizes


_SIZES: dict[tuple, tuple[bytes, dict[str, int]]] = {}


def _manifest_and_sizes(src: str, scratch: Path) -> dict[str, int]:
    """Write the bundle's manifest to `scratch`; the sizes of its members.
    Read once per bundle per process: a header scan of an old 120 GB tar takes
    minutes, and the home screen and the placement both ask."""
    try:
        st = disk_io.ops.stat(src)
        key = (str(Path(src).resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None and key in _SIZES:
        manifest, sizes = _SIZES[key]
        disk_io.ops.write_bytes(scratch, manifest)
        return dict(sizes)
    sizes = _scan_sizes(src, scratch)
    if key is not None and not disk_io.ops.is_dir(Path(src)):
        _SIZES.clear()                              # one bundle at a time is plenty
        _SIZES[key] = (disk_io.ops.read_bytes(scratch), dict(sizes))
    return sizes


def plan_apply(target, src: str) -> ApplyPlan:
    """What applying `src` would do, from its manifest and member sizes —
    nothing is stored or checked beyond that. `target`: one root's home, or
    a mirror set (each repository as the root holding it sees it)."""
    import tempfile
    from mmw.core.repos import attribute
    if src == "-":
        raise ValueError("a bundle on stdin can't be planned — it can only be read once")
    single = isinstance(target, (str, Path))
    homes = [Path(target)] if single else []
    roots_here = None if single else list(target.roots)
    tmpdir = tempfile.TemporaryDirectory()
    scratch = Path(tmpdir.name) / "plan-manifest.jsonl"
    try:
        sizes = _manifest_and_sizes(src, scratch)
        header, rows = iter_manifest_v2(scratch)
        rows = list(rows)
    except (ValueError, KeyError, TypeError) as e:
        raise ApplyError(2, f"its manifest can't be read: {e}") from None
    finally:
        tmpdir.cleanup()
    if (header.format or 1) < 2:
        raise ApplyError(5, 'this bundle was made for apply.py by an older mmw — bundle again with this one '
                            '(a tree apply.py already manages converts with `mmw site adopt PATH`)')
    if roots_here is not None:
        # As the apply does: a repository here under another name (an adopted one) is that one.
        from mmw.site import identity
        foreign = bool(target.network) and header.network != target.network
        same = identity.match(identity.known_from_set(target), header, foreign=foreign)
        if header.format == 3:
            header, rows = identity.rekey(header, rows, same.mapping, same.rebase)
        elif same.mapping:                              # format 2's sizes go by the bundle's own paths: keys only
            header, rows = identity.rekey(header, rows, same.mapping)
    repos = _repo_meta(header)
    bases = {r: m["bases"] for r, m in repos.items()}
    if header.format == 3:
        digests = repo_digests([(p, c) for p, c, r in rows if r in repos], bases)
        repos = {r: {**m, "digest": digests.get(r)} for r, m in repos.items()}
    sent: dict[str, list[int]] = {r: [0, 0] for r in repos}
    owner = ({blob_member(c): r for _p, c, r in rows if r is not None} if header.format == 3 else {})
    for name, size in sizes.items():
        repo = owner.get(name) if header.format == 3 else attribute(name, bases)
        if repo in sent:
            sent[repo][0] += 1
            sent[repo][1] += size
    out = []
    found: dict[str, tuple] = {}
    served_dates: dict[str, str] = {}   # by the newest upstream date served: what `to_date` compares with
    if roots_here is None:
        for home in homes:
            with SiteDB(home) as db:
                for repo in repos:
                    st = db.repo_state(repo)
                    if st is not None and repo not in found:
                        found[repo] = (st, Path(load_site(home).root))
            for repo, d in served_upstream_dates(home, repos).items():
                served_dates.setdefault(repo, d)
        first_root = Path(load_site(homes[0]).root) if homes else None
    else:
        for r in roots_here:
            for st in r.status():
                if st.repo in repos and st.repo not in found:
                    found[st.repo] = (st, Path(r.info.path))
            for repo, d in r.served_dates(list(repos)).items():   # an ssh root: none (when stored, then)
                served_dates.setdefault(repo, d)
        first_root = Path(roots_here[0].info.path) if roots_here else None
    for repo, meta in sorted(repos.items(), key=lambda kv: kv[1]["label"].lower()):
        st, root = found.get(repo, (None, first_root))
        serving = st.serving.number if st and st.serving else None
        out.append(PlanRow(repo, meta["label"], meta["from"], meta["to"], sent[repo][0], sent[repo][1],
                           serving, bool(st and st.held),
                           # By content: version numbers on the two sides are not the same count.
                           bool(st and st.serving and meta["digest"] and st.serving.digest == meta["digest"]),
                           root, meta.get("points"), meta.get("to_date") or header.created,
                           served_dates.get(repo) or (st.serving.stamp if st and st.serving else None),
                           tuple(meta.get("point_dates", ())), tuple(meta.get("problems", ())),
                           tuple(meta.get("changes", ()))))
    network = sum(1 for _p, _c, r in rows if r is None)
    return ApplyPlan(header.created, header.network, out, network,
                     sum(v for k, v in sizes.items() if not k.startswith(".mmw/")))


# ── several roots ────────────────────────────────────────────────────────────


def _day(stamp: str) -> str:
    from mmw.site.versionref import day
    return day(stamp)


def _day_time(stamp: str) -> str:
    from mmw.site.versionref import day_time
    return day_time(stamp)


def _suite_of(track) -> str:
    from mmw.site.tracks import track_suite
    return track_suite(track)


def _served_by_repos(db, paths: set[str]) -> set[str]:
    """Which of `paths` some repository here serves now."""
    if not paths:
        return set()
    out: set[str] = set()
    for st in db.repo_states():
        if st.serving is None:
            continue
        mine = {p for p in paths if p.startswith("keys/") or any(p.startswith(b + "/") for b in st.bases)}
        if mine:
            out |= mine & set(db.served_files(st.serving.id, db.repo_overlay(st.repo)))
    return out


def served_upstream_dates(home: Path, repos) -> dict[str, str]:
    """Each repository's newest upstream date among the points it serves."""
    out = {}
    with SiteDB(home) as db:
        for repo in repos:
            dates = [d for _t, d, _p in _served_by_track(db, db.repo_state(repo)).values()]
            if dates:
                out[repo] = max(dates)
    return out


def _served_by_track(db, state) -> dict:
    """{track id: (TrackInfo, date, point id)} of what `state` serves (nothing: {}).
    Keyed by id: a track's record changes as it switches (`previous`)."""
    if state is None or state.serving is None:
        return {}
    out = {}
    for pid in db.state_points(state.serving.id):
        point = db.point(pid)
        if point is not None:
            out[point.track] = (db.track(point.track), point.date, pid)
    return out


def generates_nginx(db, roots: Roots) -> bool:
    """Whether mmw writes this site's nginx itself: several roots, another
    network's repositories here, or no bundle's nginx at all (a mirror made
    by adopting what was there) — else the bundle's own nginx serves."""
    if not db.get_meta("settings"):
        return not any(p.startswith("nginx/") for p in db.network_files())
    return bool(roots.multi or db.get_meta("foreign_mirrors"))


def write_root_nginx(db, roots: Roots) -> bool:
    """Generate every root's nginx for the repositories placed there; whether
    any of it changed."""
    import hashlib
    import json
    from mmw.site.nginx import site_nginx_files
    settings_json = db.get_meta("settings")
    changed = False
    for r in roots.all:
        rroot = Path(r.path)
        if not disk_io.ops.is_dir(rroot / ".mmw" / "store"):
            continue
        foreign = [m for ms in json.loads(db.get_meta("foreign_mirrors") or "{}").values() for m in ms]
        placed = roots.placed_in(db, r)
        placed |= {a for st in db.repo_states() if st.repo in placed for a in st.aliases}     # as its network names it
        files = site_nginx_files(settings_json, placed, r, primary=roots.serves_extras(r),
                                 extra_mirrors=foreign)
        before = roots.generated(db, r)
        after = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
        for rel, data in files.items():
            # What is on disk, not what was recorded: a bundle's own nginx may just have been placed over it.
            if not disk_io.ops.exists(rroot / rel) or disk_io.hash_file(rroot / rel) != after[rel]:
                disk_io.ops.atomic_write(rroot / rel, data, tmp_dir=roots.store(r).place_tmp, served=True)
                changed = True
        stale = set(before) - set(after)
        if r.name == roots.primary.name:
            # The bundle's own nginx text, from when this was a one-root site.
            stale |= {p for p in db.network_files() if p.startswith("nginx/") and not p.endswith(".tar")
                      and p not in after and disk_io.ops.exists(rroot / p)}
        for rel in stale:
            disk_io.ops.remove(rroot / rel)
        if before != after or stale:
            changed = True
            db.set_meta(f"nginx:{r.name}", json.dumps(after, sort_keys=True))
    return changed


def settle_nginx(db, roots: Roots) -> bool:
    """After repositories changed here: mmw's own nginx rewritten when it
    writes it; when it no longer does (a one-root site whose last repository
    from another network is gone), what it generated goes and the bundle's
    own nginx is put back. Whether anything changed."""
    if generates_nginx(db, roots):
        return write_root_nginx(db, roots)
    changed = False
    for r in roots.all:
        before = roots.generated(db, r)
        if not before:
            continue
        rroot, store = Path(r.path), roots.store(r)
        network = db.network_files() if r.name == roots.primary.name else {}
        for rel in before:
            disk_io.ops.remove(rroot / rel)
        for rel, checksum in sorted(network.items()):
            if rel.startswith("nginx/") and store.has(checksum) and not disk_io.ops.exists(rroot / rel):
                place_served_file(store, rroot, rel, checksum, network=True)
        db.delete_meta(f"nginx:{r.name}")
        changed = True
    return changed


# ── a set of roots: one pass, routed by hostname ─────────────────────────────

def _host(meta: dict, repo: str) -> str:
    return (meta.get("bases") or [repo])[0].split("/", 1)[0]


@dataclass
class SetApplyPlan:
    network: str
    created: str
    hosts: dict[str, list[str]]                 # hostname → repository keys
    labels: dict[str, str]                      # repository key → label
    owner: dict[str, str | None]                # hostname → root name (None: new to the mirror)
    sizes: dict[str, int]                       # hostname → bytes of its files
    network_bytes: int
    missing: list[str] = field(default_factory=list)
    sized: bool = True                          # sizes known (a tar on stdin, without "s": not)
    repo_sizes: dict[str, int] = field(default_factory=dict)
    # hostname (None: the network's own files) → checksum → size: what any
    # placement needs is worked out from this, never by reading the bundle again.
    host_checksums: dict = field(default_factory=dict)
    locations: dict[str, str] = field(default_factory=dict)     # root name → location, for the roots here
    foreign: bool = False                       # another network's bundle
    not_here: dict[str, str] = field(default_factory=dict)      # its repositories this mirror lacks: key → label
    lines: tuple[str, ...] = ()                 # what applying it would say about another network's bundle
    full: bool = True                           # False: only what its network wasn't sent before
    older: bool = False                         # than the network's newest bundle here (`lines` says so)


@dataclass
class SetApplyResult:
    per_root: dict[str, "ApplyResult"] = field(default_factory=dict)
    held_back: dict[str, str] = field(default_factory=dict)      # hostname → why
    lines: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    created: str = ""
    made: list[str] = field(default_factory=list)                # roots this apply created
    paths: dict[str, str] = field(default_factory=dict)          # root name → its path here
    foreign: bool = False                                        # another network's bundle: history only
    skipped: list[str] = field(default_factory=list)             # its repositories not mirrored here (labels)
    unknown: list[str] = field(default_factory=list)             # --deploy names it has no repository for

    def merged(self) -> "ApplyResult":
        """One `ApplyResult` for the whole set (what the TUI shows)."""
        out = ApplyResult(created=self.created, lines=list(self.lines), actions=list(self.actions),
                          foreign=self.foreign, skipped=list(self.skipped))
        for r in self.per_root.values():
            out.updated += r.updated
            out.stored_held += r.stored_held
            out.refused.update(r.refused)
            out.refused_suites.update(r.refused_suites)
            out.incomplete.update(r.incomplete)
            out.stopped += r.stopped
            out.network_changed = out.network_changed or r.network_changed
        return out


def nginx_steps(result: "SetApplyResult") -> list[tuple[str, str, list[str]]]:
    """What a person runs on the serving host after an apply, per root: a new
    root's first start (load the image, start it), a changed one's recreate."""
    out = []
    for name, r in result.per_root.items():
        path = result.paths.get(name)
        if path is None:
            continue
        if name in result.made:
            out.append((name, "start", start_nginx(Path(path))))
        elif r.network_changed:
            out.append((name, "recreate", [f"docker compose -f {_compose_copy(Path(path))} up -d --force-recreate",
                                           "(or whatever file you started it with)"]))
    return out


def _compose_copy(root: Path) -> str:
    """Where the commands mmw prints keep the Compose file: outside the served
    folder, whose own copy every apply writes again."""
    import re
    return f"~/mmw-{re.sub(r'[^A-Za-z0-9_-]+', '-', root.name).strip('-') or 'mirror'}.yaml"


def start_nginx(root: Path) -> list[str]:
    """The commands that start nginx for a root the first time. Its
    compose.yaml names a placeholder for the served folder (nginx/README.md):
    the copy made here has this root's path."""
    import re
    from shlex import quote
    compose, copy = root / "nginx" / "compose.yaml", _compose_copy(root)
    cmds = [f"docker load -i {quote(str(tar))}"
            for folder in ("nginx", "vscode-gallery") for tar in sorted(disk_io.ops.glob(root / folder, "*.tar"))]
    try:
        text = disk_io.ops.read_text(compose)
    except OSError:                     # over ssh, or not laid out: what it says is known all the same
        text = ""
    found = re.search(r"/path/to/[^/:\"]+(?=:/srv/mmw)", text)
    plain = re.sub(r"[][\\.*^$#]", r"\\\g<0>", found[0]) if found else "/path/to/[^/:]*"
    path = re.sub(r"[\\&#]", r"\\\g<0>", str(root))
    fill = quote(f"s#{plain}#{path}#")
    return [*cmds, f"sed {fill} {quote(str(compose))} > {copy}", f"docker compose -f {copy} up -d"]


class _Member:
    def __init__(self, name, kind, fh, linkname, size):
        self.name, self.kind, self.fh, self.linkname, self.size = name, kind, fh, linkname, size


class _Spool:
    """Content more than one root of a set needs, held here for the length of
    one apply; it answers `export_blob` like a root does."""

    def __init__(self, path: Path):
        self.path = path

    def put(self, fh, checksum: str, name: str) -> None:
        import hashlib
        disk_io.ops.mkdir(self.path, parents=True, exist_ok=True)
        dest = self.path / checksum
        if disk_io.ops.exists(dest):
            while fh.read(1 << 20):
                pass
            return
        h, tmp = hashlib.sha256(), self.path / (checksum + ".part")
        with disk_io.ops.open_file(tmp, "wb") as out:
            while chunk := fh.read(1 << 20):
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest() != checksum:
            disk_io.ops.unlink(tmp, missing_ok=True)
            raise ApplyError(2, f"{name} does not match the manifest — the bundle is damaged; copy it again")
        disk_io.ops.replace(tmp, dest)

    def has(self, checksum: str) -> bool:
        return disk_io.ops.exists(self.path / checksum)

    def open(self, checksum: str):
        return disk_io.ops.open_rb(self.path / checksum)

    def export_blob(self, checksum: str):
        return self.open(checksum)


def _read_manifest_member(gen, scratch: Path):
    first = next(gen, None)
    if first is None or first.name != MANIFEST_MEMBER:
        raise ApplyError(2, "bundle is malformed: its first member isn't .mmw/manifest.jsonl")
    data = first.fh.read()
    disk_io.ops.write_bytes(scratch, data)
    return data


def _plan(mset, header, rows, src: str, scratch_dir: Path) -> tuple["SetApplyPlan", dict]:
    repos = _repo_meta(header)
    hosts: dict[str, list[str]] = {}
    for repo, meta in sorted(repos.items()):
        hosts.setdefault(_host(meta, repo), []).append(repo)
    host_of = {repo: _host(meta, repo) for repo, meta in repos.items()}
    sizes = {h: 0 for h in hosts}
    network_bytes, sized = 0, True
    if any(s is None for _p, _c, _r, s in rows):
        if src == "-":
            sized = False
        else:
            known = _manifest_and_sizes(src, scratch_dir / "sizes-manifest.jsonl")
            # Format 3's members are named by checksum, not by path.
            rows = [(p, c, r, known.get(blob_member(c) if header.format == 3 else p, 0))
                    for p, c, r, _s in rows]
    repo_sizes = {r: 0 for r in repos}
    host_checksums: dict = {}
    for _p, c, r, s in rows:
        if r is None:
            network_bytes += s or 0
        elif r in host_of:
            sizes[host_of[r]] += s or 0
            repo_sizes[r] += s or 0
        host_checksums.setdefault(host_of.get(r) if r is not None else None, {})[c] = s or 0
    owner: dict[str, str | None] = {}
    named: dict[str, str] = {}
    # The newest map last, so it wins over a root's stale one.
    for root in sorted(mset.roots if mset else [], key=lambda r: r.hosts_at()):
        named.update(root.hosts_map())
    for h in hosts:
        held = mset.owner(h) if mset else None
        owner[h] = held.info.name if held else named.get(h)
    plan = SetApplyPlan(header.network, header.created, hosts, {k: m["label"] for k, m in repos.items()},
                        owner, sizes, network_bytes, list(mset.missing) if mset else [], sized,
                        repo_sizes, host_checksums,
                        {r.info.name: r.info.location for r in (mset.roots if mset else [])})
    return plan, {"rows": rows, "host_of": host_of, "bases": {r: m.get("bases") or [] for r, m in repos.items()}}


def older_than(mset, header) -> str | None:
    """What an apply says of a bundle older than its network's newest one
    here (`RootApply.check`), before it is applied: the dry run's line and
    the review's. None: it isn't, or a root can't say."""
    if mset is None or (header.format == 3 and not header.selection):
        return None
    taken = None
    for r in mset.roots:
        try:
            made = [b["created"] for b in ops.applied_bundles(r) if b["network"] == header.network]
        except Exception:  # noqa: BLE001 — out of reach, or an older mmw: the apply itself says it then
            continue
        taken = max([*made, *([taken] if taken else [])], default=None)
    if taken is None or header.created >= taken or header.previous == taken:
        return None
    return older_line(header.network, header.created, taken)


def older_line(network: str, created: str, taken: str) -> str:
    return (f"  this bundle is older than {network}'s newest one here (made {_day_time(created)} and "
            f"{_day_time(taken)}): its points join the history; suites, nginx, settings and keys stay as the "
            "newer one has them")


def _held_now(hold, plan: "SetApplyPlan", only: set[str] | None, result) -> set[str] | None:
    """`only` without the repositories `hold` names (labels or keys): stored
    and held, as unticking them in the TUI's review does."""
    if not hold:
        return only
    ticked = set(plan.labels) if only is None else set(only)
    for ref in hold:
        key = next((k for k, label in plan.labels.items() if ref == k or ref.lower() == label.lower()), None)
        if key is None:
            raise ApplyError(1, f"--hold {ref}: the bundle has no repository {ref!r} — it has: "
                                f"{', '.join(sorted(plan.labels.values(), key=str.lower))}; nothing was applied")
        ticked.discard(key)
        result.lines.append(f"  {plan.labels[key]}  stored and held: it keeps serving what it serves")
    return ticked


def root_space(mset, plan: SetApplyPlan, key: str) -> tuple[set, int]:
    """What a root (a present root's name, or a location for a new one)
    already holds of this bundle, and its free space — over ssh for a root
    on another machine, so a screen asks it off its own thread."""
    from mmw.site import ssh
    from mmw.site.mset import root_at
    every = {c for by_cs in plan.host_checksums.values() for c in by_cs}
    root = {r.info.name: r for r in (mset.roots if mset else [])}.get(key)
    if root is None:
        root = root_at(key, note=False)
    if root is not None:
        return root.has(every), root.free_bytes()
    if ssh.parse_location(key)[0] == "ssh":
        from mmw.site.sshroot import free_at
        return set(), free_at(key)
    from mmw.site.space import real_free
    return set(), real_free(key)


def placement_needs(mset, plan: SetApplyPlan, targets: dict[str, str],
                    cache: dict | None = None, fetch: bool = True) -> dict[str, tuple[int, int]]:
    """For a placement (hostname → a root's name, or a location for a new
    one): each root's (bytes it needs, bytes free). What a root's store
    already holds doesn't count; the network's own files count in every
    root, including roots none of the hostnames go to. `cache` (kept by
    the caller across calls) holds each root's store hits and free space, so
    a screen recomputing on every keypress checks each store once. With
    `fetch` False, only what's in `cache` is used: a root not in it yet is
    left out (a screen fills it off its own thread with `root_space`)."""
    cache = {} if cache is None else cache
    present = {r.info.name: r for r in (mset.roots if mset else [])}
    by_root: dict[str, list[str]] = {name: [] for name in present}
    for h, t in targets.items():
        by_root.setdefault(t, []).append(h)
    out = {}
    for key, hs in by_root.items():
        if key not in cache:
            if not fetch:
                continue
            cache[key] = root_space(mset, plan, key)
        have, free = cache[key]
        need_cs = dict(plan.host_checksums.get(None, {}))
        for h in hs:
            need_cs.update(plan.host_checksums.get(h, {}))
        out[key] = (sum(size for c, size in need_cs.items() if c not in have), free)
    return out


def shared_filesystem_short(needs: dict[str, tuple[int, int]], locations: dict[str, str],
                            free_of=None) -> list[str]:
    """Roots on one filesystem draw on one free space: the ones whose needs
    together don't fit (each alone may). Local roots only."""
    from mmw.site import ssh
    groups: dict[int, list[str]] = {}
    for key, loc in locations.items():
        if key not in needs or ssh.parse_location(loc)[0] == "ssh":
            continue
        parent = Path(loc).expanduser()
        while not disk_io.ops.exists(parent):
            parent = parent.parent
        groups.setdefault(disk_io.ops.stat(parent).st_dev, []).append(key)
    for keys in groups.values():
        if len(keys) < 2:
            continue
        free = free_of(keys[0]) if free_of else needs[keys[0]][1]
        if sum(needs[k][0] for k in keys) > free:
            return sorted(keys)
    return []


def plan_set_apply(mset, src: str, deploy: set[str] | None = None) -> SetApplyPlan:
    """What applying `src` to `mset` (None: a first apply) would do — read
    from the bundle's manifest alone (its first member). Another network's
    bundle plans only what this mirror holds plus `deploy`."""
    import tempfile
    from mmw.core.publisher.manifest import iter_manifest_sized
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp) / "manifest.jsonl"
        gen = members_of(src)
        try:
            _read_manifest_member(gen, scratch)
        finally:
            gen.close()
        header, rows = iter_manifest_sized(scratch)
        rows = list(rows)
        older = older_than(mset, header)
        claimable: set[str] = set()
        foreign = mset is not None and bool(mset.network) and header.network != mset.network   # none yet: claimed
        if mset is not None:
            from mmw.site import identity
            same = identity.match(identity.known_from_set(mset), header, foreign=foreign)
            header, rows = identity.rekey(header, rows, same.mapping, same.rebase)
            claimable = same.adopted
        not_here: dict[str, str] = {}
        said = SetApplyResult()                    # what `_foreign` says about this bundle: the review shows it
        if foreign:
            held = {st.repo for _n, st in ops.set_status(mset)} | claimable
            not_here = {k: m["label"] for k, m in _repo_meta(header).items() if k not in held}
            header, rows, _dropped, _fm = _foreign(mset.network, held, header, rows,
                                                   set(deploy or ()), said,
                                                   deployed_before=_deployed_before(roots=mset.roots),
                                                   aliases=same.mapping,
                                                   **_served_keys(roots=mset.roots))
        plan, _ = _plan(mset, header, rows, src, Path(tmp))
    from dataclasses import replace
    return replace(plan, foreign=foreign, not_here=not_here, lines=(*([older] if older else []), *said.lines),
                   full=header.full or not header.selection, older=bool(older))


def _deployed_before(*, roots=None, db=None) -> set[str]:
    """The repositories here that are another network's (`mset.others_repos`):
    every root's `foreign_repos` of a set (`roots`), or one site database's."""
    if db is not None:
        from mmw.site.mset import others_repos
        return others_repos(db)
    return {k for root in roots or () for k in root.foreign_repos()}


def _served_keys(*, roots=None, db=None) -> dict:
    """What this mirror serves under keys/ (`served_keys`, path → checksum:
    its network files and every repository's, but not those deployed from
    another network, which are the ones being replaced) and the keys/ paths
    those deployed repositories serve now (`own_keys`) — for `_foreign`.
    A set (`roots`) reads each of its local roots; an ssh root exposes no
    served files. One site database (`db`) is read as it is."""
    from mmw.site.mset import LocalRoot, keys_served
    served: dict[str, str] = {}
    own: set[str] = set()
    ssh: list[tuple[str, str]] = []
    if db is not None:
        parts = [keys_served(db)]
    else:
        parts = []
        for root in roots or ():
            if isinstance(root, LocalRoot):
                parts.append(root.served_keys())
            else:
                ssh.append((root.info.name, root.info.location))
    for part_served, part_own in parts:
        served.update(part_served)
        own |= part_own
    return {"served_keys": served, "own_keys": own, "ssh_roots": ssh}


def _foreign(network: str, held: set[str], header, rows, deploy: set[str], result, *,
             deployed_before: set[str] = frozenset(), served_keys: dict[str, str] | None = None,
             own_keys: set[str] = frozenset(), ssh_roots: list[tuple[str, str]] = (),
             aliases: dict[str, str] | None = None) -> tuple:
    """Another network's bundle: only its repositories — the ones this
    mirror holds, plus those `deploy` names (label or key) — and, for each
    deployed one (now, or by an earlier bundle: `deployed_before`), its
    keys/{label}/ files. Its network files, settings, TLS
    and runtime stay out. (header, rows, paths dropped, foreign mirrors)."""
    from dataclasses import replace

    served_keys = served_keys or {}
    labels = {k: m["label"] for k, m in _repo_meta(header).items()}
    chosen = {d.lower() for d in deploy}
    wanted = {k for k in labels if k in held or k.lower() in chosen or labels[k].lower() in chosen}
    deployed = {k for k in wanted if k not in held}
    # Theirs to serve: the mirror's own network gives them no mirror entry and no keys.
    theirs = deployed | (wanted & set(deployed_before))
    entries = {k: _entries_of(header.settings, k, {a for a, here in (aliases or {}).items() if here == k})
               for k in theirs}
    # keys/NAME/ is named by the source's label, which needn't be the repository's name (docker, docker-download).
    key_dirs = {f"keys/{name}/": k for k in sorted(theirs)
                for name in [labels[k], *(d.get("label") for d in entries[k])] if name}
    kept, dropped, said, with_keys = [], set(), [], set()
    for p, c, r, size in rows:
        if r in wanted:
            kept.append((p, c, r, size))
        elif r is None and (owner := next(((d, k) for d, k in key_dirs.items() if p.startswith(d)), None)):
            d, owner = owner
            rest, label = p[len(d):], d.split("/")[1]
            with_keys.add(label)
            if served_keys.get(p, c) != c:              # this mirror's own key is there: never replace it
                beside = f"keys/{header.network}-{label}/{rest}"
                mine = f"  {label}: its key {rest} would replace this mirror's own at keys/{label}/"
                if header.format != 3:                  # format 2 names its members by path: no renaming
                    said.append(f"{mine} — left out (a format-2 bundle can't serve it beside; "
                                "bundle again with a newer mmw)")
                    dropped.add(p)
                    continue
                _check_paths([beside])
                if served_keys.get(beside, c) != c:     # ...and so is something at the new place
                    said.append(f"{mine} and at keys/{header.network}-{label}/ — left out")
                    dropped.add(p)
                    continue
                said.append(f"{mine} — served at {beside} instead")
                p = beside
            elif header.format == 3 and (beside := f"keys/{header.network}-{label}/{rest}") in own_keys:
                _check_paths([beside])                  # served beside it before: stays there
                p = beside
            kept.append((p, c, owner, size))           # served with the repository it verifies
        else:
            dropped.add(p)
    result.foreign = True
    result.skipped = sorted(labels[k] for k in labels if k not in wanted)
    result.lines.append(f"this bundle is for network {header.network!r} — this mirror holds {network!r}: "
                        "importing repository history; its network files (nginx, settings, TLS) are not applied")
    result.lines += said
    if with_keys:
        result.lines += [f"  keys/ on root {name} (over ssh) can't be checked for a clash here — if it serves its "
                         f"own {' or '.join(f'keys/{label}/' for label in sorted(with_keys))}, check it after this apply (mmw site status --root {loc})"
                         for name, loc in ssh_roots]
    # A delta has only what its own far side lacks: rarely all of a repository.
    whole = "" if header.full or not header.selection else f"mmw bundle -n {header.network} --full, then "
    result.lines += [f"  {lab}  not mirrored here — skipped (deploy it"
                     + (" with a full bundle" if whole else "")
                     + f": {whole}mmw site apply BUNDLE --deploy '{lab}')" for lab in result.skipped]
    foreign_mirrors = {k: found for k, found in entries.items() if found}
    header = (replace(header, points={k: v for k, v in (header.points or {}).items() if k in wanted})
              if header.format == 3 else
              replace(header, repos={k: v for k, v in (header.repos or {}).items() if k in wanted}))
    return header, kept, dropped, foreign_mirrors


def _unknown_deploys(header, deploy: set[str], result) -> None:
    """Say each --deploy name the bundle has no repository for."""
    labels = {k: m["label"] for k, m in _repo_meta(header).items()}
    known = {x.lower() for kv in labels.items() for x in kv}
    result.unknown = sorted(d for d in deploy if d.lower() not in known)
    result.lines += [f"--deploy {d}: this bundle has no such repository — it has: "
                     f"{', '.join(sorted(labels.values(), key=str.lower)) or 'none'}" for d in result.unknown]


def _repo_meta(header) -> dict[str, dict]:
    """Each repository the bundle carries → its label and bases (format 2's
    `repos`, or format 3's `points` with their count as "to")."""
    if header.format == 3:
        return {k: {"label": m["label"], "bases": m["bases"], "from": None, "to": len(m["points"]),
                    "digest": None, "points": len(m["points"]),
                    "problems": [f"{p['track'].rsplit('/', 1)[-1]} {_day(p['date'])}: {problem}"
                                 for p in m["points"] for problem in p.get("problems", [])],
                    "point_dates": sorted({((p.get("fields") or {}).get("Suite")
                                             or (p.get("fields") or {}).get("Codename")
                                             or p["track"].rsplit("/", 1)[-1] or "files", p["date"])
                                            for p in m["points"]}),
                    "to_date": max((p["date"] for p in m["points"]), default=None),
                    "changes": changes_said(m)}
                for k, m in (header.points or {}).items()}
    return header.repos or {}


def _mark_signature(db, outcome, verdict: str | None) -> str | None:
    """Mark a point a bundle brought as the sending side found its signature
    (`signatures.problem`), and the line to say. A mark an earlier bundle
    left goes once one says nothing of it; what was found here stays."""
    from mmw.core.signatures import SENT, is_bad, problem
    from mmw.site.adopt import unverified_key
    point = db.point(outcome.point) if outcome.point is not None and outcome.status != "conflict" else None
    if point is None:
        return None
    key = unverified_key(point)
    if verdict:
        db.set_meta(key, verdict + SENT)
        return problem(verdict) + ("; apt clients may refuse it" if is_bad(verdict) else "")
    if (db.get_meta(key) or "").endswith(SENT):
        db.delete_meta(key)
    return None


def changes_said(meta: dict) -> list[str]:
    """'jammy: brings 37 upgrades, 3 new packages' per suite, from what the
    connected side counted (a bundle's `changes`). An older bundle, or a
    malformed entry, says nothing."""
    from mmw.core.point_diff import brings_counts
    changes = meta.get("changes")
    if not isinstance(changes, dict):
        return []
    return [f"{suite}: {brings_counts(counts)}" for suite, counts in sorted(changes.items())
            if isinstance(suite, str) and isinstance(counts, list) and len(counts) == 4
            and all(isinstance(n, int) and n >= 0 for n in counts)]


def _check_points(header) -> None:
    """A format-3 header's points are the shape this mmw reads — said as a
    malformed bundle, never a KeyError halfway through."""
    if header.format != 3:
        return
    points = header.points
    if not isinstance(points, dict):
        raise ApplyError(2, "bundle is malformed: its points aren't a table of repositories")
    for repo, meta in points.items():
        if not (isinstance(meta, dict) and isinstance(meta.get("label"), str)
                and isinstance(meta.get("bases"), list) and all(isinstance(b, str) for b in meta["bases"])
                and isinstance(meta.get("points"), list)):
            raise ApplyError(2, f"bundle is malformed: repository {repo!r} lacks a label, bases or points")
        for pt in meta["points"]:
            if 'problems' in pt and not (isinstance(pt['problems'], list)
                                         and all(isinstance(p, str) for p in pt['problems'])):
                raise ApplyError(2, "bundle is malformed: a point's problems aren't a list of messages")
            if not (isinstance(pt, dict)
                    and all(isinstance(pt.get(k), str) for k in ("track", "ident", "date", "stamp"))
                    and isinstance(pt.get("fields") or {}, dict)):
                raise ApplyError(2, f"bundle is malformed: a point of {meta['label']!r} lacks its suite, "
                                    "identity or date")
            if not isinstance(pt.get("signature") or "", str):
                raise ApplyError(2, "bundle is malformed: a point's signature isn't what was found of it")


def _points_rows(path) -> list:
    """A format-3 manifest's rows with their point indices, read once."""
    try:
        return list(iter_manifest_points(path)[1])
    except (TypeError, ValueError, KeyError) as e:
        raise ApplyError(2, f"bundle is malformed: its manifest rows can't be read ({e})") from None


def _check_holders(header, rows5) -> None:
    """Each row's point indices name points of its own repository — whole
    numbers in range — or the bundle is malformed."""
    counts = {repo: len(meta["points"]) for repo, meta in (header.points or {}).items()}
    for p, _c, r, _s, k in rows5:
        if not k:
            continue
        n = counts.get(r)
        if n is None or not isinstance(k, (list, tuple)) or not all(
                isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n for i in k):
            raise ApplyError(2, f"bundle is malformed: {p!r} names points its repository doesn't have")


def _check_paths(paths) -> None:
    """Every path a manifest names stays inside the root — a row the bundle
    carries, or one served from the store (a delta's unchanged file, any
    format-3 row): refused before anything is written."""
    from mmw.core.served_tree import is_safe_path
    for p in paths:
        if not is_safe_path(p):
            raise ApplyError(2, f"bundle is malformed: unsafe path {p!r} — refusing it")


def _member_checksums(header, rows) -> dict[str, str]:
    """Each member a bundle may carry → its checksum: by path, or (format 3)
    by checksum-named member."""
    if header.format == 3:
        return {blob_member(c): c for _p, c, *_r in rows}
    return {p: c for p, c, *_r in rows}


def _filtered_manifest(header, rows, repos: set[str], k_of: dict | None = None) -> bytes:
    """This root's part of the manifest: its repositories and every
    network-level file (format 3: its points, each row's point indices).
    `file_count` is checked for the whole set instead."""
    from dataclasses import asdict, replace
    if header.format == 3:
        head = replace(header, points={k: v for k, v in (header.points or {}).items() if k in repos},
                       file_count=None)
    else:
        head = replace(header, repos={k: v for k, v in (header.repos or {}).items() if k in repos},
                       file_count=None)
    fields = asdict(head)
    for optional in ("format", "repos", "settings", "points", "selection", "left"):
        if fields[optional] is None:
            del fields[optional]
    out = [json.dumps(fields, sort_keys=True)]
    for p, c, r, _s in rows:
        if r is None or r in repos:
            k = (k_of or {}).get((p, c))
            out.append(json.dumps({"p": p, "c": c, **({"r": r} if r is not None else {}),
                                   **({"k": list(k)} if k else {})}))
    return ("\n".join(out) + "\n").encode()


def _root_name(location: str, taken: set[str]) -> str:
    base = Path(location.rstrip("/")).name or "root"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def apply_to_set(mset, src: str, *, place: dict[str, str] | None = None, **kw) -> "SetApplyResult":
    """`_apply_to_set`; a disk that fills is said with where."""
    import tempfile

    from mmw.site import ssh
    from mmw.site.space import full_at
    here = [r.info.path for r in (mset.roots if mset else []) if r.is_local]
    here += [Path(loc).expanduser() for loc in (place or {}).values()
             if isinstance(loc, str) and ssh.parse_location(loc)[0] == "local"]
    with full_at(*dict.fromkeys(map(str, [*here, tempfile.gettempdir()]))):
        return _apply_to_set(mset, src, place=place, **kw)


def _note(root, *, quiet: bool = True) -> None:
    """Remember a root on this machine. `quiet`: a full disk here is no
    reason to stop — it is said once the apply is through."""
    from mmw.site import recents
    try:
        recents.seen(root.info.location, root.info.set_id, root.info.name)
        recents.remember(root.info.location)
    except OSError:
        if not quiet:
            raise


def _forget(location: str) -> None:
    from mmw.site import recents
    try:
        recents.forget(location)
        recents.forget_seen(location)
    except OSError:
        pass


def _put_back(root, members: list[str], hosts: dict[str, str]) -> None:
    """A refused apply's root as it was. One that can't be reached now (often
    why it was refused) keeps the new names; it never hides the refusal."""
    try:
        root.set_identity(members=members, hosts=hosts)
    except Exception:  # noqa: BLE001 — the refusal on its way up is what to say
        pass


def _apply_to_set(mset, src: str, *, place: dict[str, str] | None = None, dry_run: bool = False,
                 forward: set[str] | None = None, forward_all: bool = False, only: set[str] | None = None,
                 progress=None, stop_event=None, say=print, apply_anyway: set[str] | None = None,
                 deploy: set[str] | None = None, hold=()) -> SetApplyResult:
    """Apply the bundle at `src` to a set of roots (`mset`; None for a first
    apply) in one pass. Each hostname goes to the root that holds it; a new
    one to `place[host]` or `place["*"]` (a root location). A hostname whose
    root isn't here is held back; the rest apply. Each root's space is
    checked before anything is written. `hold`: repositories (label or key)
    to store and hold, as leaving them out of `only` does."""
    import tempfile
    from contextlib import ExitStack

    from mmw.core.format import fmt_size
    from mmw.core.publisher.manifest import iter_manifest_sized
    from mmw.site import recents
    from mmw.site import ssh
    from mmw.site.home import init_root, new_set_id
    from mmw.site.blobs import batches
    from mmw.site.mset import MOUNT_IT, root_at
    place = dict(place or {})
    result = SetApplyResult()
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        scratch = Path(tmp) / "manifest.jsonl"
        gen = members_of(src)
        stack.callback(gen.close)
        with _truncation():
            _read_manifest_member(gen, scratch)
        header, rows = iter_manifest_sized(scratch)
        rows = list(rows)
        _check_paths(p for p, _c, _r, _s in rows)                 # before anything is written anywhere
        _check_points(header)
        if (header.format or 1) < 2:
            raise ApplyError(5, 'this bundle was made for apply.py by an older mmw — bundle again with this one '
                                '(a tree apply.py already manages converts with `mmw site adopt PATH`)')
        older = older_than(mset, header) if dry_run else None      # the apply itself says it, root by root
        k_of: dict = {}
        if header.format == 3:
            rows5 = _points_rows(scratch)
            _check_holders(header, rows5)
            k_of = {(p, c): k for p, c, _r, _s, k in rows5}
        # Every member the bundle's own manifest names, before anything is filtered
        # out for this mirror: one it doesn't name is junk, never "not mirrored here".
        named = {blob_member(c) for _p, c, _r, _s in rows} if header.format == 3 else None
        claimable: set[str] = set()
        aliases: dict[str, str] = {}                              # keys it arrives under → the ones here
        foreign = mset is not None and bool(mset.network) and header.network != mset.network   # none yet: claimed
        if mset is not None:
            from mmw.site import identity
            same = identity.match(identity.known_from_set(mset), header, foreign=foreign)
            before = rows
            header, rows = identity.rekey(header, rows, same.mapping, same.rebase)
            if k_of and rows is not before:           # a re-based row is held by the same points
                k_of = {(new[0], new[1]): k_of[(old[0], old[1])] for old, new in zip(before, rows)
                        if (old[0], old[1]) in k_of}
            claimable = same.adopted
            aliases = same.mapping
            result.lines.extend(same.lines)
        _unknown_deploys(header, set(deploy or ()), result)
        network = mset.network if foreign else header.network
        dropped: set[str] = set()
        foreign_mirrors: dict = {}
        if foreign:
            held = {st.repo for _name, st in ops.set_status(mset)} | claimable
            header, rows, dropped, foreign_mirrors = _foreign(network, held, header, rows, set(deploy or ()), result,
                                                         deployed_before=_deployed_before(roots=mset.roots if mset else ()),
                                                         aliases=aliases,
                                                         **_served_keys(roots=mset.roots if mset else ()))
        plan, extra = _plan(mset, header, rows, src, Path(tmp))
        result.created = header.created
        only = _held_now(hold, plan, only, result)
        rows, host_of = extra["rows"], extra["host_of"]

        # Where each hostname goes.
        present = {r.info.name: r for r in (mset.roots if mset else [])}
        targets: dict[str, object] = {}            # hostname → LocalRoot, or a location to make one at
        unplaced = []
        for h in plan.hosts:
            name = plan.owner[h]
            if name in present:
                targets[h] = present[name]
            elif name is not None:
                result.held_back[h] = (f"its root {name!r} isn't here — {mset.missing_hint(name, MOUNT_IT)} "
                                       "(the rest applied)")
            elif h in place or "*" in place:
                targets[h] = place.get(h, place.get("*"))
            else:
                unplaced.append(h)
        if unplaced:
            raise ApplyError(1, f"new hostname(s) with no root yet: {', '.join(sorted(unplaced))} — "
                                "choose one: --root HOST=PATH (or --root '*'=PATH)")
        locations = {loc for loc in targets.values() if isinstance(loc, str)}
        found = {loc: root_at(loc, note=False) for loc in locations}
        set_id = mset.set_id if mset else next(
            (r.info.set_id for r in found.values() if r is not None), None) or new_set_id()
        for loc, r in list(found.items()):
            if r is not None and r.info.set_id is None:
                raise ApplyError(5, f"{loc} was made before mirrors described themselves (a v1 site) — "
                                    "apply to a new folder instead")
            if r is not None and r.info.network not in (None, network):   # none yet: this bundle claims it
                raise ApplyError(5, f"{loc} holds the mirror of network {r.info.network!r}, not "
                                    f"{network!r} — pick another root")
            if r is not None and r.info.set_id != set_id:
                raise ApplyError(5, f"{loc} already holds the mirror of network {r.info.network!r} — pick another root")
            if r is not None and r.info.name in present:
                targets.update({h: present[r.info.name] for h, t in targets.items() if t == loc})

        # Space, per root, before anything is written.
        placed = {h: (t if isinstance(t, str) else t.info.name) for h, t in targets.items()}
        needs = placement_needs(mset, plan, placed) if plan.sized else {}
        if not dry_run:
            for key, (need, free) in needs.items():
                if need > free:
                    where = f"{key!r} ({present[key].info.location})" if key in present else key
                    raise ApplyError(5, f"root {where} needs {fmt_size(need)} but has {fmt_size(free)} free — "
                                        "nothing was written; free space or place its hostnames elsewhere")
            locs = {k: (present[k].info.location if k in present else k) for k in needs}
            together = shared_filesystem_short(needs, locs)
            if together:
                total = sum(needs[k][0] for k in together)
                raise ApplyError(5, f"roots {', '.join(together)} share one filesystem: together they need "
                                    f"{fmt_size(total)} but it has {fmt_size(needs[together[0]][1])} free — "
                                    "nothing was written")
        def norm(loc: str) -> str:
            return loc if ssh.parse_location(loc)[0] == "ssh" else str(Path(loc).expanduser().resolve())
        anyway = {norm(x) for x in (apply_anyway or ())}
        # Never over a mirror nobody adopted: its files are nowhere else. A dry run says so too.
        unadopted: dict[str, list[str]] = {}
        for h, t in targets.items():
            loc = t if isinstance(t, str) else t.info.location
            root = found.get(t) if isinstance(t, str) else t
            bases = [b for repo in plan.hosts.get(h, []) if root is None or root.repo_key(repo) is None
                     for b in extra["bases"].get(repo, [])]
            if not bases or norm(loc) in anyway:
                continue
            if ssh.parse_location(loc)[0] == "ssh":
                from mmw.site.sshroot import unadopted_at
                theirs = unadopted_at(loc, bases)
            else:
                from mmw.site.adopt import not_ours
                theirs = not_ours(Path(loc).expanduser(), bases)
            if theirs:
                unadopted.setdefault(loc, []).extend(theirs)
        if unadopted:
            raise UnadoptedMirror(unadopted)
        if dry_run:
            if older:
                result.lines.append(older)
            for h in plan.hosts:
                t = placed.get(h)
                if t is None:
                    continue
                n = len(plan.hosts[h])
                where = t if t in present else f"new root at {t}"
                result.lines.append(f"  {h}  ({n} repo{'s' if n != 1 else ''}, {fmt_size(plan.sizes[h])}) → {where}")
            for h, why in result.held_back.items():
                result.lines.append(f"  {h}: held back — {why}")
            result.lines += [f"  ! {m['label']}  {said}" for repo, m in sorted(_repo_meta(header).items())
                             if repo in host_of for said in m.get("problems", ())]
            for key, (need, free) in needs.items():
                result.lines.append(f"  root {key}: needs {fmt_size(need)} of {fmt_size(free)} free "
                                    f"{'✓' if need <= free else '✗'}")
            if not plan.sized:
                result.lines.append("  space not checked: this bundle's sizes aren't known until it is read "
                                    "(a tar on stdin, made before sizes were recorded)")
            return result

        # Never a new root where a root of a mirror was (an unmounted share's
        # empty mount point), nor while a root of this mirror is missing.
        new_locs = sorted({t for t in targets.values() if isinstance(t, str)})
        seen_here = {norm(k): k for k in recents.known()}
        unsure = []
        for loc in new_locs:
            if found.get(loc) is None and norm(loc) in seen_here:
                local = ssh.parse_location(loc)[0] == "local"
                if local and not disk_io.ops.exists(Path(loc).expanduser()):
                    # Gone altogether: deleted, never an unmounted share (its
                    # mount point would still be there). Start afresh.
                    recents.forget(seen_here[norm(loc)])
                    result.lines.append(f"  {loc} was a root here once and is gone — starting a new one")
                elif norm(loc) not in anyway:
                    unsure.append(loc)
        if unsure:
            raise MaybeUnmounted(unsure)
        if mset is not None and mset.missing and any(found.get(loc) is None for loc in new_locs):
            why = "; ".join(f"{n}: {mset.missing_hint(n, MOUNT_IT)}" for n in mset.missing)
            raise ApplyError(5, f"root(s) {', '.join(mset.missing)} of this mirror aren't here ({why}) — they are "
                                "needed before a new hostname starts a new root; nothing was written")

        # New roots, then every root's view of the set.
        # They are the network's once the apply commits: a refused first bundle claims nothing.
        claimed = (mset.network if mset else None) or None
        seen_before = set(recents.known())
        rollback = stack.enter_context(ExitStack())
        taken = set(present) | set(mset.missing if mset else [])
        made: dict = {}
        created = set()
        for loc in sorted({t for t in targets.values() if isinstance(t, str)}):
            r = found.get(loc)
            if r is None:
                name = _root_name(loc, taken)
                taken.add(name)
                created.add(name)
                if ssh.parse_location(loc)[0] == "ssh":
                    from mmw.site.sshroot import init_remote
                    init_remote(loc, name=name, set_id=set_id, network=claimed)
                else:
                    init_root(Path(loc).expanduser(), name=name, set_id=set_id, network=claimed)
                r = root_at(loc, note=False)
                # Remembered from here on: killed part-way, the next run (and verify --break-lock) finds
                # every root made. An apply that is refused or stopped forgets them again.
                if loc not in seen_before:
                    rollback.callback(_forget, loc)
                _note(r)
            made[loc] = r
        for h, t in list(targets.items()):
            if isinstance(t, str):
                targets[h] = made[t]
        everyone = [*present.values(), *[r for r in made.values() if r.info.name not in present]]
        # Every root here takes part: the network files (and its nginx) reach
        # each one, even one none of this bundle's hostnames go to.
        roots = {r.info.name: r for r in [*targets.values(), *everyone]}
        # The set's order stays as it was (its first root serves the
        # network's own hostnames); new roots join at the end.
        members = list(dict.fromkeys([*(mset.roots[0].info.members if mset else []),
                                      *(r.info.name for r in everyone)]))
        old_hosts = {r.info.name: r.hosts_map() for r in everyone}
        hosts_map = {h: name for mapping in old_hosts.values() for h, name in mapping.items()}
        hosts_map.update({h: t.info.name for h, t in targets.items()})
        # Rendering needs the proposed membership. Restore it after the
        # appliers release their locks if any root refuses.
        for r in everyone:
            if made:
                previous = [] if r.info.name in created else list(r.info.members)
                rollback.callback(_put_back, r, previous, old_hosts[r.info.name])
            r.set_identity(members=members, hosts=hosts_map)

        # One pass over the bundle: each member to its hostname's root. Each
        # root's lock is taken as its applier opens, in placement order; a
        # root's name is its id, so a move (name order) and this never wait
        # on each other — locks don't block, a second run is refused.
        order = list(roots)
        appliers = {}
        for name in order:
            repos = {r for h, t in targets.items() if t.info.name == name for r in plan.hosts[h]}
            extra_opts = ({"network_files": False, "foreign_mirrors": foreign_mirrors, "foreign": True}
                          if foreign else {})
            ra = stack.enter_context(roots[name].applier(forward=forward, forward_all=forward_all,
                                                         only=only, progress=progress, stop_event=stop_event,
                                                         say=say, **extra_opts))
            ra.via = roots[name]          # the root this applier writes into (its interface)
            ra.begin(_filtered_manifest(header, rows, repos, k_of))
            ra._identity_lines = []       # the set said them, once
            ra.remember_as(aliases)
            appliers[name] = ra
        cs_all = _member_checksums(header, rows)
        for ra in appliers.values():
            ra.expected = cs_all                   # one map for every root, not one each
        repo_of = {p: r for p, _c, r, _s in rows}
        cs_of = {p: c for p, c, _r, _s in rows}
        points_bundle = header.format == 3
        if points_bundle:                          # members are named by checksum
            repo_of = {blob_member(c): r for _p, c, r, _s in rows}
            cs_of = {blob_member(c): c for _p, c, _r, _s in rows}
        size_of = {c: size or 0 for _p, c, _r, size in rows}
        # Content more than one root needs (the network's own files, and
        # files hostnames in different roots share) is spooled here once and
        # handed to each — never read back from a root still receiving it.
        needs: dict[str, set[str]] = {}
        for _p, c, r, _s in rows:
            if r is None:
                needs.setdefault(c, set()).update(order)
            else:
                h = host_of.get(r)
                if h in targets and h not in result.held_back:
                    needs.setdefault(c, set()).add(targets[h].info.name)
        shared = {c for c, names in needs.items() if len(names) > 1}
        from mmw.site.mset import LocalRoot
        beside = next((r for r in roots.values() if isinstance(r, LocalRoot)), None)
        spool_dir = (beside.store().tmp / f"spool-{os.getpid()}") if beside is not None else Path(tmp) / "spool"
        stack.callback(disk_io.ops.rmtree, spool_dir, ignore_errors=True)
        spool = _Spool(spool_dir)
        started: set[str] = set()
        received = 0
        runtime_seen = False
        with _truncation():
            for m in gen:
                if stop_event is not None and stop_event.is_set():
                    raise ApplyError(5, "stopped before anything was applied — what arrived is stored; "
                                        "nothing served changed")
                repo = repo_of.get(m.name)
                h = host_of.get(repo) if repo is not None else None
                if (progress and repo is not None and repo not in started and h not in result.held_back
                        and m.kind != "link"):
                    started.add(repo)                      # named before its first file is counted
                    progress("repo", repo=repo, label=plan.labels.get(repo, repo), host=h)
                if progress:
                    progress("receive", name=m.name, bytes=m.size)
                if foreign and m.name.startswith((TLS_PREFIX, SIGNING_PREFIX, RUNTIME_PREFIX)):
                    continue                               # another network's: never applied here
                if named is not None and not m.name.startswith(".mmw/") and m.name not in named:
                    raise ApplyError(2, f"bundle is malformed: {m.name!r} is not in its manifest")
                if m.name in dropped or (points_bundle and not m.name.startswith(".mmw/")
                                          and m.name not in cs_of):
                    if not m.name.startswith(".mmw/"):
                        received += 1                      # counted, not kept: not mirrored here
                    continue
                if m.name.startswith(TLS_PREFIX):
                    data = m.fh.read()
                    for ra in appliers.values():
                        ra.tls[m.name[len(TLS_PREFIX):]] = data
                    continue
                if m.name.startswith(SIGNING_PREFIX):
                    data = m.fh.read()
                    for ra in appliers.values():
                        ra.signing[m.name[len(SIGNING_PREFIX):].removesuffix(".asc")] = data
                    continue
                if m.name.startswith(RUNTIME_PREFIX):
                    runtime_seen = True                    # said once, for the whole set
                    continue
                if m.name.startswith(".mmw/"):
                    continue
                received += 1
                c = cs_of.get(m.name)
                if m.kind == "link":
                    if repo is None:
                        for ra in appliers.values():
                            ra.links[m.name] = m.linkname
                    elif h not in result.held_back:
                        appliers[targets[h].info.name].take(m)
                    continue
                if c in shared:
                    spool.put(m.fh, c, m.name)             # held back or not: another root needs it
                if points_bundle:
                    # One member per content: every root whose rows hold it takes it.
                    takers = [appliers[n] for n in order if n in needs.get(c, ())]
                    for ra in takers:
                        ra.take(_Member(m.name, "file", spool.open(c) if c in shared else m.fh, None, m.size))
                    continue
                if repo is not None and h in result.held_back:
                    continue                               # its root isn't here
                takers = list(appliers.values()) if repo is None else [appliers[targets[h].info.name]]
                for ra in takers:
                    ra.take(_Member(m.name, "file", spool.open(c) if c in shared else m.fh, None, m.size))
        # A member may link to one that went to another root (shared content):
        # its bytes come from the spool.
        for ra in appliers.values():
            for name, target in list(ra.links.items()):
                if target in ra.got or target in ra.links:
                    continue
                c = cs_of.get(target)
                if c is None or not spool.has(c):
                    continue                               # RootApply says it is malformed
                ra.take_blob(name, c, size_of.get(c, 0), spool)
                del ra.links[name]
        if header.file_count is not None and received != header.file_count:
            raise ApplyError(5, f"bundle is truncated: expected {header.file_count} file(s), "
                                f"got {received} — copy it again")
        # A delta can omit network files already on another root.
        if len(order) > 1 and not foreign and (not points_bundle or header.selection):
            network = {c: blob_member(c) if points_bundle else p for p, c, repo, _ in rows if repo is None}
            needed = {c for c, path in network.items() if any(path not in a.got and path not in a.links
                                                             for a in appliers.values())}
            have = {n: roots[n].has(needed) for n in order} if needed else {}
            wanting = {c: [a for n, a in appliers.items() if c not in have[n] and network[c] not in a.got
                           and network[c] not in a.links] for c in needed}
            for n in order:                            # each file from the first root that has it, a root at a time
                mine = sorted(c for c in needed if wanting[c] and not spool.has(c)
                              and n == next((m for m in order if c in have[m]), None))
                with roots[n].blob_reader() as reader:
                    for batch in batches(mine):
                        reader.ask(batch)
                        for c in batch:
                            with reader.open(c) as (fh, _size):
                                spool.put(fh, c, network[c])
            for c in sorted(needed):
                if spool.has(c) and any(c in have[n] for n in order):
                    for a in wanting[c]:
                        a.take_blob(network[c], c, disk_io.ops.stat(spool.path / c).st_size, spool)
        for name in order:
            appliers[name].check()                 # every root checked before any changes
        changed = False
        result.paths = {name: str(roots[name].info.path) for name in order}
        for name in order:
            r = appliers[name].commit(others_changed=changed)
            changed = changed or bool(r.updated or r.stored_held or r.stopped) or r.network_changed
            if appliers[name].first_time:
                result.made.append(name)               # its nginx is started for the first time
            r.actions = [a for a in r.actions if not a.startswith("nginx config changed — recreate nginx on the serving host")]   # nginx_steps says it
            result.per_root[name] = r
            if len(order) > 1:
                result.lines.append(f"  [{name}]")
            result.lines += r.lines
            result.actions += [a for a in r.actions if a not in result.actions]
        rollback.pop_all()
        for h, why in result.held_back.items():
            result.lines.append(f"  {h}: held back — {why}")
        for r in everyone:
            try:
                _note(r, quiet=False)
            except OSError as e:                       # applied and served: only this machine's note of it failed
                result.lines.append(f"  applied, but this machine couldn't note where {r.info.name} is "
                                    f"({e.strerror or e}) — once it has room: mmw site open {r.info.location}")
        if runtime_seen:
            result.actions.append(RUNTIME_NOTE)
    return result
