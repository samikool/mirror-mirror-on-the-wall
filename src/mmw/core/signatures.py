"""Who signed a Release: gpgv, or sqv (what Debian 13 has), over it with the keys mmw has.

Hashes tie an index and its packages to their Release; only the signature
ties the Release to upstream. Sync checks it when it records a point, adopt
when it takes a tree. A verdict is said and kept, never a refusal: keys
rotate, and a mirror may have to run without the new one for a while.
"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from mmw.core import disk_io

VERIFIED = "verified"
UNSIGNED = "not checked (unsigned)"
NO_KEY = "not checked (no key is set for it)"
NO_TOOL = "not checked (neither gpgv nor sqv is installed)"
UNKNOWN_SIGNER = "which isn't among the keys checked"
# What checks a source with no key of its own: the distributions' keys, where
# this machine has them.
DISTRO_KEYRINGS = tuple(Path("/usr/share/keyrings") / name for name in (
    "debian-archive-keyring.gpg", "debian-archive-removed-keys.gpg",
    "debian-archive-keyring.pgp", "debian-archive-removed-keys.pgp",
    "ubuntu-archive-keyring.gpg", "ubuntu-archive-removed-keys.gpg"))
# Which keys and hashes sqv takes: apt's own choice, the first of these there is.
_APT_POLICIES = tuple(map(Path, (
    "/etc/crypto-policies/back-ends/apt-sequoia.config",
    "/var/lib/crypto-config/profiles/current/apt-sequoia.config",
    "/usr/share/apt/default-sequoia.config")))
SENT = " (found on the sending side)"       # ends a far side's mark that came with a bundle
_BEGIN, _END = b"-----BEGIN PGP SIGNED MESSAGE-----", b"-----END PGP SIGNATURE-----"


def keyring_from(keys: list[bytes], into: Path) -> Path:
    """One keyring gpgv reads, from armoured or binary public keys."""
    from mmw.core.keys import dearmor, looks_armoured
    into = Path(into)
    disk_io.ops.mkdir(into.parent, parents=True, exist_ok=True)
    disk_io.ops.write_bytes(into, b"".join(
        dearmor(k.decode("ascii", "replace")) if looks_armoured(k) else k for k in keys))
    return into


def gpgv(keyring: Path, *files: Path) -> tuple[str, str | None]:
    """(verdict, the key that signed it — "uid (fingerprint)" — when verified).
    As apt judges it: one good signature by a key here is enough, whoever else
    signed; a signature that contradicts the file is bad whatever the rest."""
    run = subprocess.run(["gpgv", "--status-fd", "1", "--keyring", str(keyring), *map(str, files)],
                         capture_output=True, timeout=120)
    uids, fprs, unknown, expired, broken = [], [], [], False, False
    for ln in run.stdout.decode(errors="replace").splitlines():
        parts = ln.split(" ", 3)
        if parts[0] != "[GNUPG:]" or len(parts) < 2:
            continue
        # Each good signature: GOODSIG's uid, then VALIDSIG's primary-key fingerprint (its last field).
        if parts[1] == "GOODSIG" and len(parts) == 4:
            uids.append(parts[3])
        elif parts[1] == "VALIDSIG" and len(fprs) < len(uids):
            fields = ln.split()
            fprs.append(fields[-1] if len(fields) >= 12 else fields[2] if len(fields) > 2 else "")
        elif parts[1] == "NO_PUBKEY":
            unknown.append(ln.split()[2])
        elif parts[1] in ("EXPKEYSIG", "REVKEYSIG"):
            expired = True
        elif parts[1] == "BADSIG":
            broken = True
    if uids and not broken:
        who = "; ".join(" ".join(x for x in (u, f"({f})" if f else None) if x)
                        for u, f in zip(uids, fprs + [""] * (len(uids) - len(fprs)))) or None
        return VERIFIED, who
    if broken:
        return "bad: the file isn't what was signed", None
    if expired:
        return "bad: signed by a key that has expired or was revoked", None
    if unknown:
        return f"bad: signed by {', '.join(dict.fromkeys(unknown))}, {UNKNOWN_SIGNER}", None
    lines = [ln for ln in run.stderr.decode(errors="replace").splitlines() if ln.strip()]
    return "bad: " + (lines[-1].removeprefix("gpgv: ") if lines else f"gpgv exit {run.returncode}"), None


def sqv(keyring: Path, *files: Path) -> tuple[str, str | None]:
    """`gpgv`'s answer from sqv, by the policy this machine's apt uses. It
    names signers by fingerprint alone."""
    env = dict(os.environ)
    policy = next((p for p in _APT_POLICIES if disk_io.ops.is_file(p)), None)
    if policy is not None:
        env.setdefault("SEQUOIA_CRYPTO_POLICY", str(policy))
    with tempfile.TemporaryDirectory() as tmp:
        what = (["--signature-file", str(files[0]), str(files[1])] if len(files) == 2
                else ["--cleartext", "--output", str(Path(tmp) / "text"), str(files[0])])
        run = subprocess.run(["sqv", "--keyring", str(keyring), *what], capture_output=True, timeout=120, env=env)
    lines = [ln.strip() for ln in run.stderr.decode(errors="replace").splitlines() if ln.strip()]
    if any("has been manipulated" in ln for ln in lines):
        return "bad: the file isn't what was signed", None
    if run.returncode == 0:
        return VERIFIED, "; ".join(run.stdout.decode().split()) or None
    # A key it has but won't take, before one it hasn't: "Signing key on X is not bound: … because: Y".
    because = [ln.removeprefix("because: ") for ln in lines if ln.startswith("because: ")]
    if because:
        return f"bad: apt here doesn't accept the key or signature: {because[-1]}", None
    unknown = [ln.split()[2].rstrip(",")[-16:] for ln in lines if ln.startswith("Missing key ")]
    if unknown:
        return f"bad: signed by {', '.join(dict.fromkeys(unknown))}, {UNKNOWN_SIGNER}", None
    return "bad: " + (lines[0].removeprefix("Error: ") if lines else f"sqv exit {run.returncode}"), None


def check_release(files: dict[str, bytes], keyring: Path | None) -> tuple[str, str | None]:
    """The verdict on a suite's `InRelease`, `Release` and `Release.gpg` (those
    it has): every signed form must verify, since a client may read either."""
    signed = [("InRelease",)] if "InRelease" in files else []
    if "Release" in files and "Release.gpg" in files:
        signed.append(("Release.gpg", "Release"))
    if not signed:
        return UNSIGNED, None
    if keyring is None:
        return "not checked", None
    inline = files.get("InRelease")
    if inline is not None and not (inline.startswith(_BEGIN) and inline.count(_BEGIN) == 1
                                   and inline.rstrip().endswith(_END)):
        return "bad: InRelease holds text its signature doesn't cover", None
    verify = gpgv if shutil.which("gpgv") else sqv if shutil.which("sqv") else None
    if verify is None:
        return NO_TOOL, None
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in files.items():
            disk_io.ops.write_bytes(Path(tmp) / name, data)
        verdict = None
        for names in signed:
            verdict = verify(keyring, *(Path(tmp) / n for n in names))
            if verdict[0] != VERIFIED:
                return verdict
        return verdict


def is_bad(verdict: str | None) -> bool:
    return bool(verdict) and verdict.startswith("bad")


def is_missed(verdict: str) -> bool:
    """Whether a check there was a key for didn't happen: kept on the point,
    as a bad one is. Not so where nobody set a key: said once, by the sync."""
    return verdict.startswith("not checked") and verdict not in (UNSIGNED, NO_KEY)


def problem(verdict: str) -> str:
    """A verdict that isn't "verified" as one of a point's problems."""
    if not is_bad(verdict):
        return f"signature {verdict}"
    return f"signature doesn't verify — {verdict.removeprefix('bad: ')}"


def source_keys(source, unit, mirror_dir: Path) -> list[bytes] | None:
    """The keys a source says sign it, or None when it names none. One that
    couldn't be fetched is an empty list: named, not here."""
    from mmw.core.keys import KEYS_DIR, url_key_stem
    from mmw.core.upstream import repository_name
    if getattr(source, "gpg_key", None):
        return [source.gpg_key.encode()]
    url = getattr(source, "gpg_key_url", None)
    if not url:
        return None
    path = Path(mirror_dir) / KEYS_DIR / (unit.label or repository_name(unit)) / f"{url_key_stem(url)}.asc"
    return [disk_io.ops.read_bytes(path)] if disk_io.ops.exists(path) else []


def judge(files: dict[str, bytes], keys: list[bytes] | None) -> str:
    """The verdict on a suite's Release files by its source's `keys`, else
    (None) the distributions'. Without a key of its own, a signer nobody here
    knows is "not checked"; with one, so is nothing: unsigned is bad too."""
    if keys == []:
        return "not checked (its key isn't here)"
    named = keys is not None
    if not named:
        keys = [disk_io.ops.read_bytes(p) for p in DISTRO_KEYRINGS if disk_io.ops.exists(p)]
    if not keys:
        return NO_KEY
    try:
        with tempfile.TemporaryDirectory() as tmp:
            verdict, _ = check_release(files, keyring_from(keys, Path(tmp) / "keys.gpg"))
    except (OSError, ValueError, subprocess.SubprocessError) as e:      # a check that can't run decides nothing
        return f"not checked ({e})"
    if named and verdict == UNSIGNED:
        return "bad: it isn't signed, though a key is set for it"
    if not named and verdict.endswith(UNKNOWN_SIGNER):
        return NO_KEY
    return verdict
