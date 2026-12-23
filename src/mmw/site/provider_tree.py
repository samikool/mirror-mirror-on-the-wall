"""A PyPI or VS Code tree some other tool laid out, adopted as one point of
the provider's repository: its files are stored under the paths mmw serves
them at, what the tree's index promises is checked (a mismatch is marked, not
refused), and the pages mmw derives come with the point."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from mmw.core import disk_io
from mmw.providers.vscode.publish import GALLERY_HOST, STATIC_HOSTS
from mmw.site.adopt import AdoptResult

# The bases a bundle header gives each repository: the hosts that hold files
# (a VS Code header also lists a gallery host per extension publisher). A test
# keeps these in step with a real bundle.
PROVIDER_BASES: dict[str, list[str]] = {
    "pypi": ["files.pythonhosted.org"],
    "vscode": list(STATIC_HOSTS),
}
_SOURCE_URLS = {"pypi": "https://pypi.org/", "vscode": "https://update.code.visualstudio.com/"}


def provider_bases(repo: str, paths) -> list[str]:
    """The bases a bundle header gives `repo` for these served paths: every
    host holding files (the first path component) the provider serves — its
    static hosts, and for VS Code each per-publisher gallery host — longest
    first. No such file: the static hosts."""
    hosts = {p.split("/", 1)[0] for p in paths}
    found = {h for h in hosts if h in PROVIDER_BASES[repo] or (repo == "vscode" and GALLERY_HOST.fullmatch(h))}
    return sorted(sorted(found or PROVIDER_BASES[repo]), key=len, reverse=True)


PROVIDER_LABELS = {"pypi": "PyPI", "vscode": "VS Code"}


def widen_bases(db, repo: str, bases: list[str]) -> None:
    """A provider repository's bases grown by a new point's hosts (a VS Code
    publisher's gallery host it had none from): its dated trees and host
    sharing then cover them. Hosts only add, so the union is always right."""
    state = db.repo_state(repo)
    if state is not None and not set(bases) <= set(state.bases):
        db.ensure_repo(repo, state.label, sorted(sorted(set(state.bases) | set(bases)), key=len, reverse=True))


@dataclass
class ProviderTree:
    repo: str                    # "pypi" | "vscode"
    source: str                  # "bandersnatch" | "vscodeoffline" | "mmw"
    path: Path
    stamp: str                   # %Y%m%dT%H%M%SZ — the point's date
    files: dict[str, Path]       # served path → the file in the tree
    expected: dict[str, str]     # served path → sha256 its index promises
    generated: dict[str, bytes]  # served path → bytes mmw makes (shards, renderer, gallery data)
    missing: list[str]           # served paths the index names that the tree lacks
    warnings: list[str] = field(default_factory=list)
    # Those pages again without the files `missing` names that adopting can't bring.
    without: "Callable[[set[str]], dict[str, bytes]] | None" = None
    data: Path | None = None     # the folder its files and indexes are in (None: path) — an APT walk skips it
    parts: list[Path] = field(default_factory=list)       # several mirrors read as one: each one's folder
    data_parts: list[Path] = field(default_factory=list)  # … and where each keeps its files

    @property
    def data_dir(self) -> Path:
        return Path(self.data if self.data is not None else self.path)

    @property
    def data_dirs(self) -> list[Path]:
        """Every folder an APT walk must skip."""
        return list(self.data_parts) or [self.data_dir]

    @property
    def originals(self) -> list[Path]:
        """The folders adopted from: each of several mirrors read as one,
        never the folder above them (removing it would take what else is there)."""
        return list(self.parts) or [Path(self.path)]

    def where(self) -> str:
        def short(p: Path) -> str:
            try:
                return Path(p).relative_to(self.path).as_posix()
            except ValueError:
                return str(p)
        return (f"{self.path} ({len(self.parts)} mirrors: {', '.join(short(p) for p in self.parts)})"
                if self.parts else str(self.path))


def _store_files(tree: ProviderTree, store, root_path: Path, result: AdoptResult, progress) -> tuple[dict, dict]:
    """Every file and generated blob into the store: (served path → sha256,
    sha256 → size). Files are hardlinked when the tree is on the store's
    filesystem, else copied after checking there is room."""
    import hashlib
    import io

    from mmw.core import disk_io
    from mmw.site.adopt import _cached_hash, _link_in, _linkable, _stat_key
    from mmw.site.space import real_free
    disk_io.ops.mkdir(store.dir, parents=True, exist_ok=True)
    disk_io.ops.mkdir(store.tmp, parents=True, exist_ok=True)
    rows: dict[str, str] = {}
    sizes: dict[str, int] = {}
    stats = {}
    for served, src in sorted(tree.files.items()):
        st = disk_io.ops.stat(src)
        if progress:
            progress(served, st.st_size)
        rows[served] = _cached_hash(src, st)
        sizes[rows[served]] = st.st_size
        stats[served] = _stat_key(st)
    todo = {cs: served for served, cs in rows.items() if not store.has(cs)}
    same_fs = bool(tree.files) and \
        disk_io.ops.stat(next(iter(tree.files.values()))).st_dev == disk_io.ops.stat(store.dir).st_dev
    if todo and not same_fs:
        need = sum(sizes[cs] for cs in todo)
        free = real_free(root_path)
        if need > free:
            from mmw.core.format import fmt_size
            raise ValueError(f"{tree.path} is on another filesystem: adopting it copies {fmt_size(need)}, "
                             f"and {root_path} has {fmt_size(free)} free"
                             " — free that much there, or put the tree on the root's filesystem first (then it is linked, not copied)")
    for cs, served in sorted(todo.items(), key=lambda kv: kv[1]):
        src = tree.files[served]
        if same_fs and _linkable(src) and _link_in(src, cs, stats[served], store):
            result.linked += 1
            continue
        with disk_io.ops.open_rb(src) as fh:
            _cs, size = store.add_stream(fh, expect=cs)
        result.copied += 1
        result.copied_bytes += size
    for served, data in sorted(tree.generated.items()):
        cs = hashlib.sha256(data).hexdigest()
        store.add_stream(io.BytesIO(data), expect=cs)
        rows[served], sizes[cs] = cs, len(data)
    return rows, sizes


def _gallery_image_lines(root: Path) -> list[str]:
    """The on-site fix when `root` lacks the gallery container's image tar
    where the generated compose loads it (`vscode-gallery/<TAR_NAME>`, as a
    publish or bundle places it) — a far side no bundle ever brought one to."""
    from mmw.core import disk_io
    from mmw.providers.vscode import image as gallery_image
    from mmw.providers.vscode.publish import GALLERY_DIR
    tar = root / GALLERY_DIR / gallery_image.TAR_NAME
    if disk_io.ops.exists(tar):
        return []
    return [f"  VS Code: no gallery image at {tar} — the gallery container runs {gallery_image.IMAGE} "
            f"({gallery_image.PLATFORM}). Where it is loaded: docker save {gallery_image.IMAGE} -o {tar}; "
            f"otherwise carry that image's tar across and place it as {tar}"]


def take_outcomes(db, repo: str, outcomes, promised: dict[str, str], result: AdoptResult) -> None:
    """What importing `repo`'s point came to, into `result`: a conflict
    refused, missing files incomplete, and each path held with another
    checksum than `promised` marked on the point."""
    from mmw.site.versionref import day
    label = PROVIDER_LABELS[repo]
    for o in outcomes:
        if o.status == "conflict":
            result.refused[repo] = o.note
            continue
        if o.status == "incomplete" or (o.status == "kept" and o.missing):
            result.incomplete[repo] = o.missing
        elif o.status == "kept":
            result.lines.append(f"  {label}: kept this mirror's copy of {o.note}")
        point = db.point(o.point) if o.point is not None else None
        if point is not None:
            before = set(db.unmatched(point))
            db.mark_unmatched(point, promised)
            marked = len(set(db.unmatched(point)) - before)
            if marked:
                result.differs[repo] = marked
        result.lines.append(f"  {label}  {day(o.date)} "
                            f"{'stored, incomplete' if o.status == 'incomplete' or o.missing else o.status}")


def register_provider(db, roots, repo: str) -> None:
    """A repository no bundle brought: its mirror recorded (`foreign_mirrors`)
    so it is configured and served, and nginx rewritten where mmw writes it."""
    import json

    from mmw.core.config import MirrorConfig
    from mmw.site.apply import generates_nginx, write_root_nginx
    label = PROVIDER_LABELS[repo]
    unit = MirrorConfig(name=label, provider=repo, source_url=_SOURCE_URLS[repo], source=repo, label=label)
    known = json.loads(db.get_meta("foreign_mirrors") or "{}")
    known[repo] = [unit.model_dump(mode="json")]
    db.set_meta("foreign_mirrors", json.dumps(known, sort_keys=True))
    if generates_nginx(db, roots):
        write_root_nginx(db, roots)


def inside_root(root: Path, tree: Path) -> bool:
    """The tree is a folder inside the root (a folder adopted from on an
    empty machine became the mirror)."""
    return root.resolve() in tree.resolve().parents


def serves_in_place(root: Path, tree: Path) -> bool:
    """The root is the tree, inside it, or holds it: the tree is part of
    the mirror (removing an adopted tree there is refused), so it is never
    recorded as an original."""
    root, tree = root.resolve(), tree.resolve()
    return root == tree or tree in root.parents or root in tree.parents


def find_provider_trees(path: Path) -> tuple[list[ProviderTree], list[str]]:
    """The PyPI and VS Code trees other tools laid out at `path` — or, for a
    kind not found there, in the folders directly under it, several of one
    kind read as one tree — and why-not lines for any found but not readable
    (a bandersnatch hash-index layout)."""
    from mmw.providers.pypi.bandersnatch import find_bandersnatch, find_bandersnatch_many
    from mmw.providers.vscode.vscodeoffline import find_vscodeoffline, find_vscodeoffline_many
    path = Path(path)
    trees: list[ProviderTree] = []
    why: list[str] = []
    try:
        subdirs = sorted(d for d in disk_io.ops.iterdir(path)
                         if disk_io.ops.is_dir(d) and not d.name.startswith("."))
    except OSError:
        subdirs = []
    for finder, many in ((find_bandersnatch, find_bandersnatch_many),
                         (find_vscodeoffline, find_vscodeoffline_many)):
        found: list[ProviderTree] = []
        for at in (path, *subdirs):
            try:
                tree = finder(at)
            except ValueError as e:
                why.append(f"{at}: {e}")
                tree = None
                if at == path:
                    break
            if tree is not None:
                found.append(tree)
                if at == path:           # the folder is one: its own folders are its parts
                    break
        if len(found) > 1:               # one point for all: one each would serve only the newest
            found = [many([t.path for t in found], path)]
        trees += found
    return trees, why


def check_provider_tree(tree: ProviderTree, progress=None) -> dict[str, str]:
    """Read-only, before adopting: each served path whose file differs from
    what the tree's index promises → that promised sha256."""
    from mmw.site.adopt import _cached_hash
    differs = {}
    for served, src in sorted(tree.files.items()):
        st = disk_io.ops.stat(src)
        if progress:
            progress(served, st.st_size)
        want = tree.expected.get(served)
        if want is not None and _cached_hash(src, st) != want:
            differs[served] = want
    return differs


def link_lines(base: Path, tops) -> list[str]:
    """A mirror's top-level folders that are links (a big mirror often keeps
    one on another disk): followed, as part of the mirror, and said where
    each points. Links further down are never followed (each reader warns)."""
    return [f"{Path(p).relative_to(base).as_posix()} is a link to {disk_io.ops.readlink(p)} — followed, "
            "as part of this mirror" for p in tops if disk_io.ops.is_symlink(p)]


def adopt_provider_tree(home: Path, tree: ProviderTree, *, progress=None) -> AdoptResult:
    """Adopt `tree` as one point on its provider's repository, then serve
    what the timeline chooses. Files that differ from what the tree's index
    promises are adopted and marked on the point. Files it names but lacks are
    left off the pages, unless this mirror already has them: one lost file never
    takes the rest down. The tree is not touched."""
    from mmw.site.adopt import _note_original
    from mmw.site.ops import _render, _reserve, _session
    from mmw.site.timeline import import_points, import_rows
    from mmw.site.tracks import PointDraft, content_ident

    repo, label = tree.repo, PROVIDER_LABELS[tree.repo]
    result = AdoptResult(repo, label)
    with _session(home) as (db, roots):
        state = db.repo_state(repo)
        root_cfg = roots.of(state)
        roots.check_mounted(root_cfg)
        store = roots.store(root_cfg)
        lacking = {p for p in tree.missing if not (p in tree.expected and store.has(tree.expected[p]))}
        if lacking and tree.without is not None:
            result.left_out[repo] = len(lacking)
            tree = replace(tree, missing=[p for p in tree.missing if p not in lacking],
                           generated=tree.without(lacking))
        rows, sizes = _store_files(tree, store, Path(root_cfg.path), result, progress)
        bases = provider_bases(repo, [*rows, *tree.missing])
        promised = {p: want for p, want in tree.expected.items() if p in rows}
        for served in tree.missing:
            if served in tree.expected:
                rows[served] = tree.expected[served]
                sizes.setdefault(rows[served], 0)
        if rows:
            said: list[str] = []
            outcomes = import_rows(db, store, repo, label, bases, rows, sizes, tree.stamp, None, set(),
                                   own=state is None, said=said)       # a bundle's repository keeps its label…
            result.lines.extend(f"  {line}" for line in said)
            widen_bases(db, repo, bases)                    # … and gains the new point's hosts
        else:       # nothing yet (a drop folder's first point): split_tracks makes no draft of no rows
            draft = PointDraft("", content_ident({}), tree.stamp, {}, {})
            if state is None:
                db.ensure_repo(repo, label, bases)
            said = []
            outcomes = import_points(db, store, repo, label, bases, [(draft, tree.stamp, None)], sizes, set(), said)
            result.lines.extend(f"  {line}" for line in said)
        take_outcomes(db, repo, outcomes, promised, result)
        if state is None:
            register_provider(db, roots, repo)
        switched = _reserve(db, roots, repo)
        result.lines.extend(f"  {label}  {w}" for w in switched.warnings)
        _render(roots, db)
        if repo == "vscode":
            result.lines.extend(_gallery_image_lines(Path(root_cfg.path)))
        if tree.files:
            for part in tree.originals:
                if not serves_in_place(Path(root_cfg.path), part):
                    _note_original(db, part, tree.stamp, sorted(result.refused))
    result.lines.extend(f"  {w}" for w in tree.warnings)
    return result
