"""The far-side TUI flow: first launch, placing hostnames, applying, done."""
import asyncio
import threading

from mmw.site import recents
from mmw.site.apply import apply_to_set, plan_set_apply
from mmw.site.home import read_root
from mmw.site.mset import open_set
from mmw.tui.site.app import SiteApp

from test_dry_run_totals import two_mirrors  # noqa: F401 — the shared pool fixture
from test_site_apply import _bundle
from test_site_set_apply import HOST_A, HOST_B, hosts  # noqa: F401
from waiting import shows, until
from site_jobs import close_job, job_named, job_view, stop_job, to_section  # noqa: F401

quiet = lambda *a: None  # noqa: E731


def _run(mset, check, size=(120, 40)):
    async def go():
        app = SiteApp(mset)
        async with app.run_test(size=size) as pilot:
            await check(app, pilot)
    asyncio.run(go())


def _name(app):
    return type(app.screen).__name__


def _ways_in(app) -> bool:
    """Repositories with no mirror open: the ways in, in place of the list."""
    return (_name(app) == "SiteHomePage" and bool(app.screen.query("#ways-in"))
            and app.screen.query_one("#ways-in").display)


def _ways(app):
    return app.screen.query_one("#ways-in")


def _opened(app) -> bool:
    """Repositories, showing the mirror just opened."""
    return _name(app) == "SiteHomePage" and app.mset is not None and not _ways_in(app)


def test_start_page_with_nothing_opened(tmp_path):
    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        assert app.screen.query("#start-apply") and app.screen.query("#start-open")
    _run(None, check)


def test_open_a_mirror_from_the_start_page(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    r1 = tmp_path / "r1"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place={"*": str(r1)}, say=quiet)
    recents.forget(str(r1))

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path(str(tmp_path))                        # no mirror there: offered as a root
        await until(pilot, lambda: "holds no mirror yet" in str(app.screen.query_one("#start-note").render()))
        _ways(app).open_path(str(r1))
        await until(pilot, lambda: _opened(app))
        assert str(r1) in recents.known()
    _run(None, check)


def test_first_apply_places_hosts_from_the_tui(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    r1 = tmp_path / "r1"

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).apply_path(b)
        await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#btn-place-go"))
        page = app.screen
        await until(pilot, lambda: "choose a root" in page.hosts_text())
        assert page.query_one("#btn-place-go").disabled                # new hostnames have no root yet
        page.add_root(str(r1))
        for h in (HOST_A, HOST_B):
            page.choose_root(h, str(r1))
        await until(pilot, lambda: not page.query_one("#btn-place-go").disabled)
        page.query_one("#btn-place-go").press()
        await until(pilot, lambda: job_named(app, "ApplyRun") and job_view(app).finished, timeout=30)
        done = str(job_view(app).query_one("#run-done").render())
        assert "start nginx in r1" in done and "docker compose -f ~/mmw-r1.yaml up -d" in done
    _run(None, check)
    assert read_root(str(r1)) is not None and str(r1) in recents.known()
    from mmw.site.db import SiteDB
    with SiteDB(read_root(str(r1)).home) as db:
        assert sorted(s.label for s in db.repo_states() if s.serving) == ["a", "b"]


def _applied(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    r1 = tmp_path / "r1"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place={"*": str(r1)}, say=quiet)
    return cfg, net, md, r1


def _place_page(mset, src, check):
    async def go():
        from mmw.tui.site.place import PlacePage
        app = SiteApp(mset)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _name(app) == "SiteHomePage")
            app.push_screen(PlacePage(plan_set_apply(mset, src), src, mset))
            await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#btn-place-go"))
            await check(app, pilot, app.screen)
    asyncio.run(go())


def test_known_hosts_route_themselves(hosts, tmp_path):  # noqa: F811
    from test_bundle_mmw import _change_b
    from test_snapshot_repo_versions import _change_a
    cfg, net, md, r1 = _applied(hosts, tmp_path)
    _change_a(md)
    _change_b(md)
    b = str(_bundle(cfg, net, md, tmp_path / "2"))

    async def check(app, pilot, page):
        await until(pilot, lambda: not page.query_one("#btn-place-go").disabled)
        assert page.targets == {HOST_A: "r1", HOST_B: "r1"} and "known" in page.hosts_text()
    _place_page(open_set(), b, check)


def test_needs_follow_the_placement(hosts, tmp_path, monkeypatch):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    small, big = tmp_path / "small", tmp_path / "big"
    small.mkdir()
    big.mkdir()
    from mmw.core import disk_io
    real = disk_io.ops.disk_usage
    monkeypatch.setattr(disk_io.ops, "disk_usage",
                        lambda p: real(p)._replace(free=10) if str(p).startswith(str(small)) else real(p))

    async def check(app, pilot, page):
        page.add_root(str(small))
        page.add_root(str(big))
        for h in (HOST_A, HOST_B):
            page.choose_root(h, str(small))
        await until(pilot, lambda: "✗" in page.roots_text())
        assert page.query_one("#btn-place-go").disabled
        for h in (HOST_A, HOST_B):
            page.choose_root(h, str(big))
        await until(pilot, lambda: "✗" not in page.roots_text())
        assert not page.query_one("#btn-place-go").disabled
    _place_page(None, b, check)


def test_adding_another_mirrors_root_is_refused(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1 = _applied(hosts, tmp_path)
    from mmw.site.home import init_root
    other = tmp_path / "other"
    init_root(other, name="other", set_id="elsewhere", network="elm")
    b = str(_bundle(cfg, net, md, tmp_path / "x", from_ref=None))

    async def check(app, pilot, page):
        page.add_root(str(other))
        await until(pilot, lambda: "elm" in page.status_text())
        assert str(other) not in page.roots_text()
    _place_page(open_set(), b, check)


# ── the apply screen, one repository at a time ───────────────────────────────

def test_rows_move_one_repository_at_a_time(tmp_path):
    from mmw.tui.site.apply_flow import ApplyChoice, ApplyRun
    from mmw.tui.ui.base import ThemedApp

    class Quiet(ApplyRun):
        def _run(self):
            pass
    choice = ApplyChoice("b.tar", frozenset({"ka", "kb"}), 300, (("ka", "a"), ("kb", "b")),
                         sizes=(("ka", 100), ("kb", 200)))

    async def go():
        app = ThemedApp()
        async with app.run_test(size=(120, 40)) as pilot:
            page = Quiet(choice)
            await app.screen.mount(page)
            await until(pilot, lambda: page.query("#run-repos"))
            text = lambda: str(page.query_one("#run-repos").render())  # noqa: E731
            assert text().count("waiting") == 2
            page._on_progress("repo", {"repo": "ka", "label": "a"})
            page._on_progress("receive", {"bytes": 50, "name": "example.com/a/a.deb"})
            assert text().count("▶") == 1 and "50%" in text()
            assert "a.deb" in str(page.query_one("#run-file").render())
            page._on_progress("repo", {"repo": "kb", "label": "b"})
            assert text().count("▶") == 1 and "received" in text()
            page._on_progress("switch", {"repo": "ka", "label": "a"})
            page._on_progress("switch", {"repo": "kb", "label": "b"})
            page._on_progress("done", {})
            assert text().count("✓") == 2 and "▶" not in text()
    asyncio.run(go())


def test_stop_before_switch_changes_nothing(hosts, tmp_path, monkeypatch):  # noqa: F811

    from test_site_apply import _tree
    from test_bundle_mmw import _change_b
    from test_snapshot_repo_versions import _change_a
    from mmw.site import apply as apply_mod
    cfg, net, md, r1 = _applied(hosts, tmp_path)
    _change_a(md)
    _change_b(md)
    b = str(_bundle(cfg, net, md, tmp_path / "2"))
    before = _tree(r1)
    real = apply_mod.members_of

    gate = threading.Event()             # the bundle is still arriving until the test says

    def slow(*a, **kw):
        gate.wait(30)
        return real(*a, **kw)
    monkeypatch.setattr(apply_mod, "members_of", slow)

    async def check(app, pilot):
        from mmw.tui.site.apply_flow import ApplyChoice, ApplyRun
        await until(pilot, lambda: _name(app) == "SiteHomePage")
        page = ApplyRun(ApplyChoice(b, frozenset(), 1, ()))
        app.start_job(page)
        await until(pilot, lambda: page.is_mounted and page.query("#btn-run-stop"))
        await stop_job(pilot, app)
        await until(pilot, lambda: page._stop.is_set())
        gate.set()
        await until(pilot, lambda: page.finished, timeout=20)
        assert "stopped" in str(page.query_one("#run-done").render())
        assert "stored" in str(page.query_one("#run-done").render())
    _run(open_set(), check)
    assert _tree(r1) == before


# ── review findings ──────────────────────────────────────────────────────────

def test_keys_place_a_first_bundle(hosts, tmp_path):  # noqa: F811
    """A person, not a test, places hostnames: Add a root, then Enter."""
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    r1, r2 = tmp_path / "r1", tmp_path / "r2"

    async def check(app, pilot, page):
        page.add_root(str(r1))                                     # the first root: every new hostname
        await until(pilot, lambda: page.targets == {HOST_A: str(r1), HOST_B: str(r1)})
        page.add_root(str(r2))
        await until(pilot, lambda: str(r2) in page.roots)          # opened off the screen's thread
        page.query_one("#place-hosts").focus()
        await pilot.press("enter")                                 # cycles the first hostname's root
        await until(pilot, lambda: page.targets[HOST_A] == str(r2))
        await until(pilot, lambda: not page.query_one("#btn-place-go").disabled)   # once its space is known
    _place_page(None, b, check)


def test_an_unticked_new_hostname_is_stored_and_held(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    r1 = tmp_path / "r1"
    chosen = []

    async def check(app, pilot, page):
        page.add_root(str(r1))
        page.query_one("#place-hosts").focus()
        await pilot.press("space")                                 # untick the first hostname
        await until(pilot, lambda: HOST_A not in page.ticked)
        page.dismiss = chosen.append
        page.query_one("#btn-place-go").press()
        await until(pilot, lambda: chosen)
    _place_page(None, b, check)
    (c,) = chosen
    assert set(c.place) == {HOST_A, HOST_B}                        # placed either way
    r = apply_to_set(None, b, place=c.place, only=set(c.only), say=quiet)
    merged = r.merged()
    assert len(merged.updated) == 1 and len(merged.stored_held) == 1


def test_a_root_left_by_a_stopped_first_apply_still_starts(hosts, tmp_path):  # noqa: F811
    import threading

    import pytest

    from mmw.site.apply import ApplyError, nginx_steps
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    r1 = tmp_path / "r1"
    stop = threading.Event()
    with pytest.raises(ApplyError, match="stopped"):
        apply_to_set(None, b, place={"*": str(r1)}, say=quiet, stop_event=stop,
                     progress=lambda event, **kw: event == "receive" and stop.set())
    r = apply_to_set(None, b, place={"*": str(r1)}, say=quiet)          # not remembered: placed again
    ((name, _verb, cmds),) = nginx_steps(r)
    assert cmds[-1].endswith(" up -d")               # a first start, never "recreate"


def test_needs_check_each_store_once(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.apply import placement_needs
    from mmw.site.store import Store
    cfg, net, md, r1 = _applied(hosts, tmp_path)
    b = str(_bundle(cfg, net, md, tmp_path / "x", from_ref=None))
    m = open_set()
    plan = plan_set_apply(m, b)
    calls = []
    real = Store.has
    monkeypatch.setattr(Store, "has", lambda self, c: calls.append(c) or real(self, c))
    cache = {}
    for _ in range(5):                                             # five keypresses
        placement_needs(m, plan, {h: "r1" for h in plan.hosts}, cache=cache)
    distinct = {c for d in plan.host_checksums.values() for c in d}
    assert len(calls) <= len(distinct)


def test_unchanged_rows_end_unchanged(tmp_path):
    from mmw.site.apply import ApplyResult
    from mmw.tui.site.apply_flow import ApplyChoice, ApplyRun
    from mmw.tui.ui.base import ThemedApp

    class Quiet(ApplyRun):
        def _run(self):
            pass

    async def go():
        app = ThemedApp()
        async with app.run_test(size=(120, 40)) as pilot:
            page = Quiet(ApplyChoice("b.tar", frozenset(), 1, (("ka", "a"), ("kb", "b"))))
            await app.screen.mount(page)
            await until(pilot, lambda: page.query("#run-repos"))
            page._done(ApplyResult(updated=["ka"]))
            assert "waiting" not in str(page.query_one("#run-repos").render())
    asyncio.run(go())


# ── first launch, clearer (Sam's first try) ──────────────────────────────────

def test_an_empty_folder_from_open_becomes_the_suggested_root(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    where = tmp_path / "mirror-here"
    where.mkdir()

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path(str(where))
        note = lambda: str(app.screen.query_one("#start-note").render())  # noqa: E731
        await until(pilot, lambda: "no mirror yet" in note() and "Apply a bundle" in note())
        _ways(app).apply_path(b)
        await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#place-hosts")
                    and "mirror-here" in app.screen.hosts_text())
        assert app.screen.targets == {HOST_A: str(where), HOST_B: str(where)}
    _run(None, check)


def test_reading_a_bundle_is_said_plainly(hosts, tmp_path, monkeypatch):  # noqa: F811
    import threading
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    gate = threading.Event()
    import mmw.site.apply as A
    real = A.plan_set_apply
    monkeypatch.setattr(A, "plan_set_apply", lambda *a, **k: gate.wait(10) and real(*a, **k))

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).apply_path(b)
        busy = lambda: str(app.screen.query_one("#start-note").render())  # noqa: E731
        await until(pilot, lambda: "Reading" in busy() and "1" in busy())
        assert app.screen.query_one("#start-apply").disabled
        gate.set()
        await until(pilot, lambda: _name(app) == "PlacePage")
    _run(None, check)


def test_placement_says_what_to_do_when_a_hostname_has_no_root(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))

    async def check(app, pilot, page):
        hint = lambda: str(page.query_one("#place-hint").render())  # noqa: E731
        await until(pilot, lambda: "Add a root" in hint() and "empty" in hint())
        page.add_root(str(tmp_path / "r1"))
        await until(pilot, lambda: hint() == "")
    _place_page(None, b, check)


def test_q_quits_and_escape_never_blanks_the_screen(tmp_path):
    async def go():
        app = SiteApp(None)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _ways_in(app))
            await pilot.press("escape")
            await pilot.pause()
            assert _ways_in(app)                                     # a section root: nothing behind it
            await pilot.press("q")
            await until(pilot, lambda: app.return_code is not None or not app.is_running)
    asyncio.run(go())


def test_escape_on_home_after_opening_stays_home(hosts, tmp_path):  # noqa: F811
    cfg, net, md, r1 = _applied(hosts, tmp_path)
    recents.forget(str(r1))

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path(str(r1))
        await until(pilot, lambda: _opened(app))
        await pilot.press("escape")
        await pilot.pause()
        assert _name(app) == "SiteHomePage"
    _run(None, check)


def test_every_far_side_root_picker_takes_an_ssh_location(hosts, tmp_path):  # noqa: F811
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app) and app.screen.query("#start-open"))
        app.screen.query_one("#start-open").press()
        await until(pilot, lambda: _name(app) == "PathPickPage")
        assert app.screen._remote and not app.screen._new          # opening: only what's already a root
        app.screen.dismiss(None)
        await until(pilot, lambda: _ways_in(app))
        _ways(app).apply_path(b)
        await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#btn-place-add"))
        app.screen.query_one("#btn-place-add").press()
        await until(pilot, lambda: _name(app) == "PathPickPage")
        assert app.screen._remote and app.screen._new
    _run(None, check)


def test_open_a_mirror_over_ssh_from_the_start_page(hosts, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import mset as _mset
    from mmw.site.ssh import SshError
    cfg, net, md = hosts
    r1 = tmp_path / "r1"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place={"*": str(r1)}, say=quiet)
    recents.forget(str(r1))
    real = _mset.root_at

    def over_ssh(location):                # host:/data stands for r1, as a remote mmw would answer
        if location == "nas:/data":
            return real(str(r1))
        if location == "down:/data":
            raise SshError("down: Permission denied (publickey)")
        return real(location)
    monkeypatch.setattr(_mset, "root_at", over_ssh)

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path("down:/data")
        await until(pilot, lambda: "Permission denied" in str(app.screen.query_one("#start-note").render()))
        _ways(app).open_path("nas:/data")
        await until(pilot, lambda: _opened(app))
        assert "nas:/data" in recents.known()
    _run(None, check)


def test_open_a_mirror_offers_to_install_mmw_there(tmp_path, monkeypatch):
    from mmw.core.runtime import mmw_version
    from mmw.site import mset as _mset
    from mmw.site import ssh
    from mmw.tui.site import apply_flow
    bundle = tmp_path / "b.tar"
    bundle.write_bytes(b"bundle")
    (tmp_path / f"mmw-{mmw_version()}-x86_64.tar").write_bytes(b"installer")

    def root_at(location):
        raise ssh.RemoteMmw("…", reason="mmw isn't installed on nas", installable=True)
    monkeypatch.setattr(_mset, "root_at", root_at)
    monkeypatch.setattr(ssh, "remote_arch", lambda host: "x86_64")
    monkeypatch.setattr(apply_flow, "recent_paths", lambda: [str(bundle)])

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path("nas:/data")
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
    _run(None, check)


def test_move_explains_the_whole_host_and_shows_progress(two_mirrors, tmp_path):  # noqa: F811
    from textual.widgets import DataTable, Select
    from test_site_set_ops import _one_hostname_two_roots
    _one_hostname_two_roots(two_mirrors, tmp_path)               # a and b share a hostname, in r1

    async def check(app, pilot):
        await until(pilot, lambda: _name(app) == "SiteHomePage")
        home = app.screen
        t = home.query_one("#site-repos", DataTable)
        await until(pilot, lambda: t.row_count == 2)
        mirror = await to_section(pilot, app, "mirror")            # moving is in Mirror
        await until(pilot, lambda: len(mirror._states) == 2)
        mirror._move(mirror._states[0].repo)
        await until(pilot, lambda: _name(app) == "MoveRootPage" and app.screen.query("#move-root"))
        app.screen.query_one("#move-root", Select).value = "r2"
        app.screen.query_one("#btn-move-go").press()
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        title = str(app.screen.query_one("#confirm-title").render())
        message = str(app.screen.query_one("#confirm-message").render())
        assert "whole host" in title.lower() or "whole host" in message
        assert "a and b" in message and "served from one root" in message and "tidy" in message.lower()
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "MoveRun") and job_view(app).query("#run-done"))
        page = job_view(app)
        await shows(pilot, lambda: page.query_one("#run-done").render(), "moved a and b", "recreate nginx")
        await close_job(pilot, app)
        await until(pilot, lambda: _name(app) == "SiteHomePage")
        await until(pilot, lambda: {r for r in home._root_of.values()} == {"r2"})
    _run(open_set(), check)


def test_opening_a_mirror_over_ssh_never_holds_the_screen(hosts, tmp_path, monkeypatch):  # noqa: F811
    import threading
    from mmw.site import mset as _mset
    cfg, net, md = hosts
    r1 = tmp_path / "r1"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place={"*": str(r1)}, say=quiet)
    recents.forget(str(r1))
    gate, real = threading.Event(), _mset.root_at
    monkeypatch.setattr(_mset, "root_at", lambda loc: (gate.wait(20), real(str(r1) if loc == "nas:/d" else loc))[1])

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path("nas:/d")                          # returns at once
        await until(pilot, lambda: "opening nas:/d" in str(app.screen.query_one("#start-note").render()))
        gate.set()
        await until(pilot, lambda: _opened(app))
    _run(None, check)


def test_placing_on_an_ssh_root_never_holds_the_screen(hosts, tmp_path, monkeypatch):  # noqa: F811
    import threading
    from mmw.site import mset as _mset
    cfg, net, md = hosts
    b = str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None))
    gate = threading.Event()
    monkeypatch.setattr(_mset, "root_at", lambda loc: (gate.wait(20), None)[1])

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).apply_path(b)
        await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#btn-place-go"))
        page = app.screen
        page.add_root("nas:/d")                                 # returns at once
        await until(pilot, lambda: "nas:/d" in str(page.query_one("#page-status").render()))
        gate.set()
        await until(pilot, lambda: "nas:/d" in page.roots)
    _run(None, check)


def test_installing_mmw_over_ssh_shows_it_going(tmp_path, monkeypatch):
    from mmw.core.runtime import mmw_version
    from mmw.site import mset as _mset
    from mmw.site import ssh
    from mmw.tui.site import apply_flow
    bundle = tmp_path / "b.tar"
    bundle.write_bytes(b"bundle")
    tar = tmp_path / f"mmw-{mmw_version()}-x86_64.tar"
    tar.write_bytes(b"x" * 3_000_000)
    installed = []

    def root_at(location):
        if not installed:
            raise ssh.RemoteMmw("…", reason="mmw isn't installed on nas", installable=True)
        return None
    monkeypatch.setattr(_mset, "root_at", root_at)
    monkeypatch.setattr(ssh, "remote_arch", lambda host: "x86_64")
    monkeypatch.setattr(apply_flow, "recent_paths", lambda: [str(bundle)])

    def install(host, t, progress=None):
        with open(t, "rb") as fh:
            while chunk := fh.read(1 << 20):
                progress(len(chunk))
        installed.append(host)
    monkeypatch.setattr(ssh, "install_remote", install)

    async def check(app, pilot):
        await until(pilot, lambda: _ways_in(app))
        _ways(app).open_path("nas:/data")
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "InstallRun") and job_view(app).query("#run-done")
                    and "installed" in str(job_view(app).query_one("#run-done").render()))
        assert "3.0 MB" in str(job_view(app).query_one("#run-rate").render())
        await close_job(pilot, app)
        await until(pilot, lambda: _ways_in(app)
                    and "holds no mirror yet" in str(app.screen.query_one("#start-note").render()))
    _run(None, check)


def test_another_networks_new_repository_is_offered_unticked(two_mirrors, tmp_path, monkeypatch):  # noqa: F811
    """A bundle from another network: what this mirror doesn't hold is
    listed unticked; ticking it leads to placing its hostname."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from test_bundle_mmw import _mmw
    from test_site_apply_timeline import _add_c
    cfg, net, md = _mmw(two_mirrors)
    r1 = tmp_path / "r1"
    apply_to_set(None, str(_bundle(cfg, net, md, tmp_path / "1", from_ref=None)), place={"*": str(r1)}, say=quiet)
    elm = net.model_copy(update={"name": "elm", "root": tmp_path / "pub-elm"})
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [net, elm]})
    b = str(_bundle(cfg2, elm, md, tmp_path / "y", from_ref=None))

    async def check(app, pilot):
        await until(pilot, lambda: _name(app) == "SiteHomePage")
        await app.resume_bundle(b)
        await until(pilot, lambda: _name(app) == "DeployPage" and app.screen.query("#deploy-repos"))
        sel = app.screen.query_one("#deploy-repos")
        assert sel.selected == [] and "c" in str(sel.get_option_at_index(0).prompt)
        sel.select_all()
        app.screen.query_one("#btn-deploy-go").press()
        await until(pilot, lambda: _name(app) == "PlacePage")
    _run(open_set([str(r1)]), check)


def test_move_shows_what_moved_incomplete(two_mirrors, tmp_path):  # noqa: F811
    from textual.widgets import DataTable, Select
    from mmw.site import ops
    from mmw.site.db import SiteDB
    from mmw.site.tracks import PointDraft
    from test_site_set_ops import _one_hostname_two_roots
    _one_hostname_two_roots(two_mirrors, tmp_path)
    root, key = ops.on_repo(open_set(), "a")
    with SiteDB(root.home) as db:
        track = f"{db.repo_state(key).bases[0]}/dists/sid"
        tid = db.ensure_track(key, track, {"Suite": "sid"})
        db.import_point(tid, PointDraft(track, "release:" + "cd" * 32, "20261101T000000Z", {"Suite": "sid"},
                                        {f"{track}/InRelease": "e" * 64}), {"e" * 64: 1}, "20261101T000000Z", None)

    async def check(app, pilot):
        await until(pilot, lambda: _name(app) == "SiteHomePage")
        t = app.screen.query_one("#site-repos", DataTable)
        await until(pilot, lambda: t.row_count == 2)
        mirror = await to_section(pilot, app, "mirror")
        await until(pilot, lambda: len(mirror._states) == 2)
        mirror._move(mirror._states[0].repo)
        await until(pilot, lambda: _name(app) == "MoveRootPage" and app.screen.query("#move-root"))
        app.screen.query_one("#move-root", Select).value = "r2"
        app.screen.query_one("#btn-move-go").press()
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: job_named(app, "MoveRun") and job_view(app).query("#run-done"))
        page = job_view(app)
        await shows(pilot, lambda: page.query_one("#run-done").render(),
                    "sid 2026-11-01: moved incomplete", "1 file(s) not in r1's store")
    _run(open_set(), check)


def test_start_explains_a_missing_root(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from mmw import cli
    from mmw.commands.site import manage

    location = str(tmp_path / "unmounted")
    recents.remember(location)

    async def check(app):
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _ways_in(app) and bool(app.screen.query("#start-none")))
            assert f"mmw site open {location}" in str(app.screen.query_one("#start-none").render())

    monkeypatch.setattr(cli, "_run_tui", lambda app: asyncio.run(check(app)))
    assert manage() == 0
