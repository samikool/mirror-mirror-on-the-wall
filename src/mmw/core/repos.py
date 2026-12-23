"""Repositories: what end users revert as one, and so what snapshots
version and the far side tracks.

An apt source is a repository, keyed by its normalized URL (the unit's
`source`). A provider whose `repository_scope` is "provider" is one
repository for all its sources, keyed by the provider name: VS Code moves as
a whole, so does PyPI. Every published path belongs to the repository of
the longest base that contains it, or to none: a network-level file (keys,
generated setup).
"""
from mmw.core.config import Config, MirrorConfig
from mmw.providers import get_provider


def repository_key(unit: MirrorConfig) -> str:
    provider = get_provider(unit.provider)
    return provider.name if provider.repository_scope == "provider" else unit.source


def source_repository(source) -> str:
    """The key of the repository a configured source is, or is part of: what
    `repository_key` says of its units."""
    provider = get_provider(source.provider)
    return provider.name if provider.repository_scope == "provider" else source.identity


def repository_label(key: str, cfg: Config) -> str:
    """A repository's name for people: its source's name, the provider's
    label, or the key itself for one no longer configured."""
    try:
        provider = get_provider(key)
    except ValueError:
        provider = None
    if provider is not None and provider.repository_scope == "provider":
        return provider.label
    return next((s.name for s in cfg.sources if s.identity == key), key)


def attribute(path: str, repo_bases: dict[str, list[str]]) -> str | None:
    """The repository of the longest base `path` lies under, or None."""
    best, best_len = None, -1
    for repo, bases in repo_bases.items():
        for base in bases:
            if len(base) > best_len and path.startswith(base + "/"):
                best, best_len = repo, len(base)
    return best


def resolve_repo_refs(refs: list[str], available: dict[str, str]) -> list[str]:
    """Repository keys for what someone typed: each ref is a key exactly,
    or a label, case-insensitively. `available` maps key → label."""
    names = ", ".join(sorted(available.values(), key=str.lower))
    out = []
    for ref in refs:
        if ref in available:
            out.append(ref)
            continue
        matches = [k for k, label in available.items() if label.lower() == ref.lower()]
        if len(matches) > 1:
            raise LookupError(f"repository {ref!r} is ambiguous — use its URL: "
                              + ", ".join(sorted(matches)))
        if not matches:
            raise LookupError(f"unknown repository {ref!r} — this network has: {names}")
        out.append(matches[0])
    return list(dict.fromkeys(out))


def resolve_source_ref(cfg: Config, ref: str) -> str:
    """The identity of the configured source `ref` names: its name, its URL,
    or — PyPI, VS Code — its repository's key. LookupError names them all."""
    try:
        return resolve_repo_refs([ref], {s.identity: s.name for s in cfg.sources})[0]
    except LookupError as e:
        keyed = [s.identity for s in cfg.sources if source_repository(s) == ref.lower()]
        if keyed:
            return keyed[0]
        if "ambiguous" in str(e):
            raise
        raise LookupError(f"no repository {ref!r} — there is: "
                          f"{', '.join(sorted((s.name for s in cfg.sources), key=str.lower)) or 'none'}") from None


def network_repos(network, cfg: Config, mirror_dir) -> dict[str, str]:
    """Key → label of every repository `network` publishes, by label."""
    from mmw.core.resolve import network_mirrors
    keys = {repository_key(m) for m in network_mirrors(network, cfg, mirror_dir)}
    return dict(sorted(((k, repository_label(k, cfg)) for k in keys), key=lambda kv: kv[1].lower()))


def repository_identity(key: str) -> str:
    """What makes two repository keys one repository, whatever the URL's
    scheme: `http://deb.debian.org/debian` and `https://deb.debian.org/debian/`
    are `deb.debian.org/debian`. A provider-wide key (`vscode`, `pypi`) is itself."""
    from mmw.core.config import normalize_url
    if "://" not in key:
        return key
    return normalize_url(key).split("://", 1)[1]


def same_release_identity(a_idents, b_idents) -> bool:
    """Whether two repositories hold one identical upstream Release — the
    same bytes, so one point: proof they are the same archive."""
    return any(i.startswith("release:") for i in set(a_idents) & set(b_idents))


def rebase_files(files: dict[str, str], old_base: str, new_base: str) -> dict[str, str]:
    """`files` with `old_base/` re-prefixed `new_base/` (checksums are the
    same: a Release never names its host)."""
    old, new = old_base.strip("/"), new_base.strip("/")
    return {(new + path[len(old):] if path == old or path.startswith(old + "/") else path): cs
            for path, cs in files.items()}
