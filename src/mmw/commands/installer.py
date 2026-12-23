"""Headless installer — `mmw installer --out DIR`: mmw's installer on its
own, one `mmw-<version>-<arch>.tar` per architecture."""
import platform
from pathlib import Path

from mmw.commands.common import eprint, load_config_or_none
from mmw.core import config
from mmw.core import runtime as rt
from mmw.core.installer import write_installers
from mmw.core.runtime import default_fetcher


def write(cfg, out: Path, network: str | None = None, runtime_wheel: Path | None = None, *, progress=None,
          stop_event=None) -> list[Path]:
    """**Blocking.** The installers for this machine, or as `network` ships them, written into `out`."""
    arch = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())
    arches, python = [arch], config.DEFAULT_RUNTIME_PYTHON
    if network is not None:
        net = next((n for n in cfg.networks if n.name == network), None)
        if net is None:
            raise ValueError(f"no network {network!r}")
        arches, python = sorted(net.runtime_arches), net.runtime_python
    cache = Path(cfg.settings.mirror_dir) / "runtime"
    return write_installers(Path(out).expanduser(), arches=arches, python=python, cache=cache, fetcher=default_fetcher(),
                            wheel=rt.resolve_wheel(runtime_wheel, cache / "build"),
                            progress=lambda m: m != "done" and progress and progress(m), stop_event=stop_event)


def run(cfg_dir: Path, out: Path, network: str | None = None, runtime_wheel: Path | None = None) -> int:
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    try:
        paths = write(cfg, out, network, runtime_wheel, progress=lambda m: eprint(f"  {m}"))
    except (rt.RuntimeUnavailable, ValueError, OSError) as e:
        eprint(f"mmw installer not written: {e}")
        return 1
    for p in paths:
        print(p)
    return 0
