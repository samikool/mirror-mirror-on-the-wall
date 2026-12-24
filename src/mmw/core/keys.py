import base64
import hashlib
import shlex
import threading
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from mmw.core import disk_io

KEYS_DIR = "keys"

# Key URLs that name nothing: two repositories sharing a `label` would
# otherwise collide on one filename in one directory.
_GENERIC_KEY_NAMES = frozenset({
    "gpgkey", "key", "keys", "gpg", "asc", "pub", "pubkey", "public",
    "publickey", "release", "signing-key", "repo",
})


@dataclass
class KeySyncResult:
    dest_dir: Path
    fetched: int = 0
    skipped: int = 0   # already on disk
    failed: list[str] = field(default_factory=list)  # "name: reason"
    # The bytes a URL fetch received, as sent — the coordinator stores them as
    # the key URL's upstream copy instead of fetching the same URL twice.
    raw: bytes | None = None

    @property
    def ok(self) -> bool:
        return not self.failed

_IMPORT_README = """\
APT Keys — Import Instructions
==============================

From this directory, install the key for your repository:
{commands}

Use its installed path with signed-by= in the repository's sources.list entry.
For older clients using apt-key:
{legacy}

Valid-Until workaround for airgapped networks:
  echo \'Acquire::Check-Valid-Until "false";\' > /etc/apt/apt.conf.d/99airgap
"""

_readme_lock = threading.Lock()


def _write_import_readme(directory: Path) -> None:
    with _readme_lock:
        keyrings = sorted(disk_io.ops.glob(directory, "*.gpg"))
        armour = sorted(disk_io.ops.glob(directory, "*.asc"))
        commands = [f"  cp -- {shlex.quote(p.name)} /usr/share/keyrings/" for p in keyrings]
        legacy = [f"  apt-key add {shlex.quote('./' + p.name)}" for p in armour]
        body = _IMPORT_README.format(commands="\n".join(commands), legacy="\n".join(legacy))
        readme = directory / "IMPORT.md"
        if not disk_io.ops.exists(readme) or disk_io.ops.read_bytes(readme) != body.encode():
            disk_io.ops.atomic_write(readme, body.encode())


_ARMOUR_HEADER = "-----BEGIN PGP PUBLIC KEY BLOCK-----"
_ARMOUR_FOOTER = "-----END PGP PUBLIC KEY BLOCK-----"


def _crc24(data: bytes) -> int:
    """OpenPGP's armour checksum (RFC 4880 §6.1)."""
    crc = 0xB704CE
    for byte in data:
        crc ^= byte << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1864CFB
    return crc & 0xFFFFFF


def enarmor(raw: bytes) -> str:
    """Binary OpenPGP key → ASCII armour.

    `/usr/share/keyrings/*.gpg` files are raw packet streams: arbitrary bytes,
    NULs included, not valid UTF-8. `mmw.toml` is a text file, so a key can only
    be stored there armoured — which is exactly base64 of those same bytes plus
    a CRC-24. Lossless; `dearmor(enarmor(x)) == x`.
    """
    body = "\n".join(textwrap.wrap(base64.b64encode(raw).decode("ascii"), 64))
    checksum = base64.b64encode(_crc24(raw).to_bytes(3, "big")).decode("ascii")
    return f"{_ARMOUR_HEADER}\n\n{body}\n={checksum}\n{_ARMOUR_FOOTER}\n"


def dearmor(armour: str) -> bytes:
    """ASCII armour → the binary key it encodes. Raises `ValueError` if it is
    not one.

    **This is the only place anything checks that a "key" is a key.** The old
    version skipped every line it did not recognise and decoded the rest with
    `validate=False`, which silently discards non-base64 characters — so
    `write_key("mirror", "this is definitely not a key at all")` reported
    success and wrote both a `.asc` and a `.gpg`. On the far side of an airgap
    that surfaces as an opaque `gpg --import` failure against a file nothing
    can refetch. Header, footer, strict base64 and (when present) the CRC-24
    are all checked here instead.

    A file may hold several blocks (a vendor's old key and its next one):
    every key is decoded, in order. Lossless in both directions:
    `dearmor(enarmor(x)) == x`.
    """
    lines = [ln.strip() for ln in armour.splitlines()]
    decoded, i = [], 0
    while _ARMOUR_HEADER in lines[i:]:
        start = lines.index(_ARMOUR_HEADER, i)
        if _ARMOUR_FOOTER not in lines[start:]:
            raise ValueError("armoured key is cut short (no END line)")
        i = lines.index(_ARMOUR_FOOTER, start)
        decoded.append(_dearmor_block(lines[start + 1:i]))
    if not decoded:
        raise ValueError("not an OpenPGP public key block (no BEGIN/END armour)")
    return b"".join(decoded)


def _dearmor_block(body: list[str]) -> bytes:
    i = 0
    # Optional armour headers ("Version: GnuPG v1"), ended by a blank line.
    while i < len(body) and body[i].strip() and ":" in body[i]:
        i += 1
    while i < len(body) and not body[i].strip():
        i += 1

    payload: list[str] = []
    checksum: str | None = None
    for raw in body[i:]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("="):
            checksum = line[1:]
            break
        payload.append(line)
    if not payload:
        raise ValueError("armoured key has no base64 payload")

    try:
        decoded = base64.b64decode("".join(payload), validate=True)
    except Exception as e:
        raise ValueError(f"armoured key is not valid base64: {e}") from e

    # The checksum line is required by RFC 4880 and optional in RFC 9580, so a
    # key without one is accepted — but one *with* one that disagrees is
    # corrupt, and saying so here is the last chance before it travels.
    if checksum is not None:
        try:
            expected = int.from_bytes(base64.b64decode(checksum, validate=True), "big")
        except Exception as e:
            raise ValueError(f"armour checksum is not valid base64: {e}") from e
        if expected != _crc24(decoded):
            raise ValueError("armour CRC-24 checksum mismatch — the key is corrupt")
    return decoded


def looks_armoured(data: bytes) -> bool:
    return _ARMOUR_HEADER.encode() in data


def _armour_bytes(raw: bytes) -> str:
    """Whichever encoding these bytes are in, return them armoured. Bytes that
    are neither (a login page, a keybox) raise `ValueError`."""
    if looks_armoured(raw):
        return raw.decode("utf-8", errors="replace")
    if not _starts_with_public_key(raw):
        raise ValueError("not an OpenPGP public key")
    return enarmor(raw)


def _starts_with_public_key(raw: bytes) -> bool:
    """Whether the first OpenPGP packet is a public key (tag 6), its tag
    written the old way or the new."""
    return bool(raw) and (raw[0] == 0xC6 or raw[0] & 0xFC == 0x98)


def check_key(raw: bytes) -> None:
    """Raise `ValueError` unless these bytes are a public key, in either encoding."""
    dearmor(_armour_bytes(raw))


def key_stem(name: str) -> str:
    """The name a key's files are written under, less a key file's extension.
    Any other dot is part of the name: `release-2.0` and `release-2.1` are two."""
    stem, dot, ext = name.rpartition(".")
    return stem if dot and stem and ext.lower() in ("gpg", "asc", "key", "pub", "pgp") else name


def url_key_stem(key_url: str) -> str:
    """What sync writes the key fetched from `key_url` as."""
    return key_stem(_stem_for(key_url))


def read_key(path: Path) -> str:
    """Read a key file in either encoding and return it armoured."""
    return _armour_bytes(disk_io.ops.read_bytes(path))


def fetch_key_bytes(url: str, client: httpx.Client) -> bytes:
    """The key exactly as the server sent it."""
    from mmw.core.upstream import fetch_bytes
    return fetch_bytes(url, client)


def fetch_key(url: str, client: httpx.Client) -> str:
    """Fetch a key from a URL in either encoding and return it armoured — the
    add-time equivalent of `read_key()` for a URL instead of a local path.

    Never assume the URL hands back armour: NVIDIA's own install docs (among
    others) hand out a key and then pipe it through `gpg --dearmor`
    themselves, because `signed-by=` wants the binary form, and a vendor is
    just as likely to publish the binary form directly. mmw's `write_key()`
    already emits both `.asc` and `.gpg` from one armoured value, so the only
    work here is fetch-and-normalize — whichever form arrives, this returns
    the same armoured text either way.
    """
    return _armour_bytes(fetch_key_bytes(url, client))


def find_keys(directory: Path) -> dict[str, Path]:
    """Every key file under `directory`, by basename.

    Recursive, because people keep keys in nested trees. Matching is by
    basename, which is what a `Signed-By:` path gives us.
    """
    found: dict[str, Path] = {}
    try:
        for path in sorted(disk_io.ops.rglob(directory, "*")):
            if disk_io.ops.is_file(path) and path.suffix.lower() in (".gpg", ".pgp", ".asc", ".key", ".pub"):
                found.setdefault(path.name, path)
    except OSError:
        pass
    return found


def write_key(mirror_name: str, armour: str, mirror_dir: Path,
              stem: str | None = None) -> KeySyncResult:
    """Write a key that came with the config — no fetch involved.

    **Both encodings are emitted**: `.asc` (armoured) and `.gpg` (binary).
    Importing is a manual step on the airgapped side, and different clients want
    different forms — `apt-key add` and `gpg --import` take armour, while
    `signed-by=` conventionally points at a binary keyring in
    `/usr/share/keyrings/`. Emitting both removes the guess.

    `stem` is the filename the config asked for (`cuda_debian_prod`), so the
    file a client expects is the file it gets.
    """
    dest_dir = mirror_dir / KEYS_DIR / mirror_name
    disk_io.ops.mkdir(dest_dir, parents=True, exist_ok=True)
    result = KeySyncResult(dest_dir=dest_dir)

    stem = key_stem(stem or mirror_name)
    body = armour if armour.endswith("\n") else armour + "\n"
    try:
        binary = dearmor(body)
    except Exception as e:
        result.failed.append(f"{stem}: not a valid armoured key ({e})")
        return result

    for dest, payload in ((dest_dir / f"{stem}.asc", body.encode()),
                          (dest_dir / f"{stem}.gpg", binary)):
        try:
            if disk_io.ops.exists(dest) and disk_io.ops.read_bytes(dest) == payload:
                result.skipped += 1
                continue
            tmp = dest.with_name(dest.name + ".tmp")
            disk_io.ops.write_bytes(tmp, payload)
            disk_io.ops.replace(tmp, dest)          # never leave a half-written key
            result.fetched += 1
        except OSError as e:
            result.failed.append(f"{dest.name}: {e}")

    _write_import_readme(dest_dir)
    return result


def _stem_for(key_url: str) -> str:
    """A filename stem for a fetched key, distinct per URL.

    The last path segment is what a vendor's own docs name, so it reads right
    — `nvidia-spark-repo.gpg`, `3bf863cc.pub`. But plenty of repositories end
    their key URL in a generic word, and two repositories sharing a `label`
    then land in one directory under one stem: the second used to be reported
    as "already present" and silently never fetched. A generic tail gets a
    short digest of the URL appended, which is ugly and unambiguous; a
    rotation of the *same* URL keeps the same stem and correctly overwrites.
    """
    tail = key_url.rstrip("/").rsplit("/", 1)[-1] or "gpgkey"
    stem = tail.rsplit(".", 1)[0] or tail
    if stem.lower() in _GENERIC_KEY_NAMES:
        digest = hashlib.sha256(key_url.encode()).hexdigest()[:8]
        return f"{stem}-{digest}"
    return stem


def sync_custom_key(mirror_name: str, key_url: str, mirror_dir: Path,
                    client: httpx.Client, stem: str | None = None) -> KeySyncResult:
    """Fetch a single GPG key URL into `mirror_dir/keys/{mirror_name}/`.

    Exactly `write_key(fetch_key(...))` — the URL door and the config door
    produce the same files. This used to write the fetched bytes verbatim
    under the URL's last path segment, which meant a key fetched by URL got
    none of the guarantees a key that came with the config gets: no
    normalization to armour, only one encoding instead of both `.asc` and
    `.gpg`, and no validation that the bytes are a key at all. It also
    returned "skipped" whenever the destination existed, so a rotated upstream
    key was never refetched.
    """
    stem = stem or url_key_stem(key_url)
    try:
        raw = fetch_key_bytes(key_url, client)
        armour = _armour_bytes(raw)
    except Exception as e:
        dest_dir = mirror_dir / KEYS_DIR / mirror_name
        disk_io.ops.mkdir(dest_dir, parents=True, exist_ok=True)
        result = KeySyncResult(dest_dir=dest_dir)
        result.failed.append(f"{stem}: {e}")
        return result
    result = write_key(mirror_name, armour, mirror_dir, stem)
    result.raw = raw
    return result
