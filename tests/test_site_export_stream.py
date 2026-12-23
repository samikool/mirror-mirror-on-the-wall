"""A root's export plan streams over ssh a repository at a time; an older far
side without the streaming verb still plans, through the one-document verb,
and an older local mmw still gets its one document from a newer far side."""
import json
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
    kinds = [next(iter(p)) for p in parts]
    assert kinds[0] == "head" and kinds[-1] == "end" and "repo" in kinds and "send" in kinds
    assert kinds == sorted(kinds, key=["head", "repo", "send", "end"].index)
    assert parts[-1] == {"end": {"repos": kinds.count("repo")}}
    plan = assemble_plan(iter(parts))
    assert plan == root_export_plan(home, "elm", **ARGS)
    # what an older local mmw reads: the one document it always had
    assert set(plan) == {"settings", "extra_mirrors", "keys", "sizes", "send", "repos"}
    assert all(set(rx) == {"key", "label", "bases", "skipped", "points"} for rx in plan["repos"])
    assert plan["send"] == sorted(plan["send"]) and plan["send"]


def test_an_older_local_side_still_gets_one_document(site, fake_ssh, tmp_path):  # noqa: F811
    home, _store = site
    plan = _root(home)._call("export-plan", input=json.dumps({"target": "elm", **ARGS}).encode())
    assert plan == root_export_plan(home, "elm", **ARGS)


def _plan(home):
    return assemble_plan(_root(home).export_plan_parts("elm", None, "all", None))


def test_ssh_export_plan_reads_lines(site, fake_ssh, tmp_path):  # noqa: F811
    home, _store = site
    plan = _plan(home)
    assert plan == root_export_plan(home, "elm", **ARGS)
    assert "export-plan-lines" in (tmp_path / "ssh.log").read_text()


def test_an_older_far_side_still_plans(site, fake_ssh, monkeypatch, tmp_path):  # noqa: F811
    home, _store = site
    real = ssh.popen

    def older(host, remote):                # a far side that doesn't know the new verb
        return real(host, ["unknown-verb-here" if a == "export-plan-lines" else a for a in remote])
    monkeypatch.setattr(ssh, "popen", older)
    plan = _plan(home)
    assert plan == root_export_plan(home, "elm", **ARGS)
    log = (tmp_path / "ssh.log").read_text()
    assert "export-plan-lines" not in log and "export-plan" in log


class _Out:
    def __init__(self, lines):
        self._it = iter([ssh.MARK + b"\n", *lines])

    def __iter__(self):
        return self._it

    def close(self):
        pass


class _Proc:
    """A hand-made ssh child: what it printed and how it ended."""

    def __init__(self, lines, code):
        self.stdout, self.returncode = _Out(lines), code
        self.ended = self.waited = False

        class _In:
            write = close = staticmethod(lambda *a: None)
        self.stdin = _In()

    def wait(self, timeout=None):
        self.waited = True
        return self.returncode

    def terminate(self):
        self.ended = True


def test_a_streamed_error_surfaces_like_a_call(site, monkeypatch):  # noqa: F811
    home, _store = site
    lines = [b'{"head": {}}\n', b'{"event": "error", "code": 1, "message": "the plan fell over"}\n']
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc(lines, 1))
    with pytest.raises(ValueError, match="the plan fell over"):
        _plan(home)


def test_an_unreachable_host_is_an_ssh_error(site, monkeypatch):  # noqa: F811
    home, _store = site
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc([], 255))
    with pytest.raises(ssh.SshError):
        _plan(home)


HEAD = b'{"head": {"settings": null}}\n'
REPO = (b'{"repo": {"key": "k", "label": "l", "bases": [], "skipped": ["x"], "points": [], "extra_mirrors": [], '
        b'"keys": {}, "sizes": {}}}\n')
SEND = b'{"send": {}}\n'
END = b'{"end": {"repos": 1}}\n'


def _says(monkeypatch, home, lines, code, match):
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc(lines, code))
    with pytest.raises(ValueError, match=match):
        _plan(home)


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


def test_a_plan_cut_short_is_refused_even_on_exit_zero(site, monkeypatch):  # noqa: F811
    home, _store = site
    _says(monkeypatch, home, [HEAD, REPO], 0, "cut short.*nothing was sent")
    _says(monkeypatch, home, [HEAD, REPO, SEND], 0, "cut short")
    _says(monkeypatch, home, [HEAD, REPO, REPO, END], 0, "ended after 2 of 1 repositories")
    _says(monkeypatch, home, [HEAD, SEND, REPO, END], 0, "out of place")
    _says(monkeypatch, home, [HEAD, REPO, END, END], 0, "out of place")


def test_a_whole_plan_reads(site, monkeypatch):  # noqa: F811
    home, _store = site
    monkeypatch.setattr(ssh, "popen", lambda host, remote: _Proc([HEAD, REPO, SEND, END], 0))
    assert [rx["key"] for rx in _plan(home)["repos"]] == ["k"]


def test_a_refused_line_ends_the_remote(site, monkeypatch):  # noqa: F811
    """A raise inside the stream ends the remote rather than waiting on it."""
    home, _store = site
    proc = _Proc([HEAD, b"garbage\n", REPO, END], 0)
    monkeypatch.setattr(ssh, "popen", lambda host, remote: proc)
    with pytest.raises(ValueError, match="isn't JSON"):
        _plan(home)
    assert proc.ended


def test_an_abandoned_stream_ends_the_remote(site, monkeypatch):  # noqa: F811
    home, _store = site
    proc = _Proc([HEAD, REPO, SEND, END], 0)
    monkeypatch.setattr(ssh, "popen", lambda host, remote: proc)
    parts = _root(home).export_plan_parts("elm", None, "all", None)
    assert "head" in next(parts)
    parts.close()                           # the reader stopped: the remote is ended, then reaped
    assert proc.ended and proc.waited


def test_a_whole_stream_is_waited_for_not_ended(site, monkeypatch):  # noqa: F811
    home, _store = site
    proc = _Proc([HEAD, REPO, SEND, END], 0)
    monkeypatch.setattr(ssh, "popen", lambda host, remote: proc)
    _plan(home)
    assert proc.waited and not proc.ended


def test_assemble_plan_wants_a_head_first_and_an_end_last():
    with pytest.raises(ValueError):
        assemble_plan(iter([]))
    with pytest.raises(ValueError):
        assemble_plan(iter([{"repo": {}}]))
    with pytest.raises(ValueError, match="out of place"):
        assemble_plan(iter([{"head": {}}, {"head": {}}, {"end": {"repos": 0}}]))      # even an empty one
    with pytest.raises(ValueError, match="cut short"):
        assemble_plan(iter([{"head": {}}]))
    assert assemble_plan(iter([{"head": {}}, {"end": {"repos": 0}}]))["repos"] == []
