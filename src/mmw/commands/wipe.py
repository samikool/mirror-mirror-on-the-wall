"""`mmw wipe` — delete the whole pool, as the TUI's Wipe pool does."""
from pathlib import Path

from mmw.commands.common import eprint, load_config_or_none
from mmw.commands.network import _confirmed
from mmw.core import pool as pool_mod
from mmw.core.format import fmt_size


def run(cfg_dir: Path, yes: bool = False) -> int:
    from mmw.tui.repositories import pool_busy, pool_scale
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    mirror_dir = cfg.settings.mirror_dir
    got = pool_scale(mirror_dir)
    if pool_busy(mirror_dir):                           # before the question, not after
        eprint("A sync is using the pool — wiping it now would delete files it is still writing. Stop the sync first.")
        return 1
    print(f"{mirror_dir / '.pool'}" + (f": {got[0]:,} packages, {fmt_size(got[1])}" if got else ""))
    print("This is every package and metadata file mmw has downloaded, and the history of every repository. The next "
          "sync downloads all of it again.\nKept: mmw.toml, keys/, certs/, and any published network tree.")
    if not _confirmed("Wipe the pool?", yes, "wipe it"):
        return 1
    try:
        pool_mod.wipe(mirror_dir)
    except pool_mod.PoolBusy as e:
        eprint(str(e))
        return 1
    print("Pool wiped. The next sync rebuilds it.")
    return 0
