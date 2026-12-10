"""How each root serves — its hostnames, when its nginx setup last changed,
HTTPS signed, expiring or off — said the same by `mmw site roots` and the TUI's Serving
section, for a local root and one over ssh."""
import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from apt_tree import make_tree
from mmw import cli
from mmw.site import recents, ssh

FAKE = Path(__file__).parent / "fake_ssh"


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *args])


@pytest.fixture
def adopted(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian")
    r = run("adopt", str(mirror), "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    return mirror


def test_adopted_mirror_serving_facts(adopted):
    from mmw.site.mset import open_set
    from mmw.site.ops import serving_facts
    facts = serving_facts(open_set())
    assert len(facts) == 1
    f = facts[0]
    assert f.root == "main" and f.location == str(adopted)
    assert f.hostnames == ["deb.debian.org"]
    assert f.nginx_changed is not None and len(f.nginx_changed) == len("2026-12-09 10:00")
    assert f.https == "off — no certificate, plain HTTP only"


def test_roots_cli_prints_serving_facts(adopted):
    r = run("roots")
    assert r.exit_code == 0, r.output
    assert "nginx: changed " in r.output and "recreate nginx if it hasn't been since" in r.output
    assert "https: off" in r.output


def test_https_on_after_certs(adopted, tmp_path):
    from mmw.site.mset import open_set
    from mmw.site.ops import serving_facts
    assert run("ca", "make", "--out", str(tmp_path / "ca"), "--name", "test CA").exit_code == 0
    r = run("certs")
    assert r.exit_code == 0, r.output
    state = serving_facts(open_set())[0].https
    assert state.startswith("signed by test CA, until "), state
    assert f"https: {state}" in run("roots").output


def test_a_root_without_nginx_says_none(tmp_path, monkeypatch):
    from mmw.site import home as H
    from mmw.site.mset import open_set
    from mmw.site.ops import serving_facts
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    recents.remember(str(tmp_path / "srv"))
    f = serving_facts(open_set())[0]
    assert f.nginx_changed is None and f.hostnames == []
    assert "nginx: none" in run("roots").output


def test_ssh_root_serving_facts(tmp_path, monkeypatch):
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PATH", f"{FAKE}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    ssh.forget_checked()
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian")
    r = run("adopt", f"farhost:{mirror}", "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    from mmw.site.mset import open_set
    from mmw.site.ops import serving_facts
    f = serving_facts(open_set([f"farhost:{mirror}"]))[0]
    assert f.location == f"farhost:{mirror}"
    assert f.hostnames == ["deb.debian.org"] and f.nginx_changed is not None
    assert f.https == "off — no certificate, plain HTTP only"
    assert "serving" in (tmp_path / "ssh.log").read_text(errors="replace")


# ── HTTPS: signed, expiring, expired, off — or why it can't be read ──────────

def _cert_in(root: Path, *, not_after, ca_name="Lab CA", https_on=True):
    """A CA-signed certificate in `root`'s .mmw/tls, valid until `not_after`."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from mmw.core.served_tree import HTTPS_CONF
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ca_name)])
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "deb.debian.org")]))
            .issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(not_after - dt.timedelta(days=400)).not_valid_after(not_after)
            .sign(ca_key, hashes.SHA256()))
    from cryptography.hazmat.primitives import serialization
    tls = root / ".mmw" / "tls"
    tls.mkdir(parents=True, exist_ok=True)
    (tls / "mirror.crt").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    if https_on:
        (tls / HTTPS_CONF).write_text("# on\n")


NOW = __import__("datetime").datetime(2026, 12, 10, 12, 0, tzinfo=__import__("datetime").timezone.utc)


@pytest.mark.parametrize("after,state", [
    (dict(days=31), "signed by Lab CA, until 2027-01-10"),
    (dict(days=30, seconds=1), "signed by Lab CA, until 2027-01-09"),
    (dict(days=30), "expiring 2027-01-09 — re-sign: mmw site certs"),
    (dict(seconds=1), "expiring 2026-12-10 — re-sign: mmw site certs"),
    (dict(seconds=0), "expired 2026-12-10 — re-sign: mmw site certs"),
    (dict(days=-3), "expired 2026-12-07 — re-sign: mmw site certs"),
])
def test_https_state_at_each_boundary(tmp_path, after, state):
    import datetime as dt

    from mmw.site.certs import https_status
    _cert_in(tmp_path, not_after=NOW + dt.timedelta(**after))
    assert https_status(tmp_path, now=NOW) == state


def test_https_state_off_without_a_certificate(tmp_path):
    from mmw.site.certs import https_status
    assert https_status(tmp_path, now=NOW) == "off — no certificate, plain HTTP only"


def test_https_state_off_when_the_certificate_isnt_in_use(tmp_path):
    import datetime as dt

    from mmw.site.certs import https_status
    _cert_in(tmp_path, not_after=NOW + dt.timedelta(days=300), https_on=False)
    assert https_status(tmp_path, now=NOW) == "off — its certificate isn't in use, plain HTTP only: mmw site certs"


def test_https_state_unreadable_is_said_never_raised(tmp_path):
    from mmw.site.certs import https_status
    tls = tmp_path / ".mmw" / "tls"
    tls.mkdir(parents=True)
    (tls / "mirror.crt").write_text("not a certificate")
    assert https_status(tmp_path, now=NOW).startswith("certificate unreadable: ")


def test_roots_and_serving_say_the_same_expiring_state(adopted, monkeypatch):
    """A fixed clock for both: `mmw site roots` and the Serving section."""
    import asyncio
    import datetime as dt

    from mmw.site import certs as C
    _cert_in(adopted, not_after=NOW + dt.timedelta(days=5))
    monkeypatch.setattr(C, "_now", lambda: NOW)
    want = "https: expiring 2026-12-15 — re-sign: mmw site certs"
    out = run("roots").output
    assert want in out and out.count("2026-12-15") == 1, out          # said once, not again as a note

    async def go():
        from mmw.site.mset import open_set
        from mmw.tui.site.app import SiteApp
        from site_jobs import to_section
        from test_site_sections import body_text
        from waiting import until
        app = SiteApp(open_set())
        async with app.run_test(size=(120, 40)) as pilot:
            await to_section(pilot, app, "serving")
            await until(pilot, lambda: want in body_text(app))
    asyncio.run(go())


def test_ssh_root_says_who_signed_and_when_it_expires(tmp_path, monkeypatch):
    """Built on the far host by the `serving` verb: signed, then expiring once
    signed for fewer than 30 days."""
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PATH", f"{FAKE}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    ssh.forget_checked()
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian")
    assert run("adopt", f"farhost:{mirror}", "--unverified", "--yes").exit_code == 0
    assert run("ca", "make", "--out", str(tmp_path / "ca"), "--name", "Far CA").exit_code == 0
    r = run("certs")
    assert r.exit_code == 0, r.output
    from mmw.site.mset import open_set
    from mmw.site.ops import serving_facts
    f = serving_facts(open_set([f"farhost:{mirror}"]))[0]
    assert f.https.startswith("signed by Far CA, until "), f.https
    assert f"https: {f.https}" in run("roots").output
    r = run("certs", "--force", "--days", "10")
    assert r.exit_code == 0, r.output
    f = serving_facts(open_set([f"farhost:{mirror}"]))[0]
    assert f.https.startswith("expiring ") and f.https.endswith(" — re-sign: mmw site certs"), f.https
