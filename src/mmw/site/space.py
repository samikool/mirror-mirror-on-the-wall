"""How much room a root really has.

Inside WSL the Linux filesystem is a virtual disk that reports about 1 TB
free whatever the Windows drive behind it holds, so a check against it alone
passes and the Windows drive fills up (WSL then breaks). For a root inside
WSL's own filesystem, the Windows drive's free space counts too — the smaller
is the truth. A root on a Windows drive (/mnt/c, /mnt/d, …) is that drive."""
import contextlib
import functools
import os
from pathlib import Path

from mmw.core import disk_io

WINDOWS_DRIVE = Path("/mnt/c")          # where WSL keeps its virtual disk by default


@functools.lru_cache(maxsize=1)
def _wsl() -> bool:
    try:
        return "microsoft" in disk_io.ops.read_text(Path("/proc/sys/kernel/osrelease")).lower()
    except OSError:
        return False


def _existing(path: Path) -> Path:
    path = Path(path).expanduser()
    while not disk_io.ops.exists(path) and path != path.parent:
        path = path.parent
    return path


def _windows_drive_free() -> int | None:
    if not disk_io.ops.exists(WINDOWS_DRIVE):
        return None
    return disk_io.ops.disk_usage(WINDOWS_DRIVE).free


def real_free(path) -> int:
    path = _existing(Path(path))
    free = disk_io.ops.disk_usage(path).free
    if _wsl() and not str(path.resolve()).startswith("/mnt/"):
        windows = _windows_drive_free()
        if windows is not None:
            free = min(free, windows)
    return free


def full_places() -> list[str]:
    """Where there is no room now, of what any command here writes: this
    machine's roots, its own notes, the temporary folder. For an error that
    names nothing (a lock file's write, SQLite's)."""
    import tempfile

    from mmw.site import recents
    from mmw.site.ssh import parse_location
    out = []
    for p in dict.fromkeys([*(x for x in recents.known() if parse_location(x)[0] == "local"),
                            str(recents.state_dir()), tempfile.gettempdir()]):
        with contextlib.suppress(OSError):
            if real_free(p) < 1 << 20:
                out.append(p)
    return out


@contextlib.contextmanager
def full_at(*places):
    """A disk that fills while `places` are written is said with its path:
    neither a plain write's ENOSPC nor SQLite's names one. Of several, those
    with no room left (all of them, when room was made again since)."""
    import errno

    from mmw.site.db import disk_full
    try:
        yield
    except Exception as e:
        if not disk_full(e) or getattr(e, "filename", None):
            raise
        full = [p for p in places if real_free(p) < 1 << 20] or places
        code = getattr(e, "errno", None) or errno.ENOSPC
        raise OSError(code, os.strerror(code), ", ".join(map(str, full))) from e
