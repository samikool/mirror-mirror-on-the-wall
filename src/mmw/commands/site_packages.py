"""`mmw site packages` — local debs, wheels and sdists a site adds to a
repository it serves (wheels and sdists: its PyPI mirror)."""
import sys
from pathlib import Path

import typer

from mmw.commands.common import eprint


def _local(root: Path | None, repo_ref: str | None = None):
    """(home, store, repo key or None) of the local root holding `repo_ref`."""
    from mmw.commands.site import _set
    from mmw.site.mset import LocalRoot
    mset = _set(root)
    if repo_ref is not None:
        r, key = mset.root_for_repo(repo_ref)
        if not isinstance(r, LocalRoot):
            raise FileNotFoundError(f"{repo_ref} is on a root reached over ssh — run this on that host")
        return r.home, r.store(), key
    from mmw.commands.signing_key import _the_local_root
    local = _the_local_root(mset, root)
    if local is None:
        raise FileNotFoundError("no root of this mirror is on this machine — run it where one is")
    return local.home, local.store(), None


def _run(act) -> int:
    from mmw.core.layers import PackagesError
    from mmw.core.signing import SigningError
    from mmw.site.lock import LockHeld
    try:
        return act() or 0
    except PackagesError as e:
        eprint(str(e))
        return 2 if e.usage else 1
    except (SigningError, LockHeld, ValueError, LookupError, OSError) as e:
        from mmw.site.db import error_words
        eprint(error_words(e))
        return 1


def _relayer(home, key) -> None:
    from mmw.site.ops import relayer
    result = relayer(home, key)
    if result.held:
        eprint(f"held: {result.held}")
    for w in result.warnings:
        eprint(w)
    typer.echo(f"serving with local packages ({result.placed} placed, {result.removed} removed)"
               if not result.held else "still serving what it was")


def _ask(clash) -> str:
    what = ("the same version as upstream's, with different contents" if clash.kind == "same-version"
            else f"older than upstream's {clash.upstream_version}")
    while True:
        a = input(f"{clash.filename}: {clash.package} {clash.version} is {what}. "
                  "[k]eep mine / [d]rop mine / [c]ancel? ").strip().lower()[:1]
        if a in ("k", "d", "c"):
            return {"k": "keep", "d": "drop", "c": "cancel"}[a]


def _kinds(paths) -> set[str]:
    """"deb" and/or "dist" — what kinds of package `paths` hold."""
    from mmw.core import disk_io
    from mmw.site.pypi_layer import is_dist
    kinds = set()
    for p in map(Path, paths):
        files = ([f for f in disk_io.ops.rglob(p, "*") if disk_io.ops.is_file(f)]
                 if disk_io.ops.is_dir(p) else [p])
        for f in files:
            if f.name.endswith(".deb"):
                kinds.add("deb")
            elif is_dist(f.name):
                kinds.add("dist")
    return kinds


def _home_for_pypi(root):
    """The home of the root serving PyPI, else of this machine's root (the
    drop then creates the PyPI mirror there)."""
    try:
        return _local(root, "pypi")[0]
    except KeyError:
        return _local(root)[0]


def make_pypi_mirror(at: Path, paths, *, anyway: bool = False) -> list[str]:
    """A new mirror at `at` (a new or empty folder) from a wheelhouse alone:
    no bundle, no network — the first bundle applied here claims it. Lines to
    tell, ending with what makes it reachable. The CLI's and the TUI's door.
    `anyway`: `at` held a mirror once and is empty now — not an unmounted share."""
    from mmw.commands.site import _make_mirror
    from mmw.core import disk_io
    from mmw.core.layers import PackagesError
    from mmw.site import recents
    from mmw.site.apply import MaybeUnmounted
    from mmw.site.home import could_become_root
    from mmw.site.apply import start_nginx
    from mmw.site.pypi_layer import add_pypi_packages, collect_dists
    from mmw.site.space import full_at
    at = Path(at).expanduser().resolve()
    dists, skipped = collect_dists(paths)
    if not dists:                              # said before a mirror is made for nothing
        raise PackagesError("\n".join([*skipped, "nothing added — no wheels or sdists among those paths"]))
    if not could_become_root(at):
        raise ValueError(f"{at} isn't empty and holds no mirror — pick an empty folder, or a new one; "
                         f"a mirror another tool keeps there: mmw site adopt {at}")
    known = {str(Path(k).expanduser().resolve()) for k in recents.known() if ":" not in k.split("/", 1)[0]}
    if disk_io.ops.exists(at) and str(at) in known and not anyway:
        raise MaybeUnmounted([str(at)])
    with full_at(at):
        root = _make_mirror(at)
        lines = [f"made a new mirror at {at} (no network yet: the first bundle applied here claims it)",
                 *add_pypi_packages(root.home, paths)]
    return [*lines,
            "clients see only these packages: one they depend on that isn't here is not found",
            "pip and uv want HTTPS: mmw site ca make --out DIR (or ca load), then mmw site certs",
            "then start nginx — it needs the nginx:latest image on that machine; with no network there, "
            "docker save it elsewhere and docker load it:", *(f"  {cmd}" for cmd in start_nginx(at))]


def _new_pypi_at(root: Path | None) -> Path | None:
    """Where a wheelhouse makes the machine's first mirror (`--root`), or
    None: it goes into the mirror there is."""
    from mmw.site.mset import NoMirror, open_set, root_at
    from mmw.site.ssh import parse_location
    if root is not None:
        return Path(root) if parse_location(str(root))[0] == "local" and root_at(str(root)) is None else None
    try:
        open_set()
    except NoMirror as e:
        raise ValueError("no mirror on this machine yet — say where to make one, an empty folder: "
                         "mmw site packages add … --root PATH; to use a mirror elsewhere: mmw site open PATH") from e
    return None


def add_pypi(paths, *, root, yes: bool = False) -> int:
    from mmw.site.apply import MaybeUnmounted
    from mmw.site.pypi_layer import add_pypi_packages

    def act():
        at = _new_pypi_at(root)
        if at is None:
            lines = add_pypi_packages(_home_for_pypi(root), paths)
        else:
            try:
                lines = make_pypi_mirror(at, paths, anyway=yes)
            except MaybeUnmounted as e:
                eprint(f"{e} — pass --yes to make a new mirror there")
                return e.code
        for line in lines:
            typer.echo(line)
    return _run(act)


def add(paths, *, repo, suite, component, resign, unsigned, on_clash, root, yes: bool = False) -> int:
    from mmw.site.db import SiteDB
    from mmw.site.layers import add_site_packages, check_addable, check_site_clashes

    if repo is None:
        if any(str(p).lower().endswith(".vsix") for p in paths):
            from mmw.site.layers import NO_EXTENSIONS
            eprint(NO_EXTENSIONS)
            return 1
        kinds = _kinds(paths)
        if kinds == {"dist"}:
            repo = "pypi"
        else:
            eprint("pass --repo: debs and wheels go to different repositories" if kinds == {"deb", "dist"}
                   else "pass --repo: the repository these packages go into")
            return 2
    if repo.lower() == "pypi":
        return add_pypi(paths, root=root, yes=yes)

    def act():
        if resign and unsigned:
            eprint("--resign and --unsigned are one choice — pass one")
            return 2
        home, store, key = _local(root, repo)
        signing = "resign" if resign else "unsigned" if unsigned else None
        with SiteDB(home) as db:
            check_addable(db, key, paths)
            layer = db.layer(key)
            if signing is None and (layer is None or layer.signing == "upstream"):
                from mmw.core.layers import PackagesError, needs_signing
                raise PackagesError(needs_signing(db.repo_state(key).label), usage=True)   # before any question
            _s, _c, clashes = check_site_clashes(home, db, store, key, paths, suite, component)
            decisions = {c.filename: (on_clash or (_ask(c) if sys.stdin.isatty() else "keep")) for c in clashes}
            for line in add_site_packages(home, db, store, key, paths, suite=suite, component=component,
                                          signing=signing, key=resign, decisions=decisions):
                typer.echo(line)
        _relayer(home, key)
    return _run(act)


def list_(root) -> int:
    from mmw.site.db import SiteDB
    from mmw.site.layers import list_site_packages

    def act():
        home, _store, _ = _local(root)
        with SiteDB(home) as db:
            rows = list_site_packages(home, db)
        if not rows:
            typer.echo("No local packages.")
        for label, location, name, _repo in rows:
            typer.echo(f"{label}  {location}  {name}" if location else f"{label}  {name}")
    return _run(act)


def remove(filename, *, repo, root, location=None) -> int:
    from mmw.site.layers import remove_site_package

    def act():
        home, _store, key = _local(root, repo)
        for p in remove_site_package(home, key, filename, location=location):
            typer.echo(f"removed {p}")
        _relayer(home, key)
    return _run(act)


def signing(repo, *, resign, unsigned, upstream, contents, drop_valid_until, root) -> int:
    from mmw.site.db import SiteDB
    from mmw.site.layers import set_site_signing

    def act():
        if sum(bool(x) for x in (resign, unsigned, upstream)) > 1:
            eprint("--resign, --unsigned and --upstream are one choice — pass one")
            return 2
        home, _store, key = _local(root, repo)
        mode = "resign" if resign else "unsigned" if unsigned else "upstream" if upstream else None
        with SiteDB(home) as db:
            set_site_signing(home, db, key, signing=mode, key=resign, contents=contents,
                             drop_valid_until=drop_valid_until)
        if mode == "unsigned":
            eprint("Unsigned is unsafe: clients need [trusted=yes] for this repository.")
        _relayer(home, key)
    return _run(act)


def sources_file(repo, fmt, root) -> int:
    from mmw.site.db import SiteDB
    from mmw.site.layers import site_sources_file

    def act():
        home, store, key = _local(root, repo)
        with SiteDB(home) as db:
            typer.echo(site_sources_file(home, db, store, key, fmt), nl=False)
    return _run(act)
