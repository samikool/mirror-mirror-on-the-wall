"""`mmw network` — the networks of mmw.toml: list, add, edit, remove. What an
edit or a removal leaves behind (its state, its published files) is settled
by the same functions as the TUI's Networks page."""
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from mmw.commands.common import eprint, load_config_or_none
from mmw.core import config, disk_io
from mmw.core.words import words
from mmw.tui import networks as model           # no widgets in it: what the Networks page is driven by


@dataclass
class Left:
    """What an edit or a removal leaves behind."""
    dirs: list[Path] = field(default_factory=list)       # published, and nobody's now: offered for deletion
    shared: list[str] = field(default_factory=list)      # trees a repository still selected uses too
    note: str | None = None                              # the old root, when the edit moved it
    root: Path | None = None                             # a removed network's: goes too, once it is empty
    others: list[str] = field(default_factory=list)      # what is in it that mmw didn't put there: stays
    problems: list[str] = field(default_factory=list)


def settle_edit(before_cfg, cfg, old, new) -> Left:
    """**Blocking.** After `old` was saved as `new`: its state follows a
    rename, and what it no longer publishes is worked out."""
    available = model.available(cfg)
    was, now = model.mirror_names(old, before_cfg), model.mirror_names(new, cfg)
    left = Left(problems=model.rename_state(cfg.settings.mirror_dir, old.name, new.name))
    if was - now:
        left.dirs, left.shared, left.note = model.stale_trees(old, new, {m.name: m for m in available}, was - now, now)
    return left


def shared_note(left: Left, net) -> str:
    where = ("the next publish prunes them" if net.prune else
             "prune is off for this network, so they stay until you turn it on")
    return (f"{len(left.shared)} removed mirror(s) share a published tree with mirrors "
            f"you kept — those files stay until {where}.")


def settle_removal(cfg, net) -> Left:
    """**Blocking.** After `net` left the config: its transfer records go, its
    published files are named."""
    problem = model.clear_ledger(cfg.settings.mirror_dir, net.name)
    ours, others = published_entries(cfg, net)
    return Left(dirs=ours, others=others, root=net.root, problems=[problem] if problem else [])


def published_entries(cfg, net) -> tuple[list[Path], list[str]]:
    """**Blocking.** (what mmw put in `net`'s publish root, the names of what
    it didn't): the folder may hold more than a mirror. Told by the publish
    record; a tree without one (`prune` off) by its hostnames and mmw's own
    names. A folder never published to holds nothing of mmw's."""
    from mmw.core.publisher.manifest import RECORD_PATH, read_record
    from mmw.core.publisher.sinks import NON_BASE_DIRS, NON_BASE_FILES
    from mmw.core.resolve import network_mirrors
    from mmw.core.served_tree import DERIVED, RENDERED_MARK
    if net.root is None or not disk_io.ops.is_dir(net.root):
        return [], []
    entries = {p.name: p for p in sorted(disk_io.ops.iterdir(net.root))}
    control = RECORD_PATH.split("/", 1)[0]
    ours: set[str] = set()
    if control in entries:
        ours.add(control)
        record = read_record(net.root, net.name)
        if record is not None:
            ours |= {rel.split("/", 1)[0] for rel in record}
            ours |= {made for _script, made, _notes in DERIVED if disk_io.ops.is_dir(net.root / made / RENDERED_MARK)}
        else:
            ours |= NON_BASE_DIRS | NON_BASE_FILES
            ours |= {m.mirror_base.split("/", 1)[0] for m in network_mirrors(net, cfg, cfg.settings.mirror_dir)}
    mine = [p for name, p in entries.items() if name in ours and not disk_io.ops.is_symlink(p)]
    return mine, [name for name, p in entries.items() if p not in mine]


def others_note(left: Left) -> str:
    shown = ", ".join(left.others[:5]) + (f" (+{len(left.others) - 5} more)" if len(left.others) > 5 else "")
    return f"{left.root} holds more than mmw put there, which stays: {shown}"


def delete_trees(dirs, on_file=lambda: None, root: Path | None = None) -> int:
    """**Blocking.** Every file under `dirs` (one may be a file itself), then
    the directories — and `root`, if that leaves it empty. How many files."""
    n = 0
    with disk_io.DiskJob("delete") as job:
        for d in dirs:
            if disk_io.ops.is_file(d):
                disk_io.ops.unlink(d, missing_ok=True)
                n += 1
                on_file()
                continue
            walked = list(disk_io.ops.walk(d, topdown=False))      # deepest directories first
            files = (Path(dirpath, f) for dirpath, _, filenames in walked for f in filenames)
            for _path, _result in job.remove(files):
                n += 1
                on_file()
            for dirpath, _, _ in walked:
                try:
                    disk_io.ops.rmdir(Path(dirpath))
                except OSError:
                    pass
    if root is not None:
        try:
            disk_io.ops.rmdir(root)
        except OSError:
            pass                                          # something else is in it
    return n


# ── what is typed ────────────────────────────────────────────────────────────

def parse_select(spec: str, cfg) -> config.NetworkSelect:
    """`ubuntu:suites=noble,noble-updates:arches=amd64` — a repository by name
    or URL, then what of it; a dimension left out, or `all`, is all of it."""
    from mmw.core.repos import resolve_source_ref
    from mmw.providers import get_provider
    ref, *parts = re.split(r":(?=[A-Za-z_]+=)", spec)
    key = resolve_source_ref(cfg, ref)
    source = next(s for s in cfg.sources if s.identity == key)
    known = [d.name for d in get_provider(source.provider).dimensions]
    dims = {}
    for part in parts:
        name, _, values = part.partition("=")
        if name not in known:
            raise ValueError(f"{source.name} has no {name!r} — it is narrowed by {', '.join(known) or 'nothing'}")
        chosen = [v.strip() for v in values.split(",") if v.strip()]
        dims[name] = [] if chosen == ["all"] else chosen
    return config.NetworkSelect(source=source.url, **dims)


def _new_select(current, cfg, select, unselect) -> list:
    """The selection after `--select` (each replaces, or adds, that
    repository's) and `--unselect`. `all`: every repository, later ones too."""
    if select == ["all"]:
        if unselect:
            raise ValueError("--select all is every repository, later ones too — --unselect can't go with it")
        return []
    chosen = {config.normalize_url(s.source): s for s in current}
    if unselect and not chosen:                         # it followed every repository: now today's, without these
        chosen = {s.identity: config.NetworkSelect(source=s.url) for s in cfg.sources}
    for spec in select or []:
        sel = parse_select(spec, cfg)
        chosen[config.normalize_url(sel.source)] = sel
    if unselect:
        from mmw.core.repos import resolve_repo_refs
        names = {k: next((s.name for s in cfg.sources if s.identity == k), k) for k in chosen}
        for key in resolve_repo_refs(unselect, names):
            del chosen[key]
        if not chosen:
            raise ValueError("that leaves no repository — a network of nothing publishes nothing "
                             "(mmw network remove takes the network away)")
    return list(chosen.values())


def build(cfg, base, *, select=None, unselect=None, **fields):
    """The NetworkConfig `base` (None: a new one) becomes with `fields`, those
    given; checked as the TUI's form is."""
    data = base.model_dump() if base is not None else {}
    data.update({k: v for k, v in fields.items() if v is not None})
    for key in ("root", "bundle_dir"):
        if str(data.get(key)) == "none":
            data[key] = None
    if data.get("carry_keys") == ["none"]:
        data["carry_keys"] = []
    current = base.select if base is not None else []
    data["select"] = _new_select(current, cfg, select, unselect) if select or unselect else current
    others = {n.name for n in cfg.networks} - ({base.name} if base is not None else set())
    if problem := model.name_problem(data["name"], others):
        raise ValueError(problem)
    return config.NetworkConfig.model_validate(data)


# ── the commands ─────────────────────────────────────────────────────────────

def _find(cfg, name: str):
    net = next((n for n in cfg.networks if n.name == name), None)
    if net is None:
        raise LookupError(f"no network {name!r} — there is: {', '.join(n.name for n in cfg.networks) or 'none'}")
    return net


def _confirmed(question: str, yes: bool, what: str) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        eprint(f"pass --yes to {what} (no terminal to ask on)")
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def describe(net, cfg) -> list[str]:
    from mmw.tui.network_screens import select_dims_line
    onoff = {"prune": net.prune, "dist-upgrade": net.dist_upgrade, "history": net.history, "certs": net.certs,
             "nginx": net.nginx}
    lines = [net.name, f"  publish root     {net.root or 'none'}", f"  transfer output  {net.bundle_dir or 'none'}",
             f"  on               {', '.join(k for k, v in onoff.items() if v) or 'nothing'}",
             f"  off              {', '.join(k for k, v in onoff.items() if not v) or 'nothing'}",
             f"  retention        {net.retention}",
             f"  mmw runtime      Python {net.runtime_python} on {', '.join(net.runtime_arches)}"]
    if net.carry_keys:
        lines.append(f"  carries keys     {', '.join(net.carry_keys)}")
    if not net.select:
        lines.append("  repositories     all, later ones too")
    for s in net.select:
        name = next((x.name for x in cfg.sources if x.identity == config.normalize_url(s.source)), s.source)
        dims = "  ".join(f"{d}: {', '.join(v) if v else 'all'}" for d, v in select_dims_line(s, cfg.sources, short=False))
        lines.append(f"  {name}  {dims}".rstrip())
    return lines


def list_(cfg_dir: Path) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    if not cfg.networks:
        print("No networks yet — mmw network add NAME --select REPOSITORY")
    for net in sorted(cfg.networks, key=lambda n: n.name):
        print("\n".join(describe(net, cfg)))
    return 0


def _say_left(left: Left, net, delete: bool, yes: bool) -> int:
    for p in left.problems:
        eprint(f"⚠ {p}")
    if left.note:
        print(left.note)
    if left.shared:
        print(shared_note(left, net))
    for d in left.dirs:
        print(f"{'delete' if delete else 'no longer published by it, still there'}: {d}")
    if left.others and left.dirs:
        print(others_note(left))
    if not left.dirs:
        return int(bool(left.problems))
    if not delete:
        print("delete them yourself, or answer with --delete-files next time")
    elif _confirmed("Delete these published files?", yes, "delete them"):
        print(f"{delete_trees(left.dirs, root=left.root):,} file(s) deleted")
    else:
        return 1
    return int(bool(left.problems))


def add(cfg_dir: Path, name: str, *, select, **fields) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        if not select:
            raise ValueError("Select at least one repository: --select REPOSITORY, or --select all")
        net = build(cfg, None, name=name, select=select, **fields)
        config.save(model.with_network(cfg, net), cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(f"Not added: {words(e)}")
        return 1
    print("added " + "\n".join(describe(net, cfg)))
    if net.root is None and net.bundle_dir is None:
        print("it has no publish root and no transfer output yet: --root / --bundle-dir")
    return 0


def edit(cfg_dir: Path, name: str, *, new_name=None, select=None, unselect=None, delete_files: bool = False,
         yes: bool = False, **fields) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        old = _find(cfg, name)
        new = build(cfg, old, select=select, unselect=unselect, name=new_name or name, **fields)
        if new == old:
            print(f"{name}: nothing to change")
            return 0
        after = model.replace_network(cfg, name, new)
        config.save(after, cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(f"Not saved: {words(e)}")
        return 1
    print("saved " + "\n".join(describe(new, after)))
    if model.widens(old.retention, new.retention):
        print(model.WIDENED.format(new.retention))
    return _say_left(settle_edit(cfg, after, old, new), new, delete_files, yes)


def remove(cfg_dir: Path, name: str, *, delete_files: bool = False, yes: bool = False) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        net = _find(cfg, name)
        if not _confirmed(f"Remove network {name}? Its transfer records and custom packages go with it; repository "
                          "history stays.", yes, "remove it"):
            return 1
        after = model.without_network(cfg, name)
        config.save(after, cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(f"Not removed: {words(e)}")
        return 1
    print(f"removed {name}")
    return _say_left(settle_removal(after, net), net, delete_files, yes)
