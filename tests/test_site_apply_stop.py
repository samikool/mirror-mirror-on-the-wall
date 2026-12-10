"""What Stop really keeps during an apply — two repositories on two hostnames,
stopped part-way: the one switched stays switched; the other is stored and
held, still serving what it served; nothing is half-switched; the mirror
verifies. A stop before any switch changes nothing served. Ctrl-C in
`mmw site apply` keeps the same, holds nothing, and says so."""
import threading

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.site.apply import ApplyError, apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import read_root
from mmw.site.mset import open_set
from test_bundle_mmw import _change_b
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_apply import _bundle
from test_site_set_apply import HOST_A, HOST_B, _state, hosts  # noqa: F401
from test_snapshot_repo_versions import _change_a
import os
import signal

quiet = lambda *a: None  # noqa: E731


def _serving(root) -> dict[str, tuple[int | None, bool]]:
    """label → (the version it serves, held)."""
    with SiteDB(read_root(str(root)).home) as db:
        return {s.label: (s.serving.id if s.serving else None, s.held) for s in db.repo_states()}


def _points(root) -> dict[str, int]:
    """label → how many points its timelines hold."""
    with SiteDB(read_root(str(root)).home) as db:
        return {s.label: sum(len(db.points(t.id)) for t in db.tracks(s.repo)) for s in db.repo_states()}


def _pending(root) -> list:
    with SiteDB(read_root(str(root)).home) as db:
        return list(db.pending_switches())


def _two_bundles(hosts, tmp_path, place):  # noqa: F811
    cfg, net, md = hosts
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place=place, say=quiet)
    _change_a(md)
    _change_b(md)
    return str(_bundle(cfg, net, md, tmp_path / "2"))


def _stop_at_first_switch():
    stop, switched = threading.Event(), []

    def progress(event, **data):
        if event == "switch":
            switched.append(data["label"])
            stop.set()                        # Stop pressed as the first repository switches
    return stop, switched, progress


@pytest.mark.parametrize("split", [False, True], ids=["one-root", "two-roots"])
def test_stop_part_way_keeps_the_switched_and_holds_the_rest(hosts, tmp_path, split):  # noqa: F811
    roots = {HOST_A: tmp_path / "r1", HOST_B: tmp_path / ("r2" if split else "r1")}
    second = _two_bundles(hosts, tmp_path, {h: str(r) for h, r in roots.items()})
    every = sorted(set(roots.values()))
    before = {k: v for r in every for k, v in _serving(r).items()}
    points = {k: v for r in every for k, v in _points(r).items()}
    stop, switched, progress = _stop_at_first_switch()

    r = apply_to_set(open_set(), second, progress=progress, stop_event=stop, say=quiet)

    done = r.merged()
    assert len(switched) == 1                                   # nothing switched after the stop
    [first] = switched
    other = ({"a", "b"} - {first}).pop()
    after = {k: v for root in every for k, v in _serving(root).items()}
    assert after[first][0] != before[first][0] and not after[first][1]      # switched, and stays so
    assert after[other] == (before[other][0], True)                          # still serving it, held
    now = {k: v for root in every for k, v in _points(root).items()}
    assert now[other] == points[other] + 1                                 # its new point is stored
    assert [x for x in done.stopped] and not done.refused
    assert any("not switched (stopped) — stored, held" in line for line in done.lines)
    assert all(_pending(root) == [] for root in every)                       # nothing half-switched
    assert CliRunner().invoke(cli.app, ["site", "verify"]).exit_code == 0    # the mirror is whole


def test_stop_before_any_switch_changes_nothing_served(hosts, tmp_path):  # noqa: F811
    second = _two_bundles(hosts, tmp_path, {"*": str(tmp_path / "r1")})
    before = _serving(tmp_path / "r1")
    stop = threading.Event()

    def progress(event, **data):
        if event == "check":
            stop.set()                        # Stop pressed while the bundle is checked
    with pytest.raises(ApplyError, match="stopped before anything changed — what arrived is stored"):
        apply_to_set(open_set(), second, progress=progress, stop_event=stop, say=quiet)
    assert _serving(tmp_path / "r1") == before                               # nothing switched, nothing held


def test_a_second_ctrl_c_stops_at_once(hosts, tmp_path, monkeypatch):  # noqa: F811
    """Ctrl-C pressed again (a KeyboardInterrupt) between two repositories'
    switches: it stops there, holding nothing, and says so."""
    from mmw.site import apply as A
    second = _two_bundles(hosts, tmp_path, {"*": str(tmp_path / "r1")})
    before = _serving(tmp_path / "r1")
    real, calls = A.switch_in, []

    def switch_in(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*a, **k)
    monkeypatch.setattr(A, "switch_in", switch_in)
    r = CliRunner().invoke(cli.app, ["site", "apply", second])
    from mmw.commands.site import APPLY_INTERRUPTED
    assert r.exit_code == 130 and APPLY_INTERRUPTED in r.output, r.output
    after = _serving(tmp_path / "r1")
    changed = [k for k in after if after[k][0] != before[k][0]]
    assert len(changed) == 1                                                 # the first stayed switched
    [other] = {"a", "b"} - set(changed)
    assert after[other] == (before[other][0], False)          # the other still serves what it did; not held
    out = CliRunner().invoke(cli.app, ["site", "status"]).output
    assert "newer stored" in out, out                                         # its new point is stored
    assert _pending(tmp_path / "r1") == []
    assert CliRunner().invoke(cli.app, ["site", "verify"]).exit_code == 0


def test_the_tui_says_what_the_cli_says():
    from mmw.commands.site import APPLY_KEEPS, APPLY_INTERRUPTED, APPLY_STOP_NOTE
    from mmw.tui.site.apply_flow import ApplyRun
    assert ApplyRun.STOP_NOTE == APPLY_STOP_NOTE
    assert APPLY_KEEPS in APPLY_STOP_NOTE and APPLY_KEEPS in APPLY_INTERRUPTED
    assert "held" in APPLY_STOP_NOTE and "held" not in APPLY_INTERRUPTED


def test_the_tui_stops_part_way_and_says_what_it_kept(hosts, tmp_path, monkeypatch):  # noqa: F811
    """Stop pressed (and confirmed) as the first hostname switches: the end of
    the run says one switched, one stored and held."""
    import asyncio

    from mmw.site import apply as A
    from mmw.tui.site.apply_flow import ApplyChoice, ApplyRun
    second = _two_bundles(hosts, tmp_path, {"*": str(tmp_path / "r1")})
    before = _serving(tmp_path / "r1")
    real, gate = A.switch_in, threading.Event()

    def switch_in(*a, **k):
        done = real(*a, **k)
        gate.wait(10)                          # the first switch waits for Stop to be pressed
        return done
    monkeypatch.setattr(A, "switch_in", switch_in)

    async def go():
        from site_jobs import job_done, stop_job, wait_job
        from mmw.tui.site.app import SiteApp
        from waiting import until
        app = SiteApp(open_set())
        async with app.run_test(size=(140, 40)) as pilot:
            with SiteDB(read_root(str(tmp_path / "r1")).home) as db:
                rows = tuple((st.repo, st.label) for st in db.repo_states())
            choice = ApplyChoice(second, frozenset(k for k, _l in rows), labels=rows)
            assert app.start_job(ApplyRun(choice))
            view = await wait_job(pilot, app, "ApplyRun", finished=False)
            await until(pilot, lambda: "switching" in str(view.query_one("#run-repos").render()))
            await stop_job(pilot, app)
            await until(pilot, lambda: view._stop.is_set())
            gate.set()
            await wait_job(pilot, app, "ApplyRun")
            said = job_done(app)
            assert "stopped part-way" in said and "1 switched" in said and "stored and held" in said, said
            assert "not switched (stopped) · held" in str(view.query_one("#run-repos").render())
    asyncio.run(go())
    after = _serving(tmp_path / "r1")
    assert sorted(after[k][1] for k in after) == [False, True]
    assert sum(after[k][0] != before[k][0] for k in after) == 1


def test_ctrl_c_in_a_dry_run_says_only_interrupted(hosts, tmp_path, monkeypatch):  # noqa: F811
    """Nothing was being applied: the apply wording would be untrue."""
    from mmw.commands import site as S
    from mmw.site import apply as A
    second = _two_bundles(hosts, tmp_path, {"*": str(tmp_path / "r1")})

    def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(A, "apply_to_set", boom)
    r = CliRunner().invoke(cli.app, ["site", "apply", second, "--dry-run"])
    assert r.exit_code == 130 and "Interrupted." in r.output and S.APPLY_INTERRUPTED not in r.output


def test_ctrl_c_in_the_cli_is_stop(hosts, tmp_path, monkeypatch):  # noqa: F811
    """The first Ctrl-C as the first hostname switches: as the TUI's Stop, it
    finishes that hostname, then holds the rest — and says what it kept."""
    from mmw.commands.site import APPLY_STOP_NOTE
    from mmw.site import apply as A
    second = _two_bundles(hosts, tmp_path, {"*": str(tmp_path / "r1")})
    before = _serving(tmp_path / "r1")
    real, calls = A.switch_in, []
    handler = signal.getsignal(signal.SIGINT)

    def switch_in(*a, **k):
        calls.append(1)
        done = real(*a, **k)
        if len(calls) == 1:
            os.kill(os.getpid(), signal.SIGINT)                # Ctrl-C, once
        return done
    monkeypatch.setattr(A, "switch_in", switch_in)
    r = CliRunner().invoke(cli.app, ["site", "apply", second])
    assert r.exit_code == 130, r.output
    assert APPLY_STOP_NOTE in r.output and "not switched (stopped) — stored, held" in r.output, r.output
    assert len(calls) == 1                                                   # nothing switched after it
    after = _serving(tmp_path / "r1")
    changed = [k for k in after if after[k][0] != before[k][0]]
    assert len(changed) == 1
    [other] = {"a", "b"} - set(changed)
    assert after[other] == (before[other][0], True)                          # held, as Stop holds it
    assert _pending(tmp_path / "r1") == []
    assert CliRunner().invoke(cli.app, ["site", "verify"]).exit_code == 0
    assert signal.getsignal(signal.SIGINT) is handler                        # Ctrl-C is itself again
