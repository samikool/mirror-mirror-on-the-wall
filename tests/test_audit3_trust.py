"""Audit round 3, group B: what mmw vouches for — signatures, yanked and
malicious packages, certificates."""
import httpx
import pytest

from mmw.core import config
from mmw.core.pool import Pool
from mmw.core.publisher import publish_network
from mmw.core.publisher.bundle import bundle_network
from mmw.core.repository_points import current_repository_points
from test_provider_points import _cfg, _net, _record
from test_pypi_publish import _src, _sync


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


# ── a yanked release is news, though no file comes or goes ──────────────────

def _yank(up, name, why):
    project = up.projects[name]
    project["serial"] += 1000
    for f in project["files"]:
        f["yanked"] = why


def test_a_yank_alone_is_sent_once_and_bundled_as_published(tmp_path, up):
    from test_deployment_parity import _apply
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    md = cfg.settings.mirror_dir

    def day():
        _sync(cfg)
        _record(cfg)
        with Pool(md, read_only=True) as pool:
            return current_repository_points(pool, "pypi")
    first = day()
    bundle_network(lab, cfg, md)
    with pytest.raises(ValueError, match="nothing to send"):
        bundle_network(lab, cfg, md)
    _yank(up, "pysocks", "CVE-2026-1")
    second = day()
    assert second != first
    publish_network(lab, cfg, md)
    sent = bundle_network(lab, cfg, md)                             # was: nothing to send
    assert not sent.errors
    with pytest.raises(ValueError, match="nothing to send"):        # and once is enough
        bundle_network(lab, cfg, md)
    whole = _apply(lab, bundle_network(lab, cfg, md, full=True).out_path, tmp_path / "applied")

    def pages(root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / "pypi-data").rglob("*")
                if p.is_file()}
    assert pages(whole) == pages(lab.root)


def test_a_yank_shows_as_its_own_point_in_history(tmp_path, up):
    from mmw.commands.history import prepare
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    for why in (False, "CVE-2026-1"):
        _yank(up, "pysocks", why)
        _sync(cfg)
        _record(cfg)
    assert len([r for r in prepare(cfg) if r.repo == "pypi"]) == 2


def test_what_an_older_mmw_sent_counts_as_there(tmp_path, up):
    """An older mmw noted a sent slice by its files alone. With a yanked file in it the point goes once
    more — its pages may never have arrived — and its packages don't."""
    from mmw.site.tracks import content_ident
    from mmw.core.repository_points import files_for_settings
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    md = cfg.settings.mirror_dir
    _sync(cfg)
    _yank(up, "pysocks", "CVE-2026-1")
    _sync(cfg)
    _record(cfg)
    bundle_network(lab, cfg, md)
    with Pool(md) as pool:
        (pid,) = current_repository_points(pool, "pypi")
        old = content_ident(files_for_settings(pool, pid, pool.settings_at("lab", "99999999T999999Z")))
        pool._conn.execute("UPDATE sent_slices SET files = ? WHERE point = ?", (old, pid))
        pool._conn.commit()
    assert bundle_network(lab, cfg, md).sent == 0
    with pytest.raises(ValueError, match="nothing to send"):
        bundle_network(lab, cfg, md)


# ── the malicious list: the last good one stands in for one that can't be read ──

LIST = "main.vscode-cdn.net/extensions/marketplace.json"


@pytest.fixture
def market(monkeypatch):
    """`market["list"]`: what the CDN answers for the malicious list."""
    from mmw.providers.vscode import provider as prov
    from vscode_fakes import FakeUpstream
    up, answer = FakeUpstream(), {"list": httpx.Response(200, json={"malicious": ["MS-Python.debugpy"]})}

    def handler(request):
        return answer["list"] if str(request.url).endswith(LIST) else up(request)
    monkeypatch.setattr(prov, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(prov, "WORKBENCH_URLS", ())
    answer["client"] = lambda **_kw: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return answer


def _code(**kw):
    return config.VscodeSource(provider="vscode", kinds=["extensions"], platforms=["linux-x64"],
                               extensions=config.ExtensionSelection(ids=["ms-python.python", "ms-python.debugpy"]), **kw)


def _held_list(md, body, tmp_path):
    """The pool holds `body` as the malicious list a sync stored."""
    import hashlib

    from mmw.core.pool import KIND_META
    from mmw.providers import get_provider
    unit = next(u for u in get_provider("vscode").expand(_code()) if "platform" not in u.dims)
    with Pool(md) as pool:
        cs = hashlib.sha256(body).hexdigest()
        pool.add(body, cs, "sha256", "marketplace.json", len(body))
        pool.reconcile_refs(unit.name, [(cs, LIST, KIND_META)], source=unit.source)
        pool.record_mirror(unit)


def _resolve(md):
    from mmw.providers import get_provider
    from mmw.providers.base import ResolveContext
    src, prov = _code(), get_provider("vscode")
    r = prov.resolve(src, context=ResolveContext(mirror_dir=md))
    unit = next(u for u in r.mirrors if "platform" not in u.dims)
    meta = {m.repo_path: m for m in prov._fetch_extensions(unit, None)[1]}
    return r, set(prov.catalog[src.identity]), meta.get(LIST)


BAD_ANSWERS = [httpx.Response(404), httpx.Response(200, content=b"<html>login</html>"),
               httpx.Response(200, json={"malicious": "all"}), httpx.Response(200, json=[])]


@pytest.mark.parametrize("answer", BAD_ANSWERS)
def test_the_last_good_malicious_list_still_filters(tmp_path, market, answer):
    good = b'{"malicious": ["ms-python.debugpy"]}'
    _held_list(tmp_path, good, tmp_path)
    market["list"] = answer
    r, chosen, stored = _resolve(tmp_path)
    assert "ms-python.debugpy" not in chosen and "ms-python.python" in chosen
    assert any("the last one that could be read" in e for e in r.errors)     # exit 1
    assert stored.content == good                                            # and it stays the one served


@pytest.mark.parametrize("answer", BAD_ANSWERS)
def test_a_first_malicious_list_that_cant_be_read_is_an_error_and_not_stored(tmp_path, market, answer):
    market["list"] = answer
    r, chosen, stored = _resolve(tmp_path)
    assert any("no list to go by" in e for e in r.errors)
    assert stored is None and chosen


def test_the_malicious_list_read_is_the_one_stored(tmp_path, market):
    r, chosen, stored = _resolve(tmp_path)
    assert not r.errors and "ms-python.debugpy" not in chosen and b"debugpy" in stored.content


# ── a signature file that can't be read for a moment is a failed fetch ──────

S3_MISSING = b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"


class _Upstream:
    """What upstream answers for each file name; 404 for the rest."""

    def __init__(self, **answers):
        self.answers = {k.replace("_", "."): v for k, v in answers.items()}

    def get(self, url):
        answer = self.answers.get(url.rsplit("/", 1)[-1], 404)
        if isinstance(answer, Exception):
            raise answer
        code, body = answer if isinstance(answer, tuple) else (200, answer) if isinstance(answer, bytes) else (answer, b"")
        return httpx.Response(code, content=body)

    head = get


def _apt_files(client):
    from mmw.core.release_snapshots import fetch_release_files
    return fetch_release_files(client, "http://up.test/debian/dists/noble")


def _flat_files(client):
    from types import SimpleNamespace

    from mmw.providers import get_provider
    return get_provider("apt-flat").fetch_metadata(SimpleNamespace(fetch_url=lambda: "http://up.test/flat"), client)


@pytest.mark.parametrize("read", [_apt_files, _flat_files])
@pytest.mark.parametrize("broken", [
    dict(InRelease=503, Release=b"Suite: x\n", Release_gpg=503),
    dict(InRelease=503, Release=b"Suite: x\n", Release_gpg=b"sig"),
    dict(InRelease=b"Suite: x\n", Release=b"Suite: x\n", Release_gpg=httpx.ReadTimeout("slow")),
    dict(InRelease=403, Release=b"Suite: x\n")])
def test_a_signature_that_cant_be_read_fails_the_suite(read, broken):
    with pytest.raises(RuntimeError, match="nothing was changed"):
        read(_Upstream(**broken))


@pytest.mark.parametrize("read", [_apt_files, _flat_files])
@pytest.mark.parametrize("missing", [404, 410, (403, S3_MISSING)])
def test_a_signature_upstream_doesnt_have_is_left_out(read, missing):
    got = read(_Upstream(InRelease=missing, Release=b"Suite: x\n", Release_gpg=missing))
    assert [f.repo_path.rsplit("/", 1)[-1] for f in got] == ["Release"]


def test_a_flat_repository_without_a_release_is_still_one():
    assert [f.repo_path for f in _flat_files(_Upstream(Packages=b"Package: x\nFilename: x.deb\n"))] == ["Packages"]


# ── what was adopted into a root over ssh is asked there ────────────────────

@pytest.fixture
def far(tmp_path, monkeypatch):
    """A root over (fake) ssh holding a tree adopted with no key, from `www`."""
    import os
    import sys
    from pathlib import Path

    from mmw.site import home as H
    from mmw.site import recents, ssh
    from test_site_adopt_ssh import FAKE
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("PATH", f"{FAKE}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    ssh.forget_checked()
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    return root.resolve()


def _site(*args):
    from typer.testing import CliRunner

    from mmw import cli
    return CliRunner().invoke(cli.app, ["site", *map(str, args)])


def _signed_tree(tmp_path, tamper=False):
    from apt_tree import make_tree
    from mmw.core.signing import Keyring
    ring = Keyring(tmp_path / "upstream-keys")
    ring.generate("up")
    www = tmp_path / "www"
    make_tree(www / "debian", sign_with=(ring, "up"))
    if tamper:
        f = www / "debian/dists/bookworm/InRelease"
        f.write_bytes(f.read_bytes().replace(b"Origin: Debian", b"Origin: Debiam"))
    (tmp_path / "up.asc").write_text(ring.public_armor("up"))
    return www, tmp_path / "up.asc"


@pytest.mark.parametrize("tamper", [False, True])
def test_check_signatures_checks_a_root_over_ssh(far, tmp_path, tamper):
    www, key = _signed_tree(tmp_path, tamper)
    at = f"farhost:{far}"
    assert _site("adopt", f"farhost:{www}", "--root", at, "--as", "deb.debian.org/debian", "--yes").exit_code == 0
    r = _site("check-signatures", "--root", at)
    assert r.exit_code == 1 and "no key to check with" in r.output        # not "nothing to check"
    r = _site("check-signatures", "--root", at, "--key", key)
    assert ("bad: the file isn't what was signed" if tamper else "verified") in r.output, r.output
    assert r.exit_code == int(tamper) and "nothing to check" not in r.output
    status = _site("status", "--root", at).output
    assert "signature not checked" not in status and ("signature bad" in status) == tamper


def test_adopted_lists_and_removes_over_ssh(far, tmp_path):
    www, _key = _signed_tree(tmp_path)
    at = f"farhost:{far}"
    _site("adopt", f"farhost:{www}", "--root", at, "--as", "deb.debian.org/debian", "--yes")
    r = _site("adopted", "--root", at)
    assert r.exit_code == 0 and f"farhost:{www / 'debian'}" in r.output, r.output
    assert _site("adopted", "--root", at, "--remove", f"farhost:{far}", "--yes").exit_code == 1
    r = _site("adopted", "--root", at, "--remove", f"farhost:{www / 'debian'}", "--yes")
    assert r.exit_code == 0 and not (www / "debian").exists() and far.exists(), r.output
    assert "no adopted trees left" in _site("adopted", "--root", at).output


@pytest.mark.parametrize("command", [("check-signatures",), ("adopted",)])
def test_an_older_mmw_over_ssh_is_said_not_taken_for_nothing(far, monkeypatch, command):
    from mmw.site import sshroot

    def old(host, verb, path, *args, **kw):
        if verb in ("check-signatures", "originals"):
            raise ValueError(f"unknown verb {verb!r} (protocol 3)")
        return real(host, verb, path, *args, **kw)
    real = sshroot._call
    monkeypatch.setattr(sshroot, "_call", old)
    r = _site(*command, "--root", f"farhost:{far}")
    assert r.exit_code == 1 and "older" in r.output and "--install" in r.output


@pytest.mark.parametrize("what", ["signatures", "adopted"])
def test_the_tui_asks_a_root_over_ssh_too(far, tmp_path, what):
    import asyncio

    from textual.widgets import DataTable, Input

    from mmw.site.mset import open_set
    from mmw.tui.site.app import SiteApp
    from waiting import until
    www, key = _signed_tree(tmp_path)
    at = f"farhost:{far}"
    _site("adopt", f"farhost:{www}", "--root", at, "--as", "deb.debian.org/debian", "--yes")

    async def go():
        app = SiteApp(open_set([at]))
        async with app.run_test(size=(140, 45)) as pilot:
            await pilot.press("3")
            await until(pilot, lambda: hasattr(app.screen, "action_adopted"))
            if what == "adopted":
                app.screen.action_adopted()
                await until(pilot, lambda: app.screen.query("#adopted-table"))
                assert str(www / "debian") in str(app.screen.query_one("#adopted-table", DataTable).get_row_at(0)[0])
                return
            app.screen.action_check_signatures()
            await until(pilot, lambda: app.screen.query("#sig-key"))
            app.screen.query_one("#sig-key", Input).value = str(key)
            # Read on the disk: over ssh one status starts mmw fourteen times.
            assert "signature not checked" in _site("status", "--root", far).output
            app.screen.query_one("#btn-sig-go").press()
            await until(pilot, lambda: "signature not checked" not in _site("status", "--root", far).output)
    asyncio.run(go())


# ── sqv, where there is no gpgv (Debian 13) ─────────────────────────────────

FPR = "8CC06F840FCD32271613771D70F59FCA03A0F8D6"
SQV = [         # what sqv 1.3.0 of trixie printed for each: (exit, stdout, stderr, verdict)
    (0, FPR + "\n", "", "verified"),
    (0, FPR + "\n", "Missing key 79A8E1510A6AB84C1F4F8DBA2FE4B1DBA2F37A12, which is needed to verify signature.\n",
     "verified"),
    (1, "", f"Missing key {FPR}, which is needed to verify signature.\n",
     "bad: signed by 70F59FCA03A0F8D6, which isn't among the keys checked"),
    (1, "", "Verifying signature:\n           Message has been manipulated\n", "bad: the file isn't what was signed"),
    (0, FPR + "\n", "Verifying signature:\n           Message has been manipulated\n",
     "bad: the file isn't what was signed"),
    (1, "", f"Signing key on {FPR} is not bound:\n           Policy rejected asymmetric algorithm\n"
     "  because: RSA1024 is not considered secure since 2014-02-01T00:00:00Z\n",
     "bad: apt here doesn't accept the key or signature: RSA1024 is not considered secure since 2014-02-01T00:00:00Z"),
]


@pytest.fixture
def tools(monkeypatch):
    """`tools(…)`: the only signature checkers this machine has."""
    import shutil

    from mmw.core import signatures
    real = shutil.which

    def only(*names):
        monkeypatch.setattr(signatures.shutil, "which",
                            lambda n, *a, **k: (f"/usr/bin/{n}" if n in names else None)
                            if n in ("gpgv", "sqv") else real(n, *a, **k))
    return only


@pytest.mark.parametrize("code,out,err,verdict", SQV)
def test_sqv_answers_as_gpgv_does(tmp_path, monkeypatch, tools, code, out, err, verdict):
    from types import SimpleNamespace

    from mmw.core import signatures
    tools("sqv")
    ran = []
    monkeypatch.setattr(signatures.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(
        returncode=code, stdout=out.encode(), stderr=err.encode()))
    got = signatures.check_release({"Release": b"x", "Release.gpg": b"y"}, tmp_path / "ring.gpg")
    assert got == (verdict, FPR if verdict == "verified" else None)
    assert ran[0][0] == "sqv" and "--signature-file" in ran[0]


def test_a_check_that_couldnt_run_stays_on_the_point(tmp_path, monkeypatch, tools, capsys):
    """Said by the sync, and after that by history, verify, the bundle and its preview — until it can run."""
    from mmw.commands import bundle, history
    from mmw.commands import verify as verify_cmd
    from mmw.core.transfer_ranges import preview_transfer
    from test_upstream_trust import Mirror
    m = Mirror(tmp_path, monkeypatch)
    try:
        tools()
        assert m.sync() == 0
        assert "neither gpgv nor sqv is installed" in capsys.readouterr().err
        (row,) = history.prepare(m.cfg)
        assert "unchecked" in row.marks and "signature not checked" in history.describe(m.cfg, (row,))
        assert verify_cmd.run(tmp_path, points=True) == 1
        assert "signature not checked" in capsys.readouterr().out
        assert any("signature not checked" in w for w in
                   preview_transfer(m.cfg.networks[0], m.cfg.settings.mirror_dir, cfg=m.cfg).warnings)
        assert bundle.run(tmp_path, network="lab", out=tmp_path / "out") == 0
        assert "signature not checked" in "".join(capsys.readouterr())
        tools("gpgv")
        assert m.sync() == 0
        assert not any("unchecked" in marks for marks in m.marks())
        tools()                                                    # gone again: what was found stands
        assert m.sync() == 0
        assert not any("unchecked" in marks for marks in m.marks())
    finally:
        m.up.close()


# ── a new CA is used, whatever its name ─────────────────────────────────────

def _verifies(root, ca):
    from cryptography import x509
    leaf = x509.load_pem_x509_certificates((root / ".mmw/tls/mirror.crt").read_bytes())[0]
    try:
        leaf.verify_directly_issued_by(x509.load_pem_x509_certificate((ca / "ca.crt").read_bytes()))
        return True
    except Exception:  # noqa: BLE001 — a wrong name, or a wrong key
        return False


@pytest.fixture
def signed_root(tmp_path):
    """A root signed by the first of two CAs that have one name."""
    from mmw.site import certs as C
    from mmw.site.home import init_root
    root = tmp_path / "srv"
    home = init_root(root, name="main", set_id="s1", network="oak")
    (root / "nginx").mkdir(exist_ok=True)
    (root / "nginx/mirror.conf").write_text("server_name deb.debian.org;\n")
    for n in ("ca1", "ca2"):
        C.make_ca(tmp_path / n, "oak mmw CA", None)
    C.load_ca(tmp_path / "ca1/ca.crt", tmp_path / "ca1/ca.key", None)
    assert [r.action for r in C.sign_roots(home, password=None)] == ["signed"]
    assert [r.action for r in C.sign_roots(home, password=None)] == ["kept"]
    return home, root


def test_a_new_ca_of_the_same_name_signs_again(signed_root, tmp_path):
    from mmw.site import certs as C
    home, root = signed_root
    assert not any("another CA" in n for n in C.tls_notes(home))
    C.load_ca(tmp_path / "ca2/ca.crt", tmp_path / "ca2/ca.key", None)
    assert any("another CA" in n and "mmw site certs" in n for n in C.tls_notes(home))   # said until it is
    assert [r.action for r in C.sign_roots(home, password=None)] == ["signed"]
    assert _verifies(root, tmp_path / "ca2") and not _verifies(root, tmp_path / "ca1")
    assert not any("another CA" in n for n in C.tls_notes(home))
    assert [r.action for r in C.sign_roots(home, password=None)] == ["kept"]


# ── signing keys newer apts refuse are said when they come in, and listed ───

def _gpg_key(tmp_path, name, algo, *options, subkey=None):
    """An armoured private key as some other tool might have made it."""
    import subprocess
    gh = tmp_path / f"gh-{name}"
    gh.mkdir(mode=0o700)

    def g(*args):
        return subprocess.run(["gpg", "--homedir", str(gh), "--batch", "--yes", "--pinentry-mode", "loopback",
                               "--passphrase", "", "--allow-weak-key-signatures", *options, *args],
                              capture_output=True, text=True)
    made = g("--quick-gen-key", f"{name} <{name}@example.com>", algo, "sign", "never")
    if made.returncode:
        pytest.skip(f"this gpg makes no {algo}: {made.stderr[-200:]}")
    if subkey:
        fpr = next(ln.split(":")[9] for ln in g("--with-colons", "--list-keys").stdout.splitlines()
                   if ln.startswith("fpr"))
        g("--quick-add-key", fpr, subkey, "sign", "never")
    return g("--armor", "--export-secret-keys").stdout


KEYS = [        # (algorithm, options, subkey) → what trixie's sqv says of it, in our words
    ("ed25519", (), None, None), ("nistp256", (), None, None), ("rsa3072", (), None, None),
    ("rsa2048", (), None, "until 2030-02-01"), ("rsa1536", (), None, "RSA 1536 is too short"),
    ("dsa2048", (), None, "DSA"), ("brainpoolP256r1", (), None, "brainpoolP256r1"),
    ("rsa3072", ("--cert-digest-algo", "SHA1"), None, "uses SHA1"),
    ("rsa3072", (), "rsa1536", "RSA 1536 is too short")]


@pytest.mark.parametrize("algo,options,subkey,says", KEYS)
def test_an_imported_key_newer_clients_refuse_is_said(tmp_path, algo, options, subkey, says, capsys):
    from mmw.commands import signing_key
    from mmw.core.signing import Keyring
    armor = tmp_path / "k.asc"
    armor.write_text(_gpg_key(tmp_path, "k", algo, *options, subkey=subkey))
    ring = Keyring(tmp_path / "m")
    assert signing_key.import_(tmp_path, "mine", armor, keyring=ring) == 0        # taken all the same
    said = capsys.readouterr().err
    assert (says in said) if says else not said, said
    assert signing_key.list_(tmp_path, keyring=ring) == 0
    listed = capsys.readouterr().out
    assert "mine" in listed and ((says in listed) if says else "⚠" not in listed)


def test_a_carried_weak_key_is_said_on_the_far_side(tmp_path):
    from mmw.core.signing import Keyring
    ring = Keyring(tmp_path / "m")
    try:
        said = ring.import_carried("lab", _gpg_key(tmp_path, "k", "rsa2048"))
    finally:
        ring.stop_agent()
    assert "imported from the bundle" in said and "2030-02-01" in said


def test_the_signing_keys_page_shows_a_weak_key(tmp_path):
    import asyncio

    from textual.widgets import Label

    from mmw.core.signing import Keyring
    from mmw.tui.app import MmwApp
    from mmw.tui.signing_keys import SigningKeysPage
    from waiting import until
    ring = Keyring(tmp_path / "m")
    ring.import_armored(_gpg_key(tmp_path, "k", "rsa2048"), "old")
    ring.stop_agent()

    async def go():
        app = MmwApp(None, tmp_path)
        async with app.run_test(size=(140, 45)) as pilot:
            page = SigningKeysPage(keyring_root=tmp_path / "m", in_use=lambda _n: [])
            app.push_screen(page)
            await until(pilot, lambda: any("2030-02-01" in str(x.render()) for x in page.query(Label)))
    asyncio.run(go())


def test_a_renewed_key_imports_again_under_its_name(tmp_path):
    """What the SHA-1 warning tells people to do works."""
    import subprocess

    from mmw.core.signing import Keyring, SigningError
    ring = Keyring(tmp_path / "m")
    old = _gpg_key(tmp_path, "k", "rsa3072", "--cert-digest-algo", "SHA1")
    key = ring.import_armored(old, "lab")
    (why,) = ring.weaknesses()["lab"]
    home = ["gpg", "--homedir", str(tmp_path / "gh-k"), "--batch", "--pinentry-mode", "loopback", "--passphrase", ""]
    subprocess.run([*home, *why.split("(gpg ", 1)[1].split(")", 1)[0].split()], check=True, capture_output=True)
    renewed = subprocess.run([*home, "--armor", "--export-secret-keys"], capture_output=True, text=True).stdout
    try:
        assert ring.import_armored(renewed, "lab") == key and not ring.weaknesses()
        with pytest.raises(SigningError, match="already exists"):          # another key never takes its name
            ring.import_armored(_gpg_key(tmp_path, "other", "ed25519"), "lab")
    finally:
        ring.stop_agent()


# ── a bad upstream signature is said where the work is, not only in a toast ─

@pytest.fixture
def stranger(tmp_path, monkeypatch):
    """A mirror whose upstream now signs with a key nobody named."""
    from test_upstream_trust import Mirror
    m = Mirror(tmp_path, monkeypatch)
    m.publish("6.6", signer="mallory")
    yield m
    m.up.close()


SAYS = "signature doesn't verify"


def test_publish_says_a_bad_signature_each_time(stranger, tmp_path, capsys):
    from mmw.commands import publish
    m = stranger
    m.sync()
    capsys.readouterr()
    for args in ({}, {}, {"dry_run": True}, {"network": "lab", "as_of": "2022-04-23"}):
        assert publish.run(tmp_path, **args) == 0                        # a warning, never a refusal
        assert capsys.readouterr().err.count(SAYS) == 1, args
    m.publish("7", date="Sat, 23 Apr 2022 10:00:00 UTC")                 # rightly signed again
    m.sync()
    capsys.readouterr()
    assert publish.run(tmp_path) == 0 and SAYS not in capsys.readouterr().err


def test_the_tui_keeps_a_bad_signature_on_its_pages(stranger, tmp_path):
    import asyncio

    from textual.widgets import Label, Static

    from mmw.tui.app import MmwApp
    from mmw.tui.point_pages import PublishPickPage
    from mmw.tui.sections.networks import start_transfer
    from mmw.tui.sync import MirrorCard
    from mmw.tui.ui.widgets import ThemedLog
    from waiting import until
    m = stranger

    async def go():
        app = MmwApp(m.cfg, tmp_path)
        async with app.run_test(size=(160, 50)) as pilot:
            await app.start_sync(([], []))
            page = app.screen
            await until(pilot, lambda: page.query_one("#sync-warnings").display)
            assert SAYS in str(page.query_one("#sync-warnings", Static).render())
            status = page.query_one("#page-status", Static)
            assert "warning" in str(status.render()) and status.has_class("-warning") and not status.has_class("-ok")
            (card,) = page.query(MirrorCard)
            await until(pilot, lambda: card.has_class("warn"))
            assert not card.has_class("done") and SAYS in str(card.query_one("#pkg", Label).render())
            await app.switch_mode("networks")
            app.screen.start_flow(lambda: start_transfer(app.screen, "publish", m.cfg.networks[0]))
            await until(pilot, lambda: isinstance(app.screen, PublishPickPage) and app.screen.query("#pick-warnings"))
            assert SAYS in str(app.screen.query_one("#pick-warnings", Label).render())
            await until(pilot, lambda: getattr(app.focused, "id", None) == "btn-pick-go")
            await pilot.press("enter")                   # not a click: a notice may lie over the button
            await until(pilot, lambda: app.screen.query("#page-status")
                        and "Published" in str(app.screen.query_one("#page-status", Static).render()))
            section = app.screen
            assert section.query_one("#page-status").has_class("-warning")
            await until(pilot, lambda: any(SAYS in "".join(str(line) for line in log.lines)
                                           for log in section.query(ThemedLog)))
    asyncio.run(go())


def test_a_bad_signature_is_said_and_marked_on_the_far_side(stranger, tmp_path):
    """The bundle that brings it says so, `site verify --points` too, and an onward bundle; once the
    connected side has the right key, a bundle clears it."""
    from mmw.commands import bundle
    from mmw.core import config
    m, root, out = stranger, tmp_path / "far", tmp_path / "out"

    def bring(**kw):
        assert bundle.run(tmp_path, network="lab", out=out, **kw) == 0
        tar = max(out.glob("*.tar"), key=lambda p: p.stat().st_mtime_ns)
        r = _site("apply", tar, "--root", f"*={root}")
        assert r.exit_code == 0, r.output
        return " ".join(r.output.split())
    m.sync()
    assert SAYS in bring()
    status = " ".join(_site("status", "--root", root).output.split())
    assert "signature bad: jammy" in status and "found on the sending side" in status
    r = _site("verify", "--points", "--root", root)
    assert r.exit_code == 1 and SAYS in " ".join(r.output.split())
    onward = tmp_path / "onward.tar"
    r = _site("bundle", "--to", "elm", "--out", onward, "--root", root)
    assert r.exit_code == 0, r.output
    import json
    import tarfile
    with tarfile.open(onward) as t:
        points = json.loads(t.extractfile(".mmw/manifest.jsonl").readline())["points"]
    assert SAYS in json.dumps(points)
    m.src = m.src.model_copy(update={"gpg_key": m.up.keyring.public_armor("mallory")})
    m.cfg = m.cfg.model_copy(update={"sources": [m.src]})
    config.save(m.cfg, tmp_path)
    m.sync()
    assert SAYS not in bring(full=True)
    assert "signature bad" not in _site("status", "--root", root).output
    assert _site("verify", "--points", "--root", root).exit_code == 0
