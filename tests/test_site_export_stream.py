"""A root's export plan streams over ssh a repository at a time; an older far
side without the streaming verb still plans, through the one-document verb."""
import os
from pathlib import Path

import pytest

from mmw.site import ssh, sshroot
from mmw.site.export import assemble_plan, iter_root_export_plan, root_export_plan
from mmw.site.home import read_root
from test_site_export_plan import site  # noqa: F401

FAKE = Path(__file__).parent / "fake_ssh"
ARGS = dict(repos=None, mode="all", since=None)


@pytest.fixture
def fake_ssh(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", f"{FAKE}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)


def _root(home) -> sshroot.SshRoot:
    info = read_root(str(home.parent.parent))
    return sshroot.SshRoot(f"farhost:{info.path}", {"path": str(info.path), "name": info.name, "set_id": info.set_id,
                                               "network": info.network, "members": list(info.members),
                                               "hostnames": []})


def test_lines_assemble_to_the_same_plan(site):  # noqa: F811
    home, _store = site
    parts = list(iter_root_export_plan(home, "elm", **ARGS))
    assert list(parts[0]) == ["head"] and all(list(p) == ["repo"] for p in parts[1:])
    assert len(parts) > 1
    assert assemble_plan(iter(parts)) == root_export_plan(home, "elm", **ARGS)


def test_ssh_export_plan_reads_lines(site, fake_ssh, tmp_path):  # noqa: F811
    home, _store = site
    plan = _root(home).export_plan("elm", None, "all", None)
    assert plan == root_export_plan(home, "elm", **ARGS)
    assert "export-plan-lines" in (tmp_path / "ssh.log").read_text()


def test_an_older_far_side_still_plans(site, fake_ssh, monkeypatch, tmp_path):  # noqa: F811
    home, _store = site
    real = ssh.popen

    def older(host, remote):                # a far side that doesn't know the new verb
        return real(host, ["unknown-verb-here" if a == "export-plan-lines" else a for a in remote])
    monkeypatch.setattr(ssh, "popen", older)
    plan = _root(home).export_plan("elm", None, "all", None)
    assert plan == root_export_plan(home, "elm", **ARGS)
    log = (tmp_path / "ssh.log").read_text()
    assert "export-plan-lines" not in log and "export-plan" in log


class _Out:
    def __init__(self, lines):
        self._it = iter(lines)

    def __iter__(self):
        return self._it

    def close(self):
        pass


class _Proc:
    """A hand-made ssh child: what it printed and how it ended."""

    def __init__(self, lines, code):
        self.stdout, self.returncode = _Out(lines), code

        class _In:
            write = close = staticmethod(lambda *a: None)
        self.stdin = _In()

    def wait(self):
        return self.returncode


def test_a_streamed_error_surfaces_like_a_call(site, monkeypatch):  # noqa: F811
    home, _store = site
    lines = [b'{"head": {}}\n', b'{"event": "error", "code": 1, "message": "the plan fell over"}\n']
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc(lines, 1))
    with pytest.raises(ValueError, match="the plan fell over"):
        _root(home).export_plan("elm", None, "all", None)


def test_an_unreachable_host_is_an_ssh_error(site, monkeypatch):  # noqa: F811
    home, _store = site
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc([], 255))
    with pytest.raises(ssh.SshError):
        _root(home).export_plan("elm", None, "all", None)


HEAD = b'{"head": {"settings": null, "extra_mirrors": [], "keys": {}, "sizes": {}, "send": []}}\n'
REPO = b'{"repo": {"key": "k", "label": "l", "bases": [], "skipped": [], "points": []}}\n'


def _says(monkeypatch, home, lines, code, match):
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc(lines, code))
    with pytest.raises(ValueError, match=match):
        _root(home).export_plan("elm", None, "all", None)


def test_a_remote_that_dies_mid_stream_is_refused(site, monkeypatch):  # noqa: F811
    home, _store = site
    _says(monkeypatch, home, [HEAD, REPO], 1, "the remote mmw failed")


def test_a_malformed_line_is_refused_even_on_exit_zero(site, monkeypatch):  # noqa: F811
    home, _store = site
    _says(monkeypatch, home, [HEAD, b"Last login: Tue\n", REPO], 0, r"line 2 isn't JSON.*nothing was sent")


def test_a_missing_head_is_refused(site, monkeypatch):  # noqa: F811
    home, _store = site
    _says(monkeypatch, home, [], 0, "ended before it began")
    _says(monkeypatch, home, [REPO], 0, "out of place")
    _says(monkeypatch, home, [HEAD, HEAD], 0, "out of place")


def test_assemble_plan_wants_a_head_first():
    with pytest.raises(ValueError):
        assemble_plan(iter([]))
    with pytest.raises(ValueError):
        assemble_plan(iter([{"repo": {}}]))
