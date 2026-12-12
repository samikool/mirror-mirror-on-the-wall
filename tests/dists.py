"""Real wheels and sdists, small, for drop-folder tests."""
import io
import tarfile
import zipfile
from pathlib import Path


def _metadata(name: str, version: str, requires_python: str | None) -> bytes:
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    if requires_python:
        lines.append(f"Requires-Python: {requires_python}")
    return ("\n".join(lines) + "\n\n").encode()


def wheel_bytes(name: str, version: str, requires_python: str | None = None, extra: bytes = b"") -> bytes:
    """Byte-stable for the same arguments (fixed member times)."""
    dist = name.replace("-", "_")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for rel, body in ((f"{dist}/__init__.py", b"# " + extra),
                          (f"{dist}-{version}.dist-info/METADATA", _metadata(name, version, requires_python)),
                          (f"{dist}-{version}.dist-info/WHEEL", b"Wheel-Version: 1.0\n")):
            z.writestr(zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0)), body)
    return out.getvalue()


def make_wheel(folder: Path, name: str, version: str, requires_python: str | None = None,
               *, extra: bytes = b"") -> Path:
    """`name` as the file spells it (e.g. Foo_Bar); `extra` changes the bytes."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    path.write_bytes(wheel_bytes(name, version, requires_python, extra))
    return path


def make_sdist(folder: Path, name: str, version: str, requires_python: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        for rel, body in ((f"{name}-{version}/PKG-INFO", _metadata(name, version, requires_python)),
                          (f"{name}-{version}/setup.py", b"")):
            info = tarfile.TarInfo(rel)
            info.size = len(body)
            t.addfile(info, io.BytesIO(body))
    return path
