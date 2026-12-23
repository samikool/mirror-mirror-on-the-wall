"""`mmw source` — the repositories of mmw.toml: list, edit, remove, check.
`mmw add` adds; an edit replaces what is named and keeps the rest, which is
how a selection is narrowed. The checks and the saving are the TUI's Sources
page's own."""
import copy
from pathlib import Path

from pydantic import TypeAdapter

from mmw.commands.common import eprint, load_config_or_none
from mmw.commands.network import _confirmed
from mmw.core import config
from mmw.core.words import words
from mmw.providers import get_provider

ALL = "all"            # typed for a list: every one upstream has (an empty list in mmw.toml)
NONE = "none"          # typed for a value: clear it


# ── the provider sources: one draft, set field by field ──────────────────────

def parse_ids(text: str) -> list[str]:
    return list(dict.fromkeys(line.split("#", 1)[0].strip().lower()
                             for line in text.splitlines() if line.split("#", 1)[0].strip()))


class ProviderFormDraft:
    def __init__(self, source):
        self.data = copy.deepcopy(source.model_dump())

    def set_value(self, path, value):
        if path == "extensions.ids" and isinstance(value, str):
            value = parse_ids(value)
        node = self.data
        keys = path.split(".")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = copy.deepcopy(value)

    def to_source(self):
        return TypeAdapter(config.AnySource).validate_python(copy.deepcopy(self.data))


# option → the field it sets, by provider (apt's go through `edited_source`)
FIELDS = {
    "vscode": {"name": "name", "label": "label", "kind": "kinds", "platform": "platforms", "quality": "qualities",
               "top_n": "extensions.top_n", "ids": "extensions.ids", "all": "extensions.all",
               "prerelease": "extensions.prerelease"},
    "pypi": {"name": "name", "label": "label", "python": "pythons", "platform": "platforms", "arch": "arches",
             "glibc": "glibc", "musl": "musl", "macos": "macos", "sdists": "sdists", "all": "all",
             "req": "requirements", "requirements_file": "requirements_file"},
    "apt-local": {"name": "name", "label": "label", "url": "url", "folder": "folder", "structured": "structured",
                  "suite": "suite", "component": "component", "key": "key", "contents": "contents"},
    "apt": {k: k for k in ("name", "label", "url", "type", "suite", "component", "arch", "deb_src", "dist_upgrade",
                           "key", "key_url", "no_key", "extra_file", "suite_components")},
}
FIELDS["apt-flat"] = FIELDS["apt"]


def _listed(values: list[str]) -> list[str]:
    return [] if list(values) in ([ALL], [NONE]) else list(values)


def _provider_edit(source, given: dict):
    draft = ProviderFormDraft(source)
    for option, value in given.items():
        path = FIELDS[source.provider][option]
        if source.provider == "apt-local" and option in ("suite", "component"):
            if len(value) != 1:
                raise ValueError(f"a folder repository has one {option}")
            value = value[0]
        elif isinstance(value, (list, tuple)):
            value = _listed(value)
        elif option == "top_n":
            value = int(value) if str(value).isdecimal() else None if value == NONE else value
        elif option == "requirements_file" and value == NONE:
            value = None
        draft.set_value(path, value)
    return draft.to_source()


def _apt_edit(source, given: dict, others):
    """The edit page's own checks and conversion, from what was typed."""
    from mmw.core import keys
    from mmw.core.draft import SourceDraft
    from mmw.tui.repositories import edited_source, format_overrides
    draft = SourceDraft.from_source(source)
    opened = not source.suites
    for option, dim in (("suite", "suites"), ("component", "components"), ("arch", "arches")):
        if option in given:
            draft.chosen[dim] = _listed(given[option])
            opened = opened or (dim == "suites" and not draft.chosen[dim])
    draft.provider = given.get("type", draft.provider)
    key_url = given.get("key_url", source.gpg_key_url or "")
    if given.get("no_key"):
        draft.gpg_key, draft.gpg_key_name, key_url = None, None, given.get("key_url", "")
    if "key" in given:
        draft.set_key(keys.read_key(Path(given["key"]).expanduser()), name=draft.gpg_key_name or Path(given["key"]).name)
    overrides = format_overrides(source.suite_overrides)
    if "suite_components" in given:
        overrides = "\n".join(x.replace("=", ": ", 1) for x in _listed(given["suite_components"]))
    edited, message, _focus = edited_source(
        draft, original=source, url=given.get("url", source.url), name=given.get("name", source.name),
        label=given.get("label", source.label), key_url="" if key_url == NONE else key_url,
        include_sources=given.get("deb_src", source.include_sources),
        dist_upgrade=given.get("dist_upgrade", source.dist_upgrade),
        extra_files=_listed(given["extra_file"]) if "extra_file" in given else list(source.extra_files),
        overrides_text=overrides, other_names={s.name for s in others}, other_urls={s.identity for s in others},
        suites_started_empty=opened)
    if edited is None:
        raise ValueError(message.removeprefix("✗ "))
    return edited


def edited(cfg, source, given: dict):
    """`source` with the options `given`, or ValueError in words."""
    known = FIELDS[source.provider]
    if foreign := [o for o in given if o not in known]:
        raise ValueError(f"{source.name} ({get_provider(source.provider).label}) doesn't take "
                         + ", ".join("--" + o.replace("_", "-") for o in foreign))
    others = [s for s in cfg.sources if s.identity != source.identity]
    if source.provider in ("apt", "apt-flat"):
        return _apt_edit(source, given, others)
    out = _provider_edit(source, given)
    if not out.name or out.name in {s.name for s in others}:
        raise ValueError("Choose a nonempty, unique source name.")
    if out.identity in {s.identity for s in others}:
        raise ValueError("another repository already has that URL — edit that one instead")
    if out.provider == "apt-local" and out.key != source.key:
        from mmw.core.layers import _check_key
        _check_key(cfg.settings.mirror_dir, out.key)
    return out


def check(source, *, config_dir: Path, cache_dir: Path | None, say=print, progress=eprint) -> int:
    """What upstream has for `source`, as its provider asks it; nothing is
    saved or synced. 1 when something it names isn't there."""
    return 0 if get_provider(source.provider).check_source(
        source, config_dir=config_dir, cache_dir=cache_dir, say=say, progress=progress) else 1


# ── the commands ─────────────────────────────────────────────────────────────

def find(cfg, ref: str):
    from mmw.core.repos import resolve_source_ref
    key = resolve_source_ref(cfg, ref)
    return next(s for s in cfg.sources if s.identity == key)


def describe(source) -> list[str]:
    d = get_provider(source.provider).describe(source)
    lines = [f"{source.name}  {d.location}"]
    for label, value in d.fields:
        lines.append(f"  {label:<14} {(', '.join(value) or 'all') if isinstance(value, list) else value}")
    return lines + [f"  {flag:<14} yes" for flag in d.flags]


def list_(cfg_dir: Path) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    if not cfg.sources:
        print("No sources yet — mmw add")
    for s in sorted(cfg.sources, key=lambda s: s.name.lower()):
        print("\n".join(describe(s)))
    return 0


def edit(cfg_dir: Path, ref: str, given: dict) -> int:
    from mmw.tui.repositories import replace_source
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    if not given:
        eprint("say what to change — mmw source edit --help")
        return 2
    try:
        source = find(cfg, ref)
        new = edited(cfg, source, given)
        if new == source:
            print(f"{source.name}: nothing to change")
            return 0
        config.save(replace_source(cfg, source.identity, new), cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(f"Not saved: {words(e)}")
        return 1
    print("saved " + "\n".join(describe(new)))
    if new.identity != source.identity:
        print("its address changed, so it is another repository now: sync it; mmw prune drops the old one's files")
    return 0


def remove(cfg_dir: Path, refs: list[str], *, yes: bool = False) -> int:
    from mmw.tui.repositories import without_sources
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        gone = list({s.identity: s for s in (find(cfg, r) for r in refs)}.values())
        names = ", ".join(s.name for s in gone)
        if not _confirmed(f"Remove {names} from mmw.toml? Downloaded files are kept.", yes, "remove them"):
            return 1
        config.save(without_sources(cfg, gone), cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(f"Not removed: {words(e)}")
        return 1
    print(f"removed {names} — downloaded files are kept; mmw prune deletes what nothing uses")
    return 0


def run_check(cfg_dir: Path, ref: str) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        source = find(cfg, ref)
        from mmw.providers.pypi.uv import cache_dir
        return check(source, config_dir=cfg_dir, cache_dir=cache_dir(cfg.settings.mirror_dir))
    except Exception as e:  # noqa: BLE001 — a host that can't be asked: said, never a traceback
        eprint(f"Check failed: {words(e)}")
        return 1
