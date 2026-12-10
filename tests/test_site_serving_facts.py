"""How each root serves — its hostnames, when its nginx setup last changed,
HTTPS on or off — said the same by `mmw site roots` and the TUI's Serving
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
    assert f.https == "off"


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
    assert serving_facts(open_set())[0].https == "on"
    assert "https: on" in run("roots").output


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
    assert f.hostnames == ["deb.debian.org"] and f.nginx_changed is not None and f.https == "off"
    assert "serving" in (tmp_path / "ssh.log").read_text(errors="replace")
