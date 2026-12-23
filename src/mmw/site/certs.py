"""The far side's TLS: the operator's CA, recorded by path (the key is never
copied and its passphrase never kept), and a key and certificate per root
for exactly the hostnames that root serves."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from mmw.core import disk_io
from mmw.core.certs import _load_ca
from mmw.site.home import load_site

TRUST = """\
Next: install {crt} — never the key — on every client:
  Ubuntu/Debian:  sudo cp {crt} /usr/local/share/ca-certificates/site-ca.crt && sudo update-ca-certificates
  RHEL/Fedora:    sudo cp {crt} /etc/pki/ca-trust/source/anchors/site-ca.crt && sudo update-ca-trust
  Chrome / VS Code on Linux:  certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n "{name}" -i {crt}
  Firefox:        Settings > Certificates > Authorities > Import
  Windows:        open {crt} > Install > Local Machine > Trusted Root Certification Authorities
  macOS:          sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain {crt}
Keep {key} private and backed up: losing it means re-trusting a new CA everywhere.
Then `mmw site certs` signs every root."""


def _ca_paths(s) -> tuple[Path, Path] | None:
    """Where the CA is: this machine's record (never a root's), or a v1 site's."""
    from mmw.site import recents
    got = recents.ca_paths()
    if got is not None:
        return got
    return (s.ca_cert, s.ca_key) if s is not None and s.ca_cert is not None else None


def load_ca(cert: Path, key: Path, password: bytes | None) -> str:
    """Check the CA (a CA certificate, and its own key) and record where it
    is — on this machine, never in a root. The subject, for people.
    `CAKeyEncrypted` when a passphrase is needed."""
    from mmw.site import recents
    cert, key = Path(cert).resolve(), Path(key).resolve()
    ca_cert, _ca_key = _load_ca(cert, key, password)
    recents.set_ca_paths(cert, key)
    return ca_cert.subject.rfc4514_string()


def make_ca(out: Path, name: str, password: bytes | None) -> tuple[Path, Path]:
    """A new self-signed CA at `out/ca.crt` and `out/ca.key` (0600) — never
    over an existing one."""
    out = Path(out)
    crt, key_path = out / "ca.crt", out / "ca.key"
    if disk_io.ops.exists(crt) or disk_io.ops.exists(key_path):
        raise FileExistsError(f"a CA is already at {out} — a CA is made once; load it instead")
    disk_io.ops.mkdir(out, parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                                         key_cert_sign=True, crl_sign=True, encipher_only=False,
                                         decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    enc = (serialization.BestAvailableEncryption(password) if password else serialization.NoEncryption())
    pem_key = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)
    from mmw.core.certs import write_private_key
    if not write_private_key(key_path, pem_key):
        raise FileExistsError(f"a CA is already at {out} — a CA is made once; load it instead")
    disk_io.ops.write_bytes(crt, cert.public_bytes(serialization.Encoding.PEM))
    return crt, key_path


def show_ca() -> tuple[str, datetime, Path, Path] | None:
    paths = _ca_paths(None)
    if paths is None:
        return None
    cert = x509.load_pem_x509_certificate(disk_io.ops.read_bytes(paths[0]))
    return cert.subject.rfc4514_string(), cert.not_valid_after_utc, *paths


# ── a certificate per root ───────────────────────────────────────────────────

KEY_MADE_HERE = "key-made-here"


class RootCertResult:
    def __init__(self, root: str, hostnames: list[str], action: str, notes: list[str]):
        self.root, self.hostnames, self.action, self.notes = root, hostnames, action, notes


def root_hostnames(root: Path) -> list[str]:
    """The DNS names a root serves: its nginx's `server_name`s."""
    import re
    from mmw.core.publisher.nginx import _dns_name
    conf = Path(root) / "nginx" / "mirror.conf"
    if not disk_io.ops.exists(conf):
        return []
    names: set[str] = set()
    for line in disk_io.ops.read_text(conf).splitlines():
        m = re.match(r"\s*server_name\s+(.+?);", line)
        if m:
            names.update(_dns_name(n) for n in m.group(1).split())
    return sorted(n for n in names if n and n != "_")


def sign_roots(home: Path, *, password: bytes | None, days: int = 730,
               force: bool = False) -> list[RootCertResult]:
    """Give every mounted root a key (kept if it has one), a request for its
    hostnames, and a certificate from the site's CA — unless the one it has
    still fits, covers them and is not about to expire. Then HTTPS follows
    (`https.conf` only once the certificate fits the key)."""
    from mmw.site.lock import SiteLock
    s = load_site(home)
    paths = _ca_paths(s)
    if paths is None:
        raise ValueError("no CA yet — mmw site ca load --cert … --key …, or mmw site ca make --out …")
    for path in paths:
        if not disk_io.ops.exists(path):
            raise FileNotFoundError(f"the CA isn't at {path} any more (moved, or not mounted?)")
    ca_cert, _ca_key = _load_ca(*paths, password)   # wrong passphrase / mismatch: first
    s = s.model_copy(update={"ca_cert": paths[0], "ca_key": paths[1]})
    with SiteLock(home):
        out = [_sign_root(r, ca_cert, s, password, days, force) for r in s.roots]
    if s.name is not None:
        for r in out:
            r.root = s.name                     # a v2 root is called by its own name
    return out


def sign_set(mset, *, password: bytes | None, days: int = 730, force: bool = False) -> list[RootCertResult]:
    """Sign every root of the set that is here. A root over ssh is signed
    only for the hostnames the local roots' maps give it."""
    from mmw.site.mset import LocalRoot
    known: dict[str, set[str]] = {}
    extra: set[str] = set()                  # the network's own, beside its repositories': whichever root serves them
    for r in mset.roots:
        if isinstance(r, LocalRoot):
            extra |= set(r.extra_hosts())
            for host, name in r.hosts_map().items():
                known.setdefault(name, set()).add(host)
    out = []
    for root in mset.roots:
        if isinstance(root, LocalRoot):
            out += root.sign(password=password, days=days, force=force)
        else:
            out += sign_remote(root, password=password, days=days, force=force,
                               allowed=known[root.info.name] | extra if known.get(root.info.name) else None)
    return out


def dns_names(hosts) -> set[str]:
    """The names clients ask for, of what a root holds: a host kept as
    `HOST_PORT` is HOST, and PyPI and VS Code answer under all of theirs."""
    from mmw.providers.pypi.publish import HOSTS as PYPI
    from mmw.providers.vscode.publish import GALLERY_HOST
    from mmw.providers.vscode.publish import HOSTS as VSCODE
    out = set()
    for h in hosts:
        head, sep, tail = h.rpartition("_")
        out.add(head if sep and tail.isdigit() else h)
        if h in PYPI:
            out |= set(PYPI)
        if h in VSCODE or GALLERY_HOST.fullmatch(h):
            out |= set(VSCODE)
    return out


def _issued_by(leaf, ca_cert) -> bool:
    """Whether this very CA signed `leaf`: its key, not only its name (every
    CA mmw makes for a network has the same one)."""
    try:
        leaf.verify_directly_issued_by(ca_cert)
        return True
    except (ValueError, TypeError, InvalidSignature):
        return False


def _good(tls: Path, hosts: list[str], ca_cert) -> bool:
    """The certificate there still fits, covers `hosts`, isn't about to
    expire — and is the site CA's."""
    from mmw.core.certs import check_cert
    try:
        if check_cert(tls, hosts):
            return False
        leaf = x509.load_pem_x509_certificates(disk_io.ops.read_bytes(tls / "mirror.crt"))[0]
    except (ValueError, OSError):
        return False                                   # unreadable: sign a good one
    return _issued_by(leaf, ca_cert)


def _sign_root(r, ca_cert, s, password, days, force) -> "RootCertResult":
    from mmw.core.certs import sign_csr
    from mmw.core.served_tree import https_state
    hosts, notes, csr, action = prepare_csr(r, ca_cert, force)
    if action in ("not mounted", "no hostnames"):
        return RootCertResult(r.name, [], action, [])
    if csr is not None:
        sign_csr(Path(r.path) / ".mmw" / "tls" / "mirror.csr", s.ca_cert, s.ca_key, days=days, password=password)
        action = "signed"
    return RootCertResult(r.name, hosts, action, notes + https_state(str(r.path)))


def prepare_csr(r, ca_cert, force: bool) -> tuple[list[str], list[str], bytes | None, str]:
    """A root's half of signing, run where the root is: its key (kept, or
    made here — never moved), a request for its hostnames; (hosts, notes,
    the request PEM or None when the certificate there still fits, action)."""
    from mmw.core.certs import generate_key_and_csr
    root = Path(r.path)
    if not disk_io.ops.is_dir(root / ".mmw" / "store"):
        return [], [], None, "not mounted"
    hosts = root_hostnames(root)
    if not hosts:
        return [], [], None, "no hostnames"
    tls = root / ".mmw" / "tls"
    if disk_io.ops.is_symlink(tls):
        raise ValueError(f"{tls} is a symlink — refusing to write a private key through it")
    disk_io.ops.mkdir(tls, parents=True, exist_ok=True)
    disk_io.ops.chmod(tls, 0o700)
    notes = []
    if disk_io.ops.exists(tls / "mirror.key") and not disk_io.ops.exists(tls / KEY_MADE_HERE):
        for name in ("mirror.key", "mirror.crt", "mirror.csr"):
            disk_io.ops.unlink(tls / name, missing_ok=True)
        notes.append("replaced the key that came over in an older bundle with one made here")
    _key, _cnf, csr = generate_key_and_csr(hosts, tls)
    disk_io.ops.write_text(tls / KEY_MADE_HERE, "mirror.key was made on this side\n")
    if not force and _good(tls, hosts, ca_cert):
        return hosts, notes, None, "kept"
    return hosts, notes, disk_io.ops.read_bytes(csr), "needs"


def install_cert(r, pem: bytes) -> list[str]:
    """A root's other half: the signed certificate in place, HTTPS to match."""
    from mmw.core.served_tree import https_state
    root = Path(r.path)
    disk_io.ops.atomic_write(root / ".mmw" / "tls" / "mirror.crt", pem)
    return https_state(str(root))


def sign_remote(root, *, password: bytes | None, days: int, force: bool,
                allowed: set[str] | None = None) -> list[RootCertResult]:
    """Sign an ssh root: its key and request are made there; only the request
    comes here, and only the certificate goes back. The CA key never moves."""
    import tempfile
    from mmw.core.certs import sign_csr
    paths = _ca_paths(None)
    if paths is None:
        raise ValueError("no CA yet — mmw site ca load --cert … --key …, or mmw site ca make --out …")
    for path in paths:
        if not disk_io.ops.exists(path):
            raise FileNotFoundError(f"the CA isn't at {path} any more (moved, or not mounted?)")
    _load_ca(*paths, password)                       # wrong passphrase / mismatch: first
    got = root._call("csr", *(["--force"] if force else []), input=disk_io.ops.read_bytes(paths[0]))
    hosts, notes, action = got["hosts"], got["notes"], got["action"]
    if got.get("csr"):
        # The remote's request asks for names; it gets only the ones this
        # machine knows it serves (another root's map, not its own word).
        req = x509.load_pem_x509_csr(got["csr"].encode())
        try:
            asked = set(req.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                        .get_values_for_type(x509.DNSName))
        except x509.ExtensionNotFound:
            asked = set()
        cn = [a.value for a in req.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
        asked |= set(cn)
        allowed = dns_names(allowed if allowed is not None else {*root.hostnames(), *_extra(root)})
        if not asked or not asked <= allowed:
            raise ValueError(f"{root.info.name} asked for a certificate for hostnames it doesn't serve: "
                             f"{', '.join(sorted(asked - allowed)) or '(none)'} — not signed")
        with tempfile.TemporaryDirectory() as tmp:
            csr = Path(tmp) / "mirror.csr"
            disk_io.ops.write_text(csr, got["csr"])
            sign_csr(csr, paths[0], paths[1], days=days, password=password)
            pem = disk_io.ops.read_bytes(Path(tmp) / "mirror.crt")
        notes = notes + root._call("cert", input=pem)["notes"]
        action = "signed"
    return [RootCertResult(root.info.name, hosts, action, notes)]


def _extra(root) -> list[str]:
    get = getattr(root, "extra_hosts", None)
    return get() if get is not None else []


HTTPS_FIX = "re-sign: mmw site certs"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def https_status(root: Path, now: datetime | None = None) -> str:
    """How a root serves HTTPS, in the words `mmw site roots` and the TUI's
    Serving section both use: "signed by <CA>, until <date>", "expiring
    <date>" (within 30 days) or "expired <date>" — those two with the fix —
    "off" (plain HTTP only), or "certificate unreadable: <why>". Never raises."""
    from mmw.core.certs import EXPIRY_WARNING
    from mmw.core.served_tree import HTTPS_CONF
    tls = Path(root) / ".mmw" / "tls"
    try:
        if not disk_io.ops.exists(tls / "mirror.crt"):
            return "off — no certificate, plain HTTP only"
        certs = x509.load_pem_x509_certificates(disk_io.ops.read_bytes(tls / "mirror.crt"))
        leaf = certs[0]
        until = leaf.not_valid_after_utc
        in_use = disk_io.ops.is_file(tls / HTTPS_CONF)
    except (ValueError, OSError, IndexError) as e:
        return f"certificate unreadable: {e}"
    left = until - (now or _now())
    if left <= timedelta(0):
        return f"expired {until:%Y-%m-%d} — {HTTPS_FIX}"
    if left <= EXPIRY_WARNING:
        return f"expiring {until:%Y-%m-%d} — {HTTPS_FIX}"
    if not in_use:
        return "off — its certificate isn't in use, plain HTTP only: mmw site certs"
    names = leaf.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
    ca = str(names[0].value) if names else leaf.issuer.rfc4514_string()
    return f"signed by {ca}, until {until:%Y-%m-%d}"


def tls_notes(home: Path) -> list[str]:
    """Per root: a certificate that no longer covers what the root serves, a
    root serving hostnames with no certificate while others have one (or a
    CA is loaded), HTTPS on or off to match. Never raises: a bad file is a
    note."""
    from mmw.core.certs import check_cert
    from mmw.core.served_tree import https_state
    s = load_site(home)
    roots = [r for r in s.roots if disk_io.ops.is_dir(Path(r.path) / ".mmw" / "store")]
    signed = {r.name for r in roots if disk_io.ops.exists(Path(r.path) / ".mmw" / "tls" / "mirror.crt")}
    paths = _ca_paths(s)
    in_use = bool(signed) or paths is not None
    try:
        ca_cert = x509.load_pem_x509_certificate(disk_io.ops.read_bytes(paths[0])) if paths is not None else None
    except (ValueError, OSError):
        ca_cert = None                                 # not mounted here now: nothing to compare with
    notes = []
    for r in roots:
        root, name = Path(r.path), s.name or r.name      # a v2 root is called by its own name
        tls = root / ".mmw" / "tls"
        try:
            hosts = root_hostnames(root)
            if r.name not in signed:
                if in_use and hosts:
                    notes.append(f"{name}: no certificate yet for {len(hosts)} hostname(s) — mmw site certs")
                continue
            leaf = x509.load_pem_x509_certificates(disk_io.ops.read_bytes(tls / "mirror.crt"))[0]
            if ca_cert is not None and not _issued_by(leaf, ca_cert):
                notes.append(f"{name}: its certificate is from another CA than the one loaded here "
                             f"({paths[0]}) — clients that trust only that one refuse it: mmw site certs")
            for problem in check_cert(tls, hosts):
                notes.append(f"{name}: {problem.replace('re-sign', 'mmw site certs')}")
            notes.extend(f"{name}: {n}" for n in https_state(str(root)) if "re-sign:" not in n)
        except (ValueError, OSError) as e:
            notes.append(f"{name}: its certificate or key can't be read ({e}) — mmw site certs")
    return notes


def collect_certs(roots: list[tuple[str, Path]], network: str, out: Path, settings=None) -> list[str]:
    """For a proxy in front of the mirror (Nginx Proxy Manager): each signed
    root's certificate and key as `NETWORK-ROOT.crt` / `.key` (0600), and the
    CA's `ca.crt`, in `out`. A root not signed yet is skipped. The names
    written. `settings`: a site's own (an older site records its CA there)."""
    import shutil
    ca = _ca_paths(settings)
    if ca is None:
        raise ValueError("no CA yet — mmw site ca load --cert … --key …, or mmw site ca make --out …")
    out = Path(out)
    disk_io.ops.mkdir(out, parents=True, exist_ok=True)
    written = []
    for name, path in roots:
        tls = Path(path) / ".mmw" / "tls"
        if not (disk_io.ops.exists(tls / "mirror.crt") and disk_io.ops.exists(tls / "mirror.key")):
            continue
        stem = f"{network}-{name}"
        shutil.copyfile(tls / "mirror.crt", out / f"{stem}.crt")
        dest = out / f"{stem}.key"
        disk_io.ops.unlink(dest, missing_ok=True)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as w:
            w.write(disk_io.ops.read_bytes(tls / "mirror.key"))
        written += [f"{stem}.crt", f"{stem}.key"]
    shutil.copyfile(ca[0], out / "ca.crt")
    return sorted(written + ["ca.crt"])
