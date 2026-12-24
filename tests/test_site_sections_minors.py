"""The far-side sections after the rework: a root gone or out of reach, a
job that fails to start, Move before Mirror has read, the Bundles banner,
the installer's wording, and where focus lands on each far-side page."""
import os
import shutil
import sys
from pathlib import Path

import pytest
from textual.widgets import Static

from apt_tree import make_tree
from mmw.site import recents, ssh
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_apply import env  # noqa: F401
from test_site_sections import (_blocking_view, _run, _status, _table, _to, adopted, body_text,  # noqa: F401
                                mirror_folder, run)
from waiting import settle, until

FAKE = Path(__file__).parent / "fake_ssh"
LOCAL_HINT = "MISSING — mount it, then open it in Mirror (r)"
SSH_HINT = "MISSING — can't reach farhost"
RAW = ("list index", "Traceback", "unable to open database", "mmw site init")


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{FAKE}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    monkeypatch.delenv("FAKE_SSH_MODE", raising=False)
    ssh.forget_checked()


def _gone(kind: str, scope: str, tmp_path, monkeypatch):
    """A mirror, and how to make its root(s) go away while the TUI is open:
    `kind` local (the folder unmounted) or ssh (the host down); `scope` one
    root of two, or every root. Returns (mset, go_away, hint)."""
    from mmw.site import ops
    from mmw.site.mset import open_set
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian", day=1)
    where = f"farhost:{mirror}" if kind == "ssh" and scope == "every" else str(mirror)
    r = run("adopt", where, "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    if where != str(mirror):
        # The fake remote is this machine, sharing its state: it remembered the
        # folder by its own path. Reach it only over ssh, as a far host is.
        recents.forget(str(mirror))
        recents.remember(where)
    second = tmp_path / "second"
    if scope == "one":
        ops.add_root(open_set(), f"farhost:{second}" if kind == "ssh" else str(second))
    mset = open_set()
    assert len(mset.roots) == (2 if scope == "one" else 1)
    assert (kind == "ssh") == any(r.info.location.startswith("farhost:") for r in mset.roots)

    def go_away() -> None:
        if kind == "ssh":
            os.environ["FAKE_SSH_MODE"] = "down"
            recents.forget(str(mirror if scope == "every" else second))
        else:                  # moved, not deleted: a read in flight may be writing there
            shutil.move(second if scope == "one" else mirror, tmp_path / "unplugged")
    monkeypatch.setenv("FAKE_SSH_MODE", "ok")             # restored after the test, whatever it set
    return mset, go_away, SSH_HINT if kind == "ssh" else LOCAL_HINT


# ── 1, 7: a root gone, or out of reach, in Bundles, Serving and Settings ──────

@pytest.mark.parametrize("mode", ["bundles", "serving", "settings"])
@pytest.mark.parametrize("scope", ["one", "every"])
@pytest.mark.parametrize("kind", ["local", "ssh"])
def test_a_root_gone_is_said_in_each_section(kind, scope, mode, tmp_path, monkeypatch, request):
    if kind == "ssh":
        request.getfixturevalue("fake_ssh")
    mset, go_away, hint = _gone(kind, scope, tmp_path, monkeypatch)
    key = {"bundles": "2", "serving": "4", "settings": "6"}[mode]

    async def check(app, pilot):
        go_away()
        await _to(pilot, app, key, mode)
        try:
            await until(pilot, lambda: hint in body_text(app))
        except AssertionError:
            raise AssertionError(f"never said {hint!r}: {body_text(app)!r} / {_status(app)!r}") from None
        await pilot.pause(0.2)
        said = body_text(app) + _status(app)
        assert not any(raw in said for raw in RAW), said
        if scope == "every":
            assert "No root of this mirror can be reached" in body_text(app)
        assert app.return_code is None
    _run(mset, check)


def test_settings_with_every_root_gone_says_so_and_offers_no_save(adopted, mirror_folder, tmp_path):  # noqa: F811
    """Item 1: never 'list index out of range'."""
    async def check(app, pilot):
        shutil.move(mirror_folder, tmp_path / "unplugged")
        await _to(pilot, app, "6", "settings")
        await until(pilot, lambda: LOCAL_HINT in body_text(app))
        await pilot.pause(0.2)
        assert "list index" not in _status(app)
        assert "No root of this mirror can be reached" in body_text(app)
        assert not app.screen.query_one("#btn-set-save").display
        assert not app.screen.query("#set-keep")
    _run(adopted, check)


def test_repositories_with_every_root_gone_says_so(adopted, mirror_folder, tmp_path):  # noqa: F811
    async def check(app, pilot):
        # The first load is back, and the history it asked for: a read in
        # flight when the drive goes says what it hit, after this one.
        await until(pilot, lambda: _status(app).startswith("1 repositor")
                    and app.screen.query_one("#site-history").row_count)
        shutil.move(mirror_folder, tmp_path / "unplugged")
        app.screen.action_refresh()
        try:
            await until(pilot, lambda: "No root of this mirror can be reached" in _status(app))
        except AssertionError:
            raise AssertionError(f"said {_status(app)!r}, mset {app.mset}") from None
        assert "apply a bundle" not in _status(app)
        assert "no root reachable" in app.sub_title
    _run(adopted, check)


def test_a_history_read_in_flight_as_every_root_goes_never_talks_over_it(
        adopted, mirror_folder, tmp_path, monkeypatch):  # noqa: F811
    """A history read begun before the drive went ends after the rootless
    message, failing on the moved database: it is about a repository no
    longer shown, so it must not replace 'No root … can be reached' with
    'unable to open database file' (seen in CI under load)."""
    import threading

    from mmw.site.mset import LocalRoot
    gate, began = threading.Event(), threading.Event()
    read = LocalRoot.history

    def held(self, key):
        began.set()
        gate.wait(10)
        return read(self, key)

    async def check(app, pilot):
        page = app.screen
        await until(pilot, lambda: _status(app).startswith("1 repositor")
                    and page.query_one("#site-history").row_count)
        monkeypatch.setattr(LocalRoot, "history", held)
        page._show_history(page.selected_repo())                # a read in flight…
        await until(pilot, began.is_set)
        shutil.move(mirror_folder, tmp_path / "unplugged")      # …as the drive goes
        page.action_refresh()
        await until(pilot, lambda: "No root of this mirror can be reached" in _status(app))
        gate.set()                                              # it ends now, on the moved database
        await until(pilot, lambda: not any(w.group == "site-history" and w.is_running
                                           for w in app.workers))
        await settle(pilot)                                     # and what it posted back, handled
        assert "No root of this mirror can be reached" in _status(app), _status(app)
    _run(adopted, check)


def test_mirror_says_the_same_words_for_a_root_gone(adopted, mirror_folder, tmp_path):  # noqa: F811
    async def check(app, pilot):
        shutil.move(mirror_folder, tmp_path / "unplugged")
        await _to(pilot, app, "3", "mirror")
        await until(pilot, lambda: any(LOCAL_HINT in r[1] for r in _table(app, "mirror-roots")))
    _run(adopted, check)


# ── 2: `mmw site roots` says why a root is out of reach first ────────────────

def _serving_fails(monkeypatch):
    from mmw.site.mset import LocalRoot

    def broken(self):
        raise OSError("its disk stopped answering")
    monkeypatch.setattr(LocalRoot, "serving", broken)


def test_roots_says_why_before_anything_else(adopted, monkeypatch):  # noqa: F811
    _serving_fails(monkeypatch)
    r = run("roots")
    assert r.exit_code == 0, r.output
    line = next(ln for ln in r.output.splitlines() if ln.strip().startswith("main"))
    assert "its disk stopped answering" in line, r.output
    assert "no hostnames yet" not in r.output


def test_serving_says_why_before_anything_else(adopted, monkeypatch):  # noqa: F811
    _serving_fails(monkeypatch)

    async def check(app, pilot):
        await _to(pilot, app, "4", "serving")
        await until(pilot, lambda: "its disk stopped answering" in body_text(app))
        lines = str(app.screen.query_one("#serving-roots", Static).render()).splitlines()
        assert lines[0].startswith("main") and "its disk stopped answering" in lines[1]
        assert "none yet" not in body_text(app)
    _run(adopted, check)


# ── 3: a job whose start fails leaves nothing running ───────────────────────

def _failing_view():
    from mmw.tui.site.run_view import RunView

    class FailsToStart(RunView):
        TITLE = "Failing"

        def __init__(self):
            super().__init__(None, [("x", "x")])

        def started(self):
            raise RuntimeError("the lock file is not writable")

        def job(self, progress, stop):
            raise AssertionError("never runs")
    return FailsToStart()


def test_a_job_that_fails_to_start_leaves_nothing_running(adopted):  # noqa: F811
    async def check(app, pilot):
        assert app.start_job(_failing_view())
        await until(pilot, lambda: app.current_mode == "activity")
        await until(pilot, lambda: "the lock file is not writable" in body_text(app) + _status(app))
        assert "activity" not in app.jobs and not app.running_jobs()
        assert "✗" in str(app.screen.query_one("#activity-log", Static).render())
        second = _blocking_view()
        assert app.start_job(second)
        await until(pilot, lambda: second.is_mounted and second.running)
        second.release.set()
        await until(pilot, lambda: second.finished)
    _run(adopted, check)


def test_a_job_whose_mount_fails_leaves_nothing_running(adopted, monkeypatch):  # noqa: F811
    from mmw.tui.site.activity import ActivitySection
    real = ActivitySection.show
    calls = []

    async def show(self, view, on_done=None):
        calls.append(view)
        if len(calls) == 1:
            raise RuntimeError("Activity could not be built")
        await real(self, view, on_done)
    monkeypatch.setattr(ActivitySection, "show", show)

    async def check(app, pilot):
        assert app.start_job(_blocking_view())
        await until(pilot, lambda: "Activity could not be built" in _status(app) and app.current_mode == "activity")
        assert "activity" not in app.jobs
        second = _blocking_view()
        assert app.start_job(second)
        await until(pilot, lambda: second.is_mounted and second.running)
        second.release.set()
        await until(pilot, lambda: second.finished)
    _run(adopted, check)


# ── 4: Move waits for Mirror's read, and picks by repository ─────────────────

@pytest.fixture
def two_roots_two_repos(tmp_path, monkeypatch):
    from mmw.site import ops
    from mmw.site.mset import open_set
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian", day=1)
    make_tree(mirror / "security.debian.org/debian-security", suite="bookworm-security", day=1,
              origin="Security")
    r = run("adopt", str(mirror), "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    ops.add_root(open_set(), str(tmp_path / "second"))
    mset = open_set()
    states = [st for _n, st in ops.set_status(mset)]
    assert len(mset.roots) == 2 and len({st.label for st in states}) == 2, [st.label for st in states]
    return mset


def test_move_waits_for_mirrors_read(two_roots_two_repos, monkeypatch):
    import threading

    from mmw.site import ops
    real, gate = ops.set_status, threading.Event()

    def slow(mset):
        gate.wait(10)
        return real(mset)

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query("#site-repos") and _status(app).startswith("2 repositor"))
        monkeypatch.setattr(ops, "set_status", slow)
        await _to(pilot, app, "3", "mirror")
        await pilot.press("m")
        await pilot.pause(0.3)
        assert "No repository to move yet" not in _status(app)
        assert type(app.screen).__name__ == "MirrorSection"
        gate.set()
        await until(pilot, lambda: type(app.screen).__name__ == "PickPage")
        assert len(app.screen._options) == 2
    _run(two_roots_two_repos, check)


def test_move_picks_the_repository_not_the_row(two_roots_two_repos):
    from textual.widgets import SelectionList

    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        mirror = app.screen
        await until(pilot, lambda: len(mirror._states) == 2)
        await pilot.press("m")
        await until(pilot, lambda: type(app.screen).__name__ == "PickPage")
        first = app.screen._options[0]
        mirror._states = list(reversed(mirror._states))           # a reload landed in between
        app.screen.query_one("#pick-list", SelectionList).select(first)
        app.screen.query_one("#btn-done").press()
        await until(pilot, lambda: type(app.screen).__name__ == "MoveRootPage")
        assert app.screen.subtitle.startswith(first.split(" (")[0] + " ·"), (first, app.screen.subtitle)
    _run(two_roots_two_repos, check)


# ── 5: the Bundles banner goes once its review is over ───────────────────────

@pytest.mark.parametrize("how", ["cancel", "apply"])
def test_bundles_banner_hides_after_the_review(env, tmp_path, how):  # noqa: F811
    from mmw.site.mset import open_set
    from site_jobs import wait_job
    from test_site_tui import _choose, _delta_site
    _cfg, _home, _root, bundle = _delta_site(env, tmp_path)

    async def check(app, pilot):
        await _choose(app, pilot, bundle)
        banner = app.section("bundles").query_one("#bundles-banner")
        assert banner.display                                     # shown while its review is open
        app.screen.query_one("#btn-review-go" if how == "apply" else "#btn-review-cancel").press()
        if how == "apply":
            await wait_job(pilot, app, "ApplyRun")
        await _to(pilot, app, "2", "bundles")
        await pilot.pause(0.2)
        assert not app.screen.query_one("#bundles-banner").display
    _run(open_set(), check)


# ── 6: the installer says what really happens after it ──────────────────────

def test_install_says_what_carries_on(adopted, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import ssh as S
    from mmw.tui.site.install_flow import InstallRun
    from site_jobs import job_done, wait_job
    tar = tmp_path / "mmw-9.9.9-x86_64.tar"
    tar.write_bytes(b"x" * 100)
    monkeypatch.setattr(S, "install_remote", lambda host, tar, progress=None: None)
    ended = []

    async def check(app, pilot):
        assert app.start_job(InstallRun("farhost", tar), ended.append)
        await wait_job(pilot, app, "InstallRun")
        assert ended == [True]                                    # it carried on already, with no Close
        text = job_done(app)
        assert "Close carries on" not in text and "carrying on" in text, text
    _run(adopted, check)


# ── 8: each far-side page focuses what you'd choose ──────────────────────────

def _pages(root: str):
    from mmw.tui.check_points import VerifyPickPage
    from mmw.tui.site.adopt_flow import AdoptPage
    from mmw.tui.site.export_flow import ExportPage
    from mmw.tui.site.combine_flow import BlockPage, CombinePage
    from mmw.tui.site.home import CaSetupPage, MoveRootPage, PassphrasePage, ServeBundlePage
    from mmw.tui.site.settings_flow import AdoptedPage, CheckSignaturesPage, SuiteSettingsPage
    return [
        (VerifyPickPage(), "btn-verify-served"),
        (CaSetupPage(), "btn-ca-load"),
        (MoveRootPage("a", "main", [("main", "/x"), ("b", "/y")]), "move-root"),
        (PassphrasePage(), "ca-pass"),
        (ServeBundlePage([("20261201T000000Z", "l", 1, "oak")]), "bundle-pick"),
        (CheckSignaturesPage(), "sig-key"),
        (AdoptedPage([]), "btn-adopted-close"),
        (CombinePage("r", "l", "s", ["a", "b"], ["k"], None), "combine-days"),
        (CombinePage("pypi", "PyPI", "", [], [], {"lines": [], "blocked": []}), "combine-blocked"),
        (BlockPage("pypi", "PyPI"), "block-name"),
        (AdoptPage(root), "adopt-path"),
        (ExportPage("oak", ["elm"], [("k", "a")]), "export-known"),
        (ExportPage("oak", [], [("k", "a")]), "export-target"),
        (SuiteSettingsPage("a", "bookworm", 3, 3), "suite-keep"),
    ]


def test_far_side_pages_focus_the_default_choice(adopted, mirror_folder):  # noqa: F811
    async def check(app, pilot):
        wrong = []
        for page, want in _pages(str(mirror_folder)):
            app.push_screen(page)
            await until(pilot, lambda: app.screen is page and page.is_mounted)
            await pilot.pause(0.1)
            got = app.focused.id if app.focused is not None else None
            if got != want:
                wrong.append((type(page).__name__, got, want))
            app.pop_screen()
            await pilot.pause(0.05)
        assert not wrong, wrong
    _run(adopted, check)


def test_enter_on_the_verify_picker_verifies_served_files(adopted):  # noqa: F811
    from site_jobs import wait_job

    async def check(app, pilot):
        await _to(pilot, app, "3", "mirror")
        await pilot.press("v")
        await until(pilot, lambda: type(app.screen).__name__ == "VerifyPickPage" and app.screen.is_mounted)
        await pilot.pause(0.1)
        await pilot.press("enter")
        view = await wait_job(pilot, app, "ActionRun")
        assert view.TITLE == "Verifying"
    _run(adopted, check)


# ── 7, exposed: sections re-read at once, each noting what it saw ────────────

def test_recents_survive_threads_writing_at_once(tmp_path, monkeypatch):
    """Every section re-reads the set on its own thread, and each read notes
    what it saw: two notes at once must not fail (a failed re-read kept a
    root that had gone)."""
    import threading
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    errors, start = [], threading.Barrier(16)

    def note(i: int) -> None:
        start.wait()
        try:
            for n in range(40):
                recents.seen(f"/srv/r{i}", "set", f"r{i}")
                recents.remember(f"/srv/r{i}")
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=note, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors[:3]
    assert all(recents.last_seen(f"/srv/r{i}") for i in range(16))


# ── review: a mirror with no root reachable ──────────────────────────────────

ROOTLESS = "No root of this mirror can be reached"


async def _unplugged(app, pilot, folder, tmp_path, key, mode):
    shutil.move(folder, tmp_path / "unplugged")
    await _to(pilot, app, key, mode)
    await until(pilot, lambda: not app.mset.roots)
    await pilot.pause(0.3)


@pytest.mark.parametrize("key, mode, action", [
    ("4", "serving", "certs"), ("4", "serving", "signing_keys"), ("4", "serving", "local_update"),
    ("2", "bundles", "serve_bundle"), ("2", "bundles", "export"), ("3", "mirror", "move"),
])
def test_keys_with_no_root_say_so(adopted, mirror_folder, tmp_path, key, mode, action):  # noqa: F811
    async def check(app, pilot):
        await _unplugged(app, pilot, mirror_folder, tmp_path, key, mode)
        await app.screen.run_action(action)
        await until(pilot, lambda: ROOTLESS in _status(app))
        assert app.current_mode == mode and len(app.screen_stack) == 1
    _run(adopted, check)


def test_with_no_root_the_ways_in_are_offered(adopted, mirror_folder, tmp_path):  # noqa: F811
    async def check(app, pilot):
        await _unplugged(app, pilot, mirror_folder, tmp_path, "1", "repositories")
        app.screen.action_refresh()
        await until(pilot, lambda: app.screen.query_one("#ways-in").display)
        await _to(pilot, app, "3", "mirror")
        await until(pilot, lambda: app.screen.query_one("#ways-in").display)
        await _to(pilot, app, "2", "bundles")
        await app.screen.run_action("apply")                         # start afresh: the first apply
        await until(pilot, lambda: app.current_mode == "repositories"
                    and type(app.screen).__name__ == "PathPickPage")
    _run(adopted, check)


def test_a_fresh_mirror_replaces_one_with_no_root(adopted, mirror_folder, tmp_path):  # noqa: F811
    async def check(app, pilot):
        await _unplugged(app, pilot, mirror_folder, tmp_path, "3", "mirror")
        fresh = tmp_path / "fresh"
        make_tree(fresh / "deb.debian.org/debian", day=2)
        r = run("adopt", str(fresh), "--unverified", "--yes")      # the CLI starts afresh as well
        assert r.exit_code == 0, r.output
        app.mirror_changed()
        assert [r.info.location for r in app.mset.roots] == [str(fresh)]
    _run(adopted, check)


def test_a_move_waiting_for_the_read_is_dropped_if_you_leave(two_roots_two_repos, monkeypatch):
    import threading

    from mmw.site import ops
    real, gate = ops.set_status, threading.Event()

    async def check(app, pilot):
        await until(pilot, lambda: _status(app).startswith("2 repositor"))
        monkeypatch.setattr(ops, "set_status", lambda mset: (gate.wait(10), real(mset))[1])
        await _to(pilot, app, "3", "mirror")
        await pilot.press("m")
        await _to(pilot, app, "4", "serving")
        gate.set()
        await pilot.pause(1.0)
        assert app.current_mode == "serving" and type(app.screen).__name__ == "ServingSection"
    _run(two_roots_two_repos, check)
