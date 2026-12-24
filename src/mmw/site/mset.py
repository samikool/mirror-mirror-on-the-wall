"""A mirror set: every root one connected-side network's bundles were
applied into. Roots know each other by identity (set id, name), never by
path — this machine's recents say where it has seen them."""
from dataclasses import dataclass, field
from pathlib import Path

from mmw.core import disk_io
from mmw.site import recents
from mmw.site.home import RootInfo, hostnames, read_root
from mmw.site.store import Store


class NoSuchRoot(ValueError):
    """A root the set names isn't present on this machine."""


def entry_key(entry: dict) -> str | None:
    """The repository a mirror entry of a bundle's recorded settings is of;
    None for an entry this mmw can't read."""
    from mmw.core.config import MirrorConfig
    from mmw.core.repos import repository_key
    try:
        return repository_key(MirrorConfig.model_validate(entry))
    except ValueError:                    # pydantic's refusal is one, an unknown provider another
        return None


def others_repos(db) -> set[str]:
    """The repositories here that this mirror's own network doesn't bring,
    so its settings give them no mirror entry and no keys: deployed from
    another network (or adopted), or left to one by the mirror's own."""
    import json
    from mmw.core.repos import repository_identity
    foreign = set(json.loads(db.get_meta("foreign_mirrors") or "{}"))
    settings = db.get_meta("settings")
    if not settings:
        return foreign
    own = {key for d in json.loads(settings).get("mirrors", []) if (key := entry_key(d)) is not None}
    # The mirror's own may name one by another scheme, or an address it was matched by.
    own_ids = {repository_identity(k) for k in own}
    own |= {st.repo for st in db.repo_states()
            if own_ids & {repository_identity(k) for k in (st.repo, *st.aliases)}}
    here = {st.repo for st in db.repo_states() if not db.get_meta(f"local-repo:{st.repo}")}
    return (foreign | here) - own


def keys_served(db) -> tuple[dict[str, str], set[str]]:
    """(path → checksum of what a site serves under keys/: its network files
    and the repositories not deployed from another network; the keys/ paths
    those deployed repositories serve now)."""
    deployed = others_repos(db)
    served = {p: c for p, c in db.network_files().items() if p.startswith("keys/")}
    own: set[str] = set()
    for st in db.repo_states():
        if st.serving is None:
            continue
        keys = {p: c for p, c in db.served_files(st.serving.id, db.repo_overlay(st.repo)).items()
                if p.startswith("keys/")}
        if st.repo in deployed:
            own.update(keys)
        else:
            served.update(keys)
    return served, own


class LocalRoot:
    """A root on a filesystem this machine mounts — the local kind of root
    (an `SshRoot` is reached over ssh)."""

    is_local = True              # what touches this machine's own files (adoption, certificates) needs it

    def __init__(self, info: RootInfo):
        self.info = info

    @property
    def home(self) -> Path:
        return self.info.home

    def hostnames(self) -> set[str]:
        if getattr(self, "_hostnames", None) is None:
            self._hostnames = hostnames(self.home)       # read once per set opened
        return self._hostnames

    def free_bytes(self) -> int:
        from mmw.site.space import real_free
        return real_free(self.info.path)

    def store(self) -> Store:
        return Store(self.info.path)

    # ── the root interface (an ssh root answers the same calls remotely) ─────

    def status(self) -> list:
        from mmw.site.ops import status
        return status(self.home)

    def converted_notice(self):
        from mmw.site.ops import converted_notice
        return converted_notice(self.home)

    def conversion_backups(self):
        from mmw.site.ops import conversion_backups
        return conversion_backups(self.home)

    def newest(self, repo: str) -> int | None:
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            v = db.versions(repo)
            return v[0].number if v else None

    def repo_key(self, ref: str) -> str | None:
        """The key of repository `ref` here (key or label), or None — never a
        move's copy that was cut short."""
        from mmw.site.db import SiteDB
        from mmw.site.ops import resolve_repo
        with SiteDB(self.home) as db:
            try:
                key = resolve_repo(db, ref)
            except LookupError:
                return None
            return None if db.get_meta(f"moving_in:{key}") else key

    def labels(self) -> list[str]:
        return [s.label for s in self.status()]

    def arch(self) -> str:
        from mmw.site.update import machine_arch
        return machine_arch()

    def has(self, checksums: set[str]) -> set[str]:
        store = self.store()
        return {c for c in checksums if store.has(c)}

    def hosts_map(self) -> dict[str, str]:
        from mmw.site.home import load_site
        return dict(load_site(self.home).hosts)

    def hosts_at(self) -> str:
        from mmw.site.home import load_site
        return load_site(self.home).hosts_at

    def served_keys(self) -> tuple[dict[str, str], set[str]]:
        """What this root serves under keys/ (see `keys_served`)."""
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            return keys_served(db)

    def foreign_repos(self) -> set[str]:
        """The repositories here that are another network's (`others_repos`). Like every
        read of a root (`status`, `served_keys`, `newest`) it takes no lock:
        a write holds it to change the files, a read only needs one
        consistent database snapshot, which SQLite gives (and taking the
        lock here would stall a plan behind a running apply)."""
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            return others_repos(db)

    def set_identity(self, *, members: list[str] | None = None, hosts: dict[str, str] | None = None) -> bool:
        import time

        from mmw.site.home import load_site, save_settings
        from mmw.site.lock import SiteLock
        with SiteLock(self.home):                       # every write to a root under its lock
            s = load_site(self.home)
            update = {k: v for k, v in (("members", members), ("hosts", hosts)) if v is not None}
            if hosts is not None:
                update["hosts_at"] = f"{time.time():.6f}"
            save_settings(self.home, s.model_copy(update=update))
        self._hostnames = None
        if members is not None:                         # as it says of itself from now on
            from dataclasses import replace
            self.info = replace(self.info, members=tuple(members))
        return True

    def keep_setting(self) -> "int | str":
        from mmw.site.home import load_site
        return load_site(self.home).keep

    def history(self, key: str):
        from mmw.site import ops
        return ops.history(self.home, key)

    def deleted(self, key: str) -> list[str]:
        from mmw.site import ops
        return ops.deleted_stamps(self.home, key)

    def diff(self, key: str, a: str, b: str | None = None, track: str | None = None) -> list:
        from mmw.site import ops
        return ops.diff(self.home, key, a, b, track)

    def package_history(self, key: str, name: str) -> list:
        from mmw.site import ops
        return ops.package_history(self.home, key, name)

    def merge_plan(self, older: str, newer: str):
        from mmw.site.merge import plan
        return plan(self.home, older, newer)

    def merge(self, older: str, newer: str, *, confirmed: bool = False) -> list[str]:
        from mmw.site.merge import merge_site_repositories
        return merge_site_repositories(self.home, older, newer, confirmed=confirmed).lines

    def abandon_merge(self, older: str, newer: str, *, dry_run: bool = False) -> list[str]:
        from mmw.site.merge import abandon
        return abandon(self.home, older, newer, dry_run=dry_run)

    def merge_notes(self, *, take: bool = False) -> list[tuple[str | None, str]]:
        from mmw.site import ops
        return ops.merge_notes(self.home, take=take)

    def merge_finishing(self) -> dict:
        from mmw.site import ops
        return ops.merge_finishing(self.home)

    def narrowing(self, key: str) -> list[str]:
        """Each suite of `key` serving fewer slices than an older point held."""
        from mmw.site import ops
        return ops.narrowing(self.home, key)

    def serve_preview(self, key: str, when: str, track: str | None = None):
        from mmw.site import ops
        return ops.serve_preview(self.home, key, when, track)

    def serve(self, key: str, when: str, track: str | None = None, progress=None):
        from mmw.site import ops
        return ops.serve(self.home, key, when, track, progress=progress)

    def forward(self, key: str | None, progress=None) -> list[str]:
        from mmw.site import ops
        return ops.forward(self.home, key, progress)

    def hold(self, key: str) -> str:
        from mmw.site import ops
        return ops.hold(self.home, key)

    def delete(self, key: str, when: str, track: str | None = None, force: bool = False, progress=None) -> int:
        from mmw.site import ops
        return ops.delete_point(self.home, key, when, track, force, progress)

    def label(self, key: str, when: str, name: str | None, track: str | None = None) -> list[str]:
        from mmw.site import ops
        return ops.label_point(self.home, key, when, name, track)

    def space(self):
        from mmw.site import ops
        return ops.space(self.home)

    def verify_points(self):
        from mmw.site import ops
        return ops.verify_points(self.home)

    def verify(self, repair: bool = False):
        from mmw.site import ops
        return ops.repair(self.home) if repair else ops.verify(self.home)

    def keep(self, keep) -> None:
        from mmw.site import ops
        ops.keep_here(self.home, keep)

    def site_settings(self):
        from mmw.site.home import load_site
        return load_site(self.home)

    def set_options(self, *, keep=None, auto_clean: bool | None = None, dated: bool | None = None,
                    lag: str | None = None) -> None:
        from mmw.site import ops
        ops.keep_here(self.home, keep, auto_clean, dated, lag)

    def lag_setting(self) -> str | None:
        from mmw.site.home import load_site
        return load_site(self.home).lag

    def clean_plan(self):
        from mmw.site import ops
        return ops.clean_plan_here(self.home)

    def clean(self, points=None, progress=None) -> int:
        from mmw.site import ops
        return ops.clean(self.home, points, progress)

    def served_dates(self, repos: list[str]) -> dict[str, str]:
        from mmw.site.apply import served_upstream_dates
        return served_upstream_dates(self.home, repos)

    def keep_costs(self) -> dict:
        from mmw.site import ops
        return ops.keep_costs_here(self.home)

    def set_track_keep(self, repo: str, track: str, keep) -> None:
        from mmw.site import ops
        ops.set_track_keep(self.home, repo, track, keep)

    def set_track_lag(self, repo: str, track: str, lag) -> None:
        from mmw.site import ops
        ops.set_track_lag(self.home, repo, track, lag)

    def dated_expired(self) -> list[tuple[str, str]]:
        from mmw.site.dated import expired
        from mmw.site.db import SiteDB
        from mmw.site.ops import _roots
        with SiteDB(self.home) as db:
            return expired(db, _roots(self.home))

    def dated_urls(self) -> list[tuple[str, str]]:
        from mmw.site.dated import urls
        from mmw.site.db import SiteDB
        from mmw.site.ops import _roots
        with SiteDB(self.home) as db:
            return urls(db, _roots(self.home))

    def lock_holder(self) -> tuple[str, str] | None:
        """Who holds this root's lock, and what is known of that run (`lock.lock_holder`)."""
        from mmw.site.lock import lock_holder
        return lock_holder(self.home)

    def break_lock(self) -> bool:
        from mmw.site.lock import break_lock
        return break_lock(self.home)

    def applier(self, **opts):
        from mmw.site.apply import RootApply
        return RootApply(self.home, **opts)

    def export_blob(self, checksum: str):
        return disk_io.ops.open_rb(self.store().path(checksum))

    def export_plan(self, target: str, repos: list[str] | None, mode: str, since: str | None) -> dict:
        """The plan as one document: what an older mmw asks this one for."""
        from mmw.site.export import root_export_plan
        return root_export_plan(self.home, target, repos=repos, mode=mode, since=since)

    def export_plan_parts(self, target: str, repos: list[str] | None, mode: str, since: str | None):
        """The plan in pieces, a repository at a time (`iter_root_export_plan`)."""
        from mmw.site.export import iter_root_export_plan
        return iter_root_export_plan(self.home, target, repos=repos, mode=mode, since=since)

    def export_targets(self) -> list[str]:
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            return db.export_targets()

    def forget_export(self, target: str, stamp: str) -> None:
        from mmw.site.db import SiteDB
        from mmw.site.lock import SiteLock
        with SiteLock(self.home), SiteDB(self.home) as db:
            db.forget_export(target, stamp)

    def record_export(self, target: str, sent: list, stamp: str) -> None:
        from mmw.site.db import SiteDB
        from mmw.site.lock import SiteLock
        with SiteLock(self.home), SiteDB(self.home) as db:
            db.record_export(target, [tuple(x) for x in sent], stamp)

    def import_blob(self, fh, checksum: str) -> None:
        self.store().add_stream(fh, expect=checksum)

    def blob_reader(self):
        """Many files out of this root (`mmw.site.blobs`)."""
        from mmw.site.blobs import LocalReader
        return LocalReader(self)

    def blob_writer(self):
        from mmw.site.blobs import LocalWriter
        return LocalWriter(self)

    def extra_hosts(self) -> list[str]:
        """The hostnames the network serves that no repository here is of
        (changelogs.ubuntu.com), as `site.nginx` reads them."""
        import json
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            settings = json.loads(db.get_meta("settings") or "{}")
        return sorted({*settings.get("upstream_hosts", ()), *settings.get("extra_hosts", ())})

    def move_out_info(self, key: str) -> dict:
        from mmw.site import ops
        return ops.move_out_info(self.home, key)

    def move_in(self, key: str, info: dict) -> tuple[bool, list[str], bool]:
        from mmw.site import ops
        return ops.move_in(self.home, key, info)

    def move_out_finish(self, key: str, to: str, info: dict) -> bool:
        from mmw.site import ops
        return ops.move_out_finish(self.home, key, to, info)

    def set_moving_in(self, key: str, src: str) -> None:
        from mmw.site import ops
        ops.set_moving_in(self.home, key, src)

    def tidy(self, progress=None) -> list[str]:
        from mmw.site import ops
        return ops.tidy_here(self.home, progress=progress)

    def details(self) -> dict:
        from mmw.site import ops
        return ops.root_details(self.home)

    def tls_notes(self) -> list[str]:
        from mmw.site.certs import tls_notes
        return tls_notes(self.home)

    def serving(self):
        from mmw.site.ops import serving_here
        return serving_here(self.info.name, self.info.location, self.info.path, self.home,
                            list(self.hostnames()))

    # ── local packages and keys (a root on this machine only) ────────────────

    def layer_details(self, repo: str) -> dict:
        """How the repository's site layer stands: `local` (its signing, when
        it has one) and `layer_hold` (why it is held, if it is)."""
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            layer, overlay = db.layer(repo), db.repo_overlay(repo)
            local = (f"{layer.signing}" + (f" · key {layer.key}" if layer.key else "")
                     if layer and (overlay or layer.signing != "upstream") else "")
            return {"local": local, "layer_hold": db.get_meta(f"hold:{repo}") or ""}

    # ── adoption: the trees are on this machine, so only a local root adopts ──

    def adopt_tree(self, tree, check, **kw):
        from mmw.site.adopt import adopt_tree
        return adopt_tree(self.home, tree, check, **kw)

    def adopt_apply_tree(self, tree, **kw):
        from mmw.site.adopt import adopt_apply_tree
        return adopt_apply_tree(tree, home=self.home, **kw)

    def adopt_provider_tree(self, tree, **kw):
        from mmw.site.provider_tree import adopt_provider_tree
        return adopt_provider_tree(self.home, tree, **kw)

    def adoption_match(self, tree, repo_key: str | None = None) -> tuple[str, str, str] | None:
        """(repository, label, base) this tree's suite joins here, if any."""
        from mmw.site.adopt import matching_repo
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            match = (repo_key, db.repo_state(repo_key).bases[0]) if repo_key else matching_repo(db, tree)
            return None if match is None else (match[0], db.repo_state(match[0]).label, match[1])

    def network_keys(self) -> list[bytes]:
        from mmw.site.adopt import network_keys
        return network_keys(self.home)

    def check_signatures(self, key: bytes | None = None) -> list[tuple[str, str, str]] | None:
        """`adopt.recheck_signatures` with upstream's public `key`, else the
        keys this root serves. None: there is no key to check with."""
        import tempfile
        from mmw.site.adopt import keyring_from, recheck_signatures
        keys = [key] if key is not None else self.network_keys()
        if not keys:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            return recheck_signatures(self.home, keyring_from(keys, Path(tmp) / "k.gpg"))

    def originals(self):
        from mmw.site.adopt import originals
        return originals(self.home)

    def original(self, path):
        from mmw.site.adopt import original
        return original(self.home, path)

    def remove_original(self, path, other_roots=()):
        from mmw.site.adopt import remove_original
        return remove_original(self.home, path, other_roots)

    def combine(self, repo: str, track: str | None = None, whens=(), key: str | None = None, progress=None, **more):
        """`mmw.site.combine.change`: start keeping it combined, edit that, again, stop."""
        from mmw.site.combine import change
        return change(self.home, repo, track=track, days=whens, key=key, progress=progress, **more)

    def recipes(self, repo: str | None = None) -> list[dict]:
        """What is kept combined here (`mmw.site.combine.recipes`)."""
        from mmw.site.combine import recipes
        return recipes(self.home, repo)

    def point_rows(self, repo: str) -> dict[int, dict]:
        from mmw.site import ops
        return ops.point_rows(self.home, repo)

    def point_notes(self, repo: str) -> dict[int, str]:
        from mmw.site.combine import notes
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            return notes(db, repo)

    def marks(self, repo: str) -> list[str]:
        from mmw.site.ops import marks
        return marks(self.home, repo)

    def packages_target(self) -> tuple[Path, Store]:
        """(home, store) for the local-packages page."""
        return self.home, self.store()

    def keyring_root(self) -> Path:
        return self.home

    def key_users(self, name: str) -> list[str]:
        from mmw.site.db import SiteDB
        with SiteDB(self.home) as db:
            return [s.label for s in db.repo_states()
                    if (lay := db.layer(s.repo)) is not None and lay.key == name]

    def sign(self, *, password: bytes | None, days: int, force: bool):
        from mmw.site.certs import sign_roots
        return sign_roots(self.home, password=password, days=days, force=force)

    def __repr__(self) -> str:
        return f"LocalRoot({self.info.name!r} at {self.info.location!r})"


@dataclass
class MirrorSet:
    set_id: str
    network: str
    roots: list
    missing: list[str] = field(default_factory=list)
    missing_reason: dict[str, str] = field(default_factory=dict)

    def root_named(self, name: str) -> LocalRoot:
        for r in self.roots:
            if r.info.name == name:
                return r
        if name in self.missing:
            raise NoSuchRoot(f"the root {name!r} isn't here — {self.missing_hint(name, MOUNT_IT)}")
        raise NoSuchRoot(f"no root {name!r} — this mirror has: {', '.join(self.names())} — mmw site roots")

    def names(self) -> list[str]:
        return [r.info.name for r in self.roots] + list(self.missing)

    def missing_hint(self, name: str, open_how: str) -> str:
        """Why the missing root `name` isn't here — or, when all that's known
        is that it isn't open, `open_how` (the CLI's or the TUI's way to)."""
        why = self.missing_reason.get(name, "")
        return why if why and why != NOT_OPENED else open_how

    def left_out(self) -> list[str]:
        """What a command over the whole mirror didn't reach: a line each."""
        return [f"root {name} is left out — {self.missing_hint(name, MOUNT_IT)}" for name in self.missing]

    def owner(self, host: str) -> LocalRoot | None:
        for r in self.roots:
            if host in r.hostnames():
                return r
        return None

    def root_for_repo(self, ref: str) -> tuple["LocalRoot", str]:
        """The root holding repository `ref` (key, or label in any case), and its key."""
        have = []
        for r in self.roots:
            key = r.repo_key(ref)
            if key is not None:
                return r, key
            have += r.labels()
        if ref.lower() in (h.lower() for h in have):
            raise KeyError(f"{ref} is part-way through a move — let it finish, or if that run is gone: "
                           "mmw site verify --break-lock, then run the move again")
        gone = "; ".join(f"or it is in root {n}, which isn't here ({self.missing_hint(n, MOUNT_IT)})"
                         for n in self.missing)
        raise KeyError(f"no repository {ref!r} — this mirror has: {', '.join(sorted(have, key=str.lower))} — "
                       f"mmw site status{f'; {gone}' if gone else ''}")


def root_at(location: str, *, note: bool = True):
    """The root at `location` — a local folder or `[user@]host:/path` — or
    None when there is no mirror there. An ssh host mmw can't use raises
    `ssh.SshError` (in fixed words)."""
    from mmw.site import ssh
    kind, _host, _path = ssh.parse_location(location)
    if kind == "ssh":
        from mmw.site.sshroot import SshRoot, remote_info
        info = remote_info(location)
        if info is None:
            return None
        if note:
            recents.seen(location, info["set_id"], info["name"])
        return SshRoot(location, info)
    info = read_root(location)
    if info is None:
        return None
    if note and info.set_id is not None:
        recents.seen(location, info.set_id, info.name)
    return LocalRoot(info)


def network_name(network: str | None) -> str:
    """A network to name to the user: a mirror made by adopting has none
    until its first bundle claims it."""
    return network or "no network yet"


class NoMirror(LookupError):
    """This machine has opened no mirror yet."""


class MirrorGone(LookupError):
    """This machine has opened a mirror, and none of its roots can be reached
    now — never the same as having none: a second one isn't what is wanted.
    `shut`: location → why; `far`: those of them on another machine."""

    def __init__(self, shut: dict[str, str]):
        from mmw.site import ssh
        self.shut = shut
        self.far = {loc: why for loc, why in shut.items() if ssh.parse_location(loc)[0] == "ssh"}
        super().__init__("\n".join(f"{loc}: {why}. Then: mmw site open {loc}" for loc, why in shut.items()))

    def rootless(self) -> "MirrorSet | None":
        """The mirror its roots on other machines were, with none of them here;
        None: only folders here are gone, or it isn't known which it was."""
        seen = {loc: recents.last_seen(loc) for loc in self.far}
        sets = {s["set_id"] for s in seen.values() if s}
        if len(sets) != 1:
            return None
        why = {s["name"]: self.far[loc] for loc, s in seen.items() if s}
        return MirrorSet(sets.pop(), "", [], sorted(why), why)


class SeveralMirrors(ValueError):
    """This machine has opened more than one mirror, and none was named.
    `mirrors`: (set id, network, its roots' locations here), the most recent first."""

    def __init__(self, mirrors: "list[tuple[str, str, list[str]]]"):
        self.mirrors = mirrors
        super().__init__("this machine has opened more than one mirror — name one with --root: " + "; ".join(
            f"{network or None} ({', '.join(where)})" for _id, network, where in mirrors))


def mirrors_here() -> "list[tuple[str, str, list[str]]]":
    """**Blocking.** Every mirror this machine has opened that is here now,
    as `SeveralMirrors.mirrors`."""
    return _mirrors(_scan(recents.known())[0])


def _mirrors(groups) -> "list[tuple[str, str, list[str]]]":
    return [(sid, roots[0].info.network or "", [r.info.location for r in roots]) for sid, roots in groups.items()]


NOT_OPENED = "not opened on this machine"
MOUNT_IT = "mount it, then: mmw site open PATH"      # for a root missing for no reason known here


def _scan(locations: list[str]):
    """Each location's root, by set: (groups, v1 locations, unreachable —
    set id → root name → why, shut — location → why nothing opens there)."""
    from mmw.site import ssh
    groups: dict[str, list] = {}
    seen: set[tuple[str | None, str]] = set()
    v1: list[str] = []
    unreachable: dict[str, dict[str, str]] = {}
    shut: dict[str, str] = {}
    for loc in locations:
        try:
            root = root_at(loc)
        except (ssh.SshError, ssh.RemoteMmw) as e:
            last = recents.last_seen(loc)
            if last:
                unreachable.setdefault(last["set_id"], {})[last["name"]] = str(e)
            shut[loc] = str(e)
            continue
        if root is None:
            shut[loc] = "no mirror there now — if it is a disk or a share, mount it"
            continue
        if root.info.set_id is None:
            v1.append(loc)
            continue
        info = root.info
        if (info.set_id, info.name) in seen:
            continue                                    # the same root by another path
        seen.add((info.set_id, info.name))
        groups.setdefault(info.set_id, []).append(root)
    return groups, v1, unreachable, shut


def open_set(locations: list[str] | None = None, set_id: str | None = None) -> MirrorSet:
    """The set the given (default: recent) locations hold. More than one set
    and no `set_id` is an error that names them. An ssh root that can't be
    reached is missing, with why."""
    return _open(*_scan(recents.known() if locations is None else locations), set_id)


def _open(groups, v1, unreachable, shut, set_id: str | None) -> MirrorSet:
    """`open_set`, from what `_scan` found."""
    if set_id is not None:
        groups = {k: v for k, v in groups.items() if k == set_id}
    if not groups and v1:
        raise LookupError(f"{v1[0]} was made before mirrors described themselves (a v1 site) — start it again: "
                          "mmw site apply BUNDLE --root '*'=NEWPATH")
    if not groups:
        if shut:                                        # opened before, and none of them opens now
            raise MirrorGone(shut)
        raise NoMirror("no mirror opened on this machine yet — mmw site open ROOT, apply a bundle, "
                       "or make a mirror folder you have one: mmw site adopt PATH")
    if len(groups) > 1:
        raise SeveralMirrors(_mirrors(groups))
    (sid, roots), = groups.items()
    members: list[str] = []
    for r in roots:
        members += [m for m in r.info.members if m not in members]
    present = {r.info.name for r in roots}
    missing = [m for m in members if m not in present]
    reasons = {m: unreachable.get(sid, {}).get(m, NOT_OPENED) for m in missing}
    return MirrorSet(sid, roots[0].info.network or "", roots, missing, reasons)


def reread(mset: MirrorSet) -> MirrorSet:
    """`mset` read again: an apply, an added root or a move changes it on
    disk. With none of its roots reachable now (a drive unplugged, an ssh
    host down), the same mirror with no roots, each missing and why — the
    TUI keeps it open, and says so, until one is back."""
    found = _scan(recents.known())                 # once: a dead ssh host costs a timeout each time
    try:
        return _open(*found, mset.set_id)
    except (NoMirror, MirrorGone):
        pass
    why = found[2].get(mset.set_id, {})
    names = mset.names()
    return MirrorSet(mset.set_id, mset.network, [], names,
                     {n: why.get(n) or mset.missing_reason.get(n) or NOT_OPENED for n in names})
