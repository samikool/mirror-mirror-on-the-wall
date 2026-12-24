"""Shared configuration command for repository history retention."""
from mmw.core import config


def configure(cfg, *, keep, repo=None, suites=None):
    """Return validated retention changes; repo=None sets the global default."""
    if isinstance(keep, str) and keep.isdecimal():
        keep = int(keep)
    if repo is None:
        if suites is not None:
            raise ValueError('Per-suite retention needs a repository')
        data = cfg.settings.model_dump()
        data['keep_points'] = config.check_keep(keep, 'keep_points')
        return cfg.model_copy(update={'settings': config.Settings.model_validate(data)})
    from mmw.core.repos import resolve_repo_refs
    names = {s.identity: s.name for s in cfg.sources if isinstance(s, config.SourceConfig)}
    key = resolve_repo_refs([repo], names)[0]
    sources = []
    for source in cfg.sources:
        if source.identity == key:
            data = source.model_dump()
            data['keep_points'] = None if keep is None else config.check_keep(keep, 'keep_points')
            if suites is not None:
                data['keep_suites'] = suites
            source = config.SourceConfig.model_validate(data)
        sources.append(source)
    return cfg.model_copy(update={'sources': sources})


def unknown_suites(cfg, source, names) -> list[str]:
    """Of `names` (a `keep_suites` table's), those `source` neither names nor
    has synced, and what it does have; [] when there is nothing to compare with."""
    from mmw.core.pool import Pool
    from mmw.core.repo_merge import _tracks
    from mmw.site.tracks import track_suite
    here, aliases = set(getattr(source, 'suites', ())), set()
    try:
        with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
            for _id, name, suite, codename in _tracks(pool, source.identity):
                here.add(track_suite({'name': name, 'suite': suite, 'codename': codename}))
                aliases |= {suite, codename, name}
    except Exception:  # noqa: BLE001 — no pool yet: the config's names are all there is
        pass
    unknown = [n for n in names if n not in here | aliases]
    return [f"{source.name} has no suite {n!r} — it has {', '.join(sorted(here))}" for n in unknown] if here else []


def _known_suite(cfg, source, suite):
    from mmw.commands.common import eprint
    for line in unknown_suites(cfg, source, [suite]):
        eprint(f"⚠ {line}; saved all the same")


def run(cfg_dir, value, repo=None, suite=None):
    from mmw.commands.common import load_config_or_none, eprint
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        keep = None if value == 'default' and repo else config.check_keep(int(value) if value.isdecimal() else value, 'keep_points')
        suites = None
        if suite:
            from mmw.core.repos import resolve_repo_refs
            if not repo:
                raise ValueError('--suite needs --repo')
            key = resolve_repo_refs([repo], {s.identity: s.name for s in cfg.sources})[0]
            source = next(s for s in cfg.sources if s.identity == key)
            if keep is not None:
                _known_suite(cfg, source, suite)
            suites = dict(getattr(source, 'keep_suites', {}))
            if keep is None:
                suites.pop(suite, None)
            else:
                suites[suite] = keep
            keep = getattr(source, 'keep_points', None)
        changed = configure(cfg, keep=keep, repo=repo, suites=suites)
        config.save(changed, cfg_dir)
    except (ValueError, LookupError, OSError) as e:
        eprint(str(e))
        return 1
    print(f'History retention saved for {repo or "the repository default"}.')
    return 0
