"""Audit round 3, group H: both TUIs — buttons that did nothing, a save that
froze a network, a gone repository or CA ending the app, a tick that didn't
count, a dead run's lock, and the commands that opened a TUI nobody could see."""
import asyncio
import errno
import io
import shutil

import pytest
from textual.widgets import Button, Checkbox, Input, SelectionList
from typer.testing import CliRunner

from mmw import cli
from mmw.core import config
from mmw.core.words import words
from mmw.site import ops
from mmw.site.lock import LOCK
from mmw.tui.network_screens import EditNetworkPage, build_axes
from site_jobs import job_view, to_section, wait_job
from site_points import nth
from test_audit3_networks import U, V, _bundle
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_sections import adopted, body_text, mirror_folder  # noqa: F401
from test_site_sections import _run as _site
from test_site_tui import _rows, _three, env  # noqa: F401
from test_site_tui_audit import _pick_version
from test_tui_networks_page import _cfg, _done
from test_tui_networks_page import _run as _nets
from test_tui_settings_page import _run as _settings
from test_tui_settings_page import _save, _status
from waiting import until

SRC = "https://deb.example.com/debian"


def _name(app):
    return type(app.screen).__name__


def _said(app):
    return str(app.screen.query_one("#page-status").render())


def _asked(app):
    """What the question on the screen says ("" when there is none)."""
    if _name(app) != "ConfirmDialog" or not app.screen.query("#confirm"):
        return ""
    return " ".join(str(w.render()) for w in app.screen.query("Label"))


def _open():
    from mmw.site.mset import open_set
    return open_set()


def _unit(source, suite="bookworm"):
    return config.MirrorConfig(name=f"{source[-3:]}-{suite}", provider="apt", source=source, source_url=source,
                               arch="amd64", suite=suite, component="main")


# ── 2, 88: no terminal ───────────────────────────────────────────────────────

@pytest.fixture
def conf(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_CFG_DIR", cli._CFG_DIR)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config.save(_cfg(tmp_path, "lab", "dgx"), tmp_path)
    return tmp_path


@pytest.mark.parametrize("args,instead", [
    (["manage"], "mmw manage --quiet"), (["sync"], "mmw sync --quiet"), (["sync", "--dry-run"], "mmw sync --quiet"),
    (["sync", "--as-of", "2026-01-01"], "mmw sync --quiet"), (["publish"], "mmw publish --quiet"),
    (["publish", "-n", "lab"], "mmw publish --quiet"), (["init"], "--from-bundle"),
    (["init", "--force"], "--from-bundle"), (["site", "manage"], "mmw site status")])
def test_without_a_terminal_a_tui_command_says_what_to_run_and_ends(conf, args, instead):
    r = CliRunner().invoke(cli.app, ["--config", str(conf), *args])
    assert r.exit_code == 2, r.output
    assert "no terminal" in r.output and instead in " ".join(r.output.split())


def test_publish_n_opens_on_that_network_and_refuses_an_unknown_one(conf, monkeypatch):
    apps = []
    monkeypatch.setattr(cli, "_run_tui", apps.append)
    assert CliRunner().invoke(cli.app, ["--config", str(conf), "publish", "-n", "lab"]).exit_code == 0
    r = CliRunner().invoke(cli.app, ["--config", str(conf), "publish", "-n", "nope"])
    assert r.exit_code == 1 and "nope" in r.output and "lab" in r.output and len(apps) == 1

    async def go():
        async with apps[0].run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _name(apps[0]) == "NetworksPage" and apps[0].screen.highlighted() is not None)
            assert apps[0].screen.highlighted().name == "lab"          # not dgx, the first
    asyncio.run(go())


def test_publish_allow_incomplete_runs_headless(conf, monkeypatch):
    got = {}
    monkeypatch.setattr("mmw.commands.publish.run", lambda _dir, **kw: got.update(kw) or 0)
    r = CliRunner().invoke(cli.app, ["--config", str(conf), "publish", "-n", "lab", "--allow-incomplete"])
    assert r.exit_code == 0, r.output
    assert got["network"] == "lab" and got["allow_incomplete"] is True


# ── 82, 83, 84: Networks ─────────────────────────────────────────────────────

def test_the_publish_button_opens_the_publish_form(tmp_path, monkeypatch):
    async def check(app, pilot):
        assert await pilot.click("#btn-net-publish")
        await until(pilot, lambda: _name(app) == "PublishPickPage")
    _nets(tmp_path, check, monkeypatch=monkeypatch, cfg=_cfg(tmp_path, "lab", root=tmp_path / "pub"))


def test_every_button_of_both_tuis_does_something():
    """A button whose id nothing else in the source names has no handler."""
    import re
    from pathlib import Path
    text = "\n".join(p.read_text() for p in Path(cli.__file__).parent.joinpath("tui").rglob("*.py"))
    ids = re.findall(r'yield Button\([^\n]*?id="([a-z0-9-]+)"', text)
    assert len(ids) > 60
    groups = ("btn-clash-", "mode-")                                    # read by their prefix
    assert [i for i in ids if not i.startswith(groups) and len(re.findall(rf"{i}\b(?!-)", text)) < 2] == []


def _edit(units, select, change=None):
    """The network Edit saves, with `select` stored and `change(page)` done first."""
    net = config.NetworkConfig(name="lab", select=select)
    out = []

    async def go():
        from mmw.tui.ui.base import ThemedApp
        app = ThemedApp()
        async with app.run_test(size=(120, 40)) as pilot:
            page = EditNetworkPage(net, units)
            app.push_screen(page, out.append)
            await until(pilot, lambda: page.is_mounted and page.query("#repo-checklist"))
            if change is not None:
                change(page)
                await pilot.pause()
            page.query_one("#btn-save", Button).press()
            await until(pilot, lambda: bool(out))
    asyncio.run(go())
    return out[0]


A, B = "http://h.test/u-1", "http://h.test/u.1"


def test_a_network_of_everything_stays_one_when_saved_unchanged():
    assert _edit([_unit(A), _unit("http://h.test/v")], []).select == []


def test_unticking_one_of_everything_is_a_list_of_the_rest():
    got = _edit([_unit(A), _unit("http://h.test/v")], [], lambda p: p.query_one("#repo-checklist").deselect(A))
    assert [s.source for s in got.select] == ["http://h.test/v"]


def test_a_stored_list_is_saved_as_it_was():
    """Naming all there is today isn't "all", and what isn't mirrored yet isn't dropped."""
    select = [config.NetworkSelect(source=A, suites=["bookworm", "trixie"]),
              config.NetworkSelect(source="http://h.test/later", suites=["x"])]
    got = _edit([_unit(A)], select)
    assert [(s.source, s.suites) for s in got.select] == [(A, ["bookworm", "trixie"]), ("http://h.test/later", ["x"])]


def test_ticking_the_last_missing_suite_means_all():
    select = [config.NetworkSelect(source=A, suites=["bookworm"])]
    got = _edit([_unit(A), _unit(A, "trixie")], select,
                lambda p: p.query_one("#" + p._axes[0]._id("suites"), SelectionList).select_all())
    assert got.select[0].suites == []


def test_addresses_that_differ_in_punctuation_have_their_own_boxes():
    axes = build_axes([_unit(A), _unit(B)], [])
    assert len({a.block_id() for a in axes}) == len({a._id("suites") for a in axes}) == 2
    got = _edit([_unit(A), _unit(B)], [], lambda p: p.query_one("#repo-checklist").deselect(B))
    assert [s.source for s in got.select] == [A]


# ── 92: the connected side's small ones ──────────────────────────────────────

def test_settings_takes_no_absurd_number(tmp_path):
    async def check(app, pilot):
        app.screen.query_one("#settings-max-connections", Input).value = "99999999999999999999"
        await _save(app, pilot)
        assert "at most 1,000" in _status(app)
        assert config.load(tmp_path).settings.max_connections == 8
    _settings(tmp_path, check)


def test_revert_puts_the_update_check_back(tmp_path):
    async def check(app, pilot):
        box = app.screen.query_one("#settings-update-check", Checkbox)
        box.value = False
        app.screen.query_one("#btn-settings-revert", Button).press()
        await until(pilot, lambda: box.value is True)
    _settings(tmp_path, check)


def test_a_tilde_is_the_home_folder_wherever_a_path_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "me"))
    s = config.Settings(mirror_dir="~/pool", database="~/fast/mmw.db")
    n = config.NetworkConfig(name="n", root="~/pub", bundle_dir="~/out")
    assert [s.mirror_dir, s.database, n.root, n.bundle_dir] == [
        tmp_path / "me" / x for x in ("pool", "fast/mmw.db", "pub", "out")]


def test_setup_refuses_a_number_that_is_none(tmp_path):
    from mmw.tui.app import MmwApp

    async def go():
        app = MmwApp(None, tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: app.screen.query("#max-connections"))
            app.screen.query_one("#max-connections", Input).value = "abc"
            app.screen.query_one("#btn-wizard-next", Button).press()
            await until(pilot, lambda: "whole number" in _said(app))
            assert app.screen.step == 0
    asyncio.run(go())


def test_a_toast_leaves_the_action_bar_free_and_shows_brackets(tmp_path):
    from textual.widgets._toast import Toast
    from mmw.tui.app import MmwApp
    config.save(_cfg(tmp_path, "lab"), tmp_path)

    async def go():
        app = MmwApp(config.load(tmp_path), tmp_path, initial_section="settings")
        async with app.run_test(size=(80, 24), notifications=True) as pilot:
            await _done(app, pilot)
            app.notify("Something [/finished] a moment ago and says so in a line or two.")
            await until(pilot, lambda: any(t.region.height for t in app.screen.query(Toast)))
            toast, save = app.screen.query(Toast).first(), app.screen.query_one("#btn-settings-save")
            assert toast.region.bottom <= save.region.y, (toast.region, save.region)
            assert "[/finished]" in str(toast.render())
    asyncio.run(go())


def test_help_shows_its_close_button_on_a_small_screen(tmp_path, monkeypatch):
    config.save(_cfg(tmp_path, "lab"), tmp_path)

    async def go():
        from mmw.tui.app import MmwApp
        app = MmwApp(config.load(tmp_path), tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await _done(app, pilot)
            await pilot.press("question_mark")
            await until(pilot, lambda: app.screen.query("#btn-help-close"))
            await pilot.pause()
            assert app.screen.region.contains_region(app.screen.query_one("#btn-help-close").region)
    asyncio.run(go())


def test_update_is_a_button_and_looks_when_nothing_was_found_yet(tmp_path, monkeypatch):
    from mmw.core import update
    monkeypatch.setattr(update, "newest_release", lambda **_: update.current_version())

    async def check(app, pilot):
        notes = []
        app.notify = lambda m, **_: notes.append(m)
        app.screen.query_one("#btn-settings-update", Button).press()
        await until(pilot, lambda: any("is the newest" in n for n in notes))
    _settings(tmp_path, check)


def test_errors_are_said_in_words(tmp_path):
    with pytest.raises(ValueError) as bad:
        config.LocalAptSource(provider="apt-local", url="", folder="", key="k")
    assert words(bad.value).startswith("url must be the http(s) address") and "validation" not in words(bad.value)
    with pytest.raises(ValueError) as bad:
        config.Settings(mirror_dir="x", max_connections="many")
    assert words(bad.value).startswith("max_connections: input should be")
    assert words(IsADirectoryError(errno.EISDIR, "Is a directory", "/k")) == "/k: is a directory"
    cfg = _cfg(tmp_path, "lab", root=tmp_path / "pub")           # then the pool goes inside it
    with pytest.raises(ValueError) as bad:
        config.save(cfg.model_copy(update={"settings": config.Settings(mirror_dir=tmp_path / "pub" / "in")}), tmp_path)
    assert "validation error" not in str(bad.value) and "network 'lab'" in str(bad.value)


def test_passing_over_sources_reads_no_history_for_each(tmp_path, monkeypatch):
    from mmw.commands import history
    from mmw.tui.app import MmwApp
    asked = []
    monkeypatch.setattr(history, "repo_line", lambda cfg, repo: asked.append(repo) or "1 point")
    cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path / "pool"), sources=[
        config.SourceConfig(url=f"http://h.test/r{n:02d}", suites=["s"], components=["main"], arches=["amd64"])
        for n in range(20)])
    config.save(cfg, tmp_path)

    async def go():
        app = MmwApp(cfg, tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await _done(app, pilot)
            asked.clear()
            page = app.screen
            for i in range(1, 16):
                page.query_one("#repo-list").index = i
            await until(pilot, lambda: page._repo_of(page.highlighted()) in asked)
            assert len(asked) < 5, asked
    asyncio.run(go())


# ── 94: an adopted repository moves on with the TUI's first bundle ───────────

def _adopt(tmp_path, day=1):
    """U's tree of `day`, adopted in place: no network yet, a name of its own."""
    from apt_tree import make_tree
    root = tmp_path / "www"
    make_tree(root / "u.test/debian", day=day)
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(root), "--unverified", "--yes"])
    assert r.exit_code == 0, r.output
    return root


def test_the_review_names_an_adopted_repository_as_it_is_here(tmp_path):
    from mmw.site.apply import apply_to_set, plan_apply, plan_set_apply
    _adopt(tmp_path)
    src = _bundle(tmp_path, "oak", 9, {U: ["bookworm"], V: ["x"]})
    mset = _open()
    [(_root, here)] = ops.set_status(mset)
    plan = plan_apply(mset, src)
    row = next(r for r in plan.rows if r.repo == here.repo)
    assert row.serving_date is not None and not row.held
    assert {r.repo for r in plan.rows} == {r for rs in plan_set_apply(mset, src).hosts.values() for r in rs}
    # Every box ticked, as the review hands it over: it isn't taken for unticked, and held.
    apply_to_set(mset, src, place={"*": mset.roots[0].info.location}, only={r.repo for r in plan.rows})
    assert not any(st.held for _n, st in ops.set_status(_open()))


# ── 95, 96, 97: nothing ends the app ─────────────────────────────────────────

async def _on_home(app, pilot, home_dir, n=1):
    await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
    return await _pick_version(app, pilot, "a", nth(home_dir, "a", n))


@pytest.mark.parametrize("action", ["hold", "label", "delete", "changes", "combine", "forward", "suite_settings",
                                    "serve", "packages"])
@pytest.mark.parametrize("gone", ["repository", "host"])
def test_a_repository_or_host_gone_never_ends_the_app(env, tmp_path, monkeypatch, action, gone):  # noqa: F811
    from mmw.site.mset import LocalRoot, MirrorSet
    from mmw.site.ssh import SshError
    _cfg_, home_dir, _root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        page = await _on_home(app, pilot, home_dir)
        if gone == "host":
            def down(*_a, **_k):
                raise SshError("can't reach mirrorhost")
            for name in ("hold", "label", "delete", "diff", "forward", "history", "serve_preview", "keep_setting"):
                monkeypatch.setattr(LocalRoot, name, down)
            monkeypatch.setattr(MirrorSet, "root_for_repo", down)
        else:
            def missing(self, ref):
                raise KeyError(f"no repository {ref!r}")
            monkeypatch.setattr(MirrorSet, "root_for_repo", missing)
        getattr(page, f"action_{action}")()
        await pilot.pause(0.3)
        if app.screen is not page:                    # a page or question opened: answered, its work then fails in words
            for b in ("#confirm", "#btn-label-save"):
                if app.screen.query(b):
                    app.screen.query_one(b).press()
                    break
            await pilot.pause(0.3)
        assert app.is_running and app._exception is None
    _site(_open(), check)


def test_serving_the_point_already_served_pins_it(env, tmp_path):  # noqa: F811
    _cfg_, home_dir, _root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        page = await _on_home(app, pilot, home_dir, 3)                # a serves its third
        assert page.selected_point()[2] == "serving"
        page.action_serve()
        await until(pilot, lambda: "Serve" in _asked(app))
        app.screen.query_one("#confirm").press()
        view = await wait_job(pilot, app, "SwitchRun")
        assert view.succeeded and "pinned there" in str(view.query_one("#run-done").render())
    _site(_open(), check)
    assert any(t.pinned is not None for t, _p in _open().root_for_repo("a")[0].history(_open().root_for_repo("a")[1]))


def test_signing_with_the_ca_gone_says_so(adopted, tmp_path):  # noqa: F811
    from mmw.site import certs
    crt, key = certs.make_ca(tmp_path / "usb", "lab CA", None)
    certs.load_ca(crt, key, None)
    shutil.rmtree(tmp_path / "usb")

    async def check(app, pilot):
        (await to_section(pilot, app, "serving")).action_certs()
        await until(pilot, lambda: _name(app) == "CaSetupPage" and app.screen.query("#ca-setup-text"))   # said, and another offered
        said = str(app.screen.query_one("#ca-setup-text").render())
        assert app._exception is None and "ca.crt" in said and "Errno" not in said
    _site(adopted, check)


# ── 98: a tick on the placing page counts ────────────────────────────────────

def test_a_hostname_unticked_while_placing_stays_unticked(tmp_path):
    from mmw.site.apply import apply_to_set
    one, two = tmp_path / "one", tmp_path / "two"
    apply_to_set(None, _bundle(tmp_path, "oak", 1, {U: ["s"], V: ["x"]}),
                 place={"u.test": str(one), "v.test": str(two)})
    shutil.move(two, tmp_path / "away")                               # V's root isn't here now
    src = _bundle(tmp_path, "oak", 2, {U: ["s"], V: ["x"], "https://w.test/w": ["y"]})

    async def check(app, pilot):
        page = await to_section(pilot, app, "bundles")
        page._plan(src)
        await until(pilot, lambda: _name(app) == "PlacePage" and app.screen.query("#place-hosts")
                    and app.screen.query_one("#place-hosts").row_count == 3)
        place = app.screen
        place.choose_root("w.test", next(iter(place._plan.locations)))
        place.ticked -= {"u.test"}
        place._refresh()
        await until(pilot, lambda: not place.query_one("#btn-place-go").disabled)
        place.query_one("#btn-place-go").press()
        await until(pilot, lambda: _name(app) == "ApplyReviewPage" and app.screen.query("#review-repos"))
        boxes = app.screen.query_one("#review-repos", SelectionList)
        assert set(boxes.selected) == {"https://w.test/w"}
        assert "held back" in str(boxes.get_option_at_index([o.value for o in boxes.options].index(V)).prompt)
        app.screen.query_one("#btn-review-go").press()
        await wait_job(pilot, app, "ApplyRun")
    _site(_open(), check)
    states = {st.repo: st for _n, st in ops.set_status(_open())}
    assert states[U].held and not states["https://w.test/w"].held


# ── 101: a dead run's lock ───────────────────────────────────────────────────

def _dead_lock(home, who=None):
    import socket
    (home / LOCK).write_text(f"{who or socket.gethostname()} 4194304 2026-12-22T10:00:00\n")


def test_a_dead_runs_lock_is_offered_to_be_broken_where_it_refuses(env, tmp_path):  # noqa: F811
    _cfg_, home_dir, _root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        page = await _on_home(app, pilot, home_dir)
        _dead_lock(home_dir)
        page.action_hold()
        await until(pilot, lambda: "that run is gone" in _asked(app))
        app.screen.query_one("#confirm").press()
        await until(pilot, lambda: not (home_dir / LOCK).exists())
        await until(pilot, lambda: _name(app) == "SiteHomePage" and not page._acting())
        page.action_hold()
        await until(pilot, lambda: any(st.held for st in page._states))
    _site(_open(), check)


def test_a_job_refused_by_a_dead_runs_lock_offers_it_too(env, tmp_path):  # noqa: F811
    _cfg_, home_dir, _root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        page = await to_section(pilot, app, "mirror")
        _dead_lock(home_dir, "otherhost")                              # another machine's: it can't be told
        page._tidy()
        await until(pilot, lambda: "another machine" in _asked(app))
        assert "Break lock…" in str(job_view(app).query_one("#run-done").render())     # not a command to type
    _site(_open(), check)


def test_a_dead_lock_is_shown_at_once_and_a_live_one_only_when_asked(env, tmp_path):  # noqa: F811
    from mmw.site.lock import SiteLock
    _cfg_, home_dir, _root, _ = _three(env, tmp_path)

    async def check(app, pilot):
        page = await _on_home(app, pilot, home_dir)
        assert not page.query_one("#site-lock-row").display
        with SiteLock(home_dir):
            page.action_hold()
            await until(pilot, lambda: "still running" in _said(app))
            await pilot.pause(0.3)
            assert _name(app) == "SiteHomePage"                        # a run still working: nothing offered
            mirror = await to_section(pilot, app, "mirror")
            assert "break_lock" in mirror.MORE                         # but there, for one that hangs
            mirror.action_break_lock()
            await until(pilot, lambda: "still running" in _asked(app))
            app.screen.dismiss(False)
            assert (home_dir / LOCK).exists()
        _dead_lock(home_dir)
        await to_section(pilot, app, "repositories")
        await until(pilot, lambda: page.query_one("#site-lock-row").display)
    _site(_open(), check)


# ── 102: a root down at the start ────────────────────────────────────────────

def test_a_mirror_out_of_reach_at_the_start_comes_back_by_itself(adopted, mirror_folder, tmp_path):  # noqa: F811
    from mmw.site.mset import MirrorGone
    away = tmp_path / "away"
    shutil.move(mirror_folder, away)
    with pytest.raises(MirrorGone) as gone:
        _open()

    async def go():
        from mmw.tui.site.app import SiteApp
        app = SiteApp(gone.value.rootless(), str(gone.value), gone=True)            # as `mmw site manage` opens it
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _name(app) == "SiteHomePage" and app.screen.is_mounted)
            for section in ("bundles", "serving", "settings"):
                await to_section(pilot, app, section)
                await until(pilot, lambda: str(mirror_folder) in body_text(app))
                assert "No mirror" not in body_text(app)
            shutil.move(away, mirror_folder)
            await to_section(pilot, app, "repositories")
            await until(pilot, lambda: len(_rows(app, "site-repos")) == 1)
            assert "Serving" in str((await to_section(pilot, app, "serving")).TITLE)
            await until(pilot, lambda: "https:" in body_text(app))
    asyncio.run(go())


def test_a_mirror_whose_host_is_down_has_no_wrong_title():
    from mmw.site.mset import MirrorSet
    from mmw.tui.site.app import SiteApp
    app = SiteApp(MirrorSet("s", "", [], ["r"], {"r": "can't reach host"}), "")
    assert app.title == "mmw (far side)" and "can't reach host" in app.sub_title


def test_a_mirror_another_terminal_made_is_found_by_refresh(mirror_folder):  # noqa: F811
    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query("#start-upgrade"))
        r = await asyncio.to_thread(CliRunner().invoke, cli.app,
                                    ["site", "adopt", str(mirror_folder), "--unverified", "--yes"])
        assert r.exit_code == 0, r.output
        app.screen.action_refresh()
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 1)
    _site(None, check)


# ── 106: the far side's small ones ───────────────────────────────────────────

def test_the_last_bundle_is_chosen_when_the_picker_opens(tmp_path):
    from mmw.tui.path_pick import PathPickPage
    from mmw.tui.ui.base import ThemedApp
    for n in "abc":
        (tmp_path / f"{n}.tar").write_bytes(b"")
    out = []

    async def go():
        app = ThemedApp()
        async with app.run_test(size=(100, 30)) as pilot:
            app.push_screen(PathPickPage("Apply", start=str(tmp_path / "b.tar"), dirs_only=False,
                                         suffixes=(".tar",)), out.append)
            await until(pilot, lambda: app.screen.query("#path-tree") and len(app.screen.query_one("#path-tree").root.children) == 3)
            await pilot.pause(0.2)
            assert app.screen.query_one("#path-input", Input).value == str(tmp_path / "b.tar")
            app.screen.query_one("#btn-use").press()
            await until(pilot, lambda: bool(out))
    asyncio.run(go())
    assert out == [str(tmp_path / "b.tar")]


def test_send_history_asks_before_it_replaces_a_file(env, tmp_path):  # noqa: F811
    _three(env, tmp_path)
    mine = tmp_path / "thesis.tar"
    mine.write_text("precious")

    async def check(app, pilot):
        page = await to_section(pilot, app, "bundles")
        await until(pilot, lambda: bool(page._states))
        page.action_export()
        await until(pilot, lambda: _name(app) == "ExportPage" and app.screen.query("#export-out"))
        app.screen.query_one("#export-target", Input).value = "third"
        app.screen.query_one("#export-out", Input).value = str(mine)
        export = app.screen
        await until(pilot, lambda: export._plan is not None)
        export.query_one("#btn-export-go").press()
        await until(pilot, lambda: "is no bundle" in _asked(app))
        app.screen.query_one("#cancel").press()
        await until(pilot, lambda: app.screen is export)
        assert mine.read_text() == "precious"
    _site(_open(), check)


def test_the_cli_replaces_only_a_bundle_unasked(env, tmp_path):  # noqa: F811
    _three(env, tmp_path)
    out = tmp_path / "x.tar"
    send = ["site", "bundle", "--to", "third", "--all", "--out", str(out)]
    out.write_text("precious")
    r = CliRunner().invoke(cli.app, send)
    assert r.exit_code == 1 and "--yes" in r.output and out.read_text() == "precious"
    assert CliRunner().invoke(cli.app, [*send, "--yes"]).exit_code == 0
    assert CliRunner().invoke(cli.app, send).exit_code == 0            # a script's last bundle, as ever
    r = CliRunner().invoke(cli.app, [*send[:-1], str(tmp_path)])
    assert r.exit_code == 1 and "is a folder" in r.output


def test_a_mirror_without_a_network_names_its_bundle(tmp_path):
    from mmw.site.export import default_name
    assert default_name(None, "x").startswith("mirror-to-x-") and default_name("", "x").startswith("mirror-to-x-")


def test_tidy_asks_in_a_terminal(env, tmp_path, monkeypatch):  # noqa: F811
    from mmw.commands import site
    _three(env, tmp_path)
    tidied = []
    monkeypatch.setattr(ops, "tidy_set", lambda mset, progress=None: tidied.append(1) or [])
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert site.tidy() == 1 and not tidied
    assert site.tidy(yes=True) == 0 and tidied


def test_verify_that_finds_something_is_no_success(env, tmp_path):  # noqa: F811
    _cfg_, _home, root, _ = _three(env, tmp_path)
    next(p for p in root.rglob("*.deb") if ".mmw" not in p.parts and "@" not in str(p)).unlink()

    async def check(app, pilot):
        (await to_section(pilot, app, "mirror"))._verify_served()
        view = await wait_job(pilot, app, "ActionRun")
        assert str(view.query_one("#run-done").render()).startswith("✗ 1 problem")
        assert app.section("activity").done_log[-1][2] is False
    _site(_open(), check)


def test_clean_up_says_how_many_it_really_deleted():
    size = "{} B".format
    assert ops.cleaned_words([ops.Cleaned(5, 2), ops.Cleaned(1, 1)], 3, size) == "3 point(s) — 6 B freed"
    assert ops.cleaned_words([ops.Cleaned(5, 1)], 3, size).startswith("1 of 3 point(s) — 5 B freed; the others are kept")
    assert ops.cleaned_words([ops.Cleaned(5)], 3, size) == "3 point(s) — 5 B freed"       # an older mmw over ssh


def test_settings_typed_and_not_saved_survive_a_look_elsewhere(adopted):  # noqa: F811
    async def check(app, pilot):
        page = await to_section(pilot, app, "settings")
        await until(pilot, lambda: page.query("#set-keep"))
        page.query_one("#set-keep", Input).value = "7"
        await to_section(pilot, app, "mirror")
        await to_section(pilot, app, "settings")
        await until(pilot, lambda: "Not saved yet" in body_text(app))
        assert page.query_one("#set-keep", Input).value == "7"
        page.action_save()
        await until(pilot, lambda: "keeps the newest 7" in _said(app) and "Not saved yet" not in body_text(app))
        assert adopted.roots[0].keep_setting() == 7
    _site(adopted, check)


def test_a_pypi_mirror_from_wheels_with_no_mirror_asks_for_both_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.query("#ways-in"))
        app.screen.action_pypi_from_folder()
        await until(pilot, lambda: _name(app) == "PathPickPage")
    _site(None, check)


def test_a_bracketed_folder_is_named_whole(tmp_path):
    from mmw.tui.ui.markup import escape
    from textual.content import Content
    for name in ("r [old]", "r [b]x", "r [$zz]", "r[/x", "r [1]"):
        assert Content.from_markup(f"[b]{escape(name)}[/b] held a mirror").plain == f"{name} held a mirror"


def test_shared_words_name_the_tuis_own_way(adopted):  # noqa: F811
    async def check(app, pilot):
        for said, here in (("nothing new for x — --all sends everything again", "--all"),
                           ("U is held: mmw site forward 'U' first", "mmw site"),
                           ("also had arm64: mmw site combine 'U' 2026-09-04 2026-09-03 --track noble --key KEY serves both", "mmw site"),
                           ("re-signing needs a key — --resign KEY", "--resign"),
                           ("its root isn't here — mount it, then: mmw site open PATH", "mmw site"),
                           ("in use by h 1: mmw site verify --break-lock", "mmw site")):
            assert here not in app.status_words(said), app.status_words(said)
    _site(adopted, check)


def test_repositories_fits_80_columns(env, tmp_path):  # noqa: F811
    _three(env, tmp_path)

    async def check(app, pilot):
        await until(pilot, lambda: len(_rows(app, "site-repos")) == 2)
        for b in app.screen.query("#site-version-actions Button"):
            assert app.screen.region.contains_region(b.region), (b.id, b.region)
    _site(_open(), check, size=(80, 24))


def test_removing_a_package_is_asked(monkeypatch, tmp_path):
    from textual.widgets import ListView
    from mmw.site import layers
    from mmw.tui.site.packages import SitePackagesPage
    from mmw.tui.ui.base import ThemedApp
    from mmw.site.home import init_root
    home = init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    monkeypatch.setattr(layers, "list_site_packages", lambda *_a: [("PyPI", "", "x-1.whl", "pypi")])
    removed = []
    monkeypatch.setattr(layers, "remove_site_package", lambda *a, **k: removed.append(a))
    monkeypatch.setattr(SitePackagesPage, "_relayer", lambda self: "served")

    async def go():
        app = ThemedApp()
        async with app.run_test(size=(100, 30)) as pilot:
            page = SitePackagesPage(home, None, "pypi")
            app.push_screen(page)
            await until(pilot, lambda: page.is_mounted and len(page._rows) == 1)
            page.query_one("#spkg-debs", ListView).index = 0
            for answer, want in (("#cancel", 0), ("#confirm", 1)):
                page.query_one("#btn-spkg-remove").press()
                await until(pilot, lambda: "x-1.whl" in _asked(app))
                app.screen.query_one(answer).press()
                await until(pilot, lambda: app.screen is page and not page._flow_busy)
                assert len(removed) == want
    asyncio.run(go())


def test_adopting_a_tree_that_changes_meanwhile_is_no_traceback(mirror_folder, monkeypatch):  # noqa: F811
    from mmw.site import adopt

    def went(*_a, **_k):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(mirror_folder / "gone.deb"))
    monkeypatch.setattr(adopt, "check_tree", went)
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(mirror_folder), "--unverified", "--yes"])
    assert r.exit_code == 1 and isinstance(r.exception, SystemExit)
    assert "gone.deb" in r.output and "adopt again" in r.output and "Errno" not in r.output


def test_an_older_bundles_signature_problems_are_said_by_the_apply(tmp_path):
    """A bundle of 1.5.14 says them in words only (`problems`): the review showed them, the CLI didn't."""
    import json
    from mmw.site.apply import apply_to_set
    from pathlib import Path
    src = Path(_bundle(tmp_path, "oak", 1, {U: ["s"]}))
    manifest = src / ".mmw/manifest.jsonl"
    if not src.is_dir():
        import tarfile
        with tarfile.open(src) as tar:
            tar.extractall(tmp_path / "stage", filter="data")
        src, manifest = tmp_path / "stage", tmp_path / "stage/.mmw/manifest.jsonl"
    head, *rest = manifest.read_text().splitlines()
    head = json.loads(head)
    for p in head["points"][U]["points"]:
        p["problems"] = ["signature doesn't verify"]
    manifest.write_text("\n".join([json.dumps(head), *rest]) + "\n")
    place = {"*": str(tmp_path / "far")}
    dry = apply_to_set(None, str(src), place=place, dry_run=True)
    assert any("U" in line and "signature doesn't verify" in line for line in dry.lines), dry.lines
    done = apply_to_set(None, str(src), place=place).merged()
    assert any("U" in line and "signature doesn't verify" in line for line in done.lines), done.lines


def test_help_names_only_keys_of_its_own_section():
    from mmw.tui.site.home import SiteHomePage
    from mmw.tui.site.sections import BundlesSection
    assert not any(f"{k}: " in SiteHomePage.HELP or f"; {k}: " in SiteHomePage.HELP for k in "Kugov")
    assert "mmw site export" not in BundlesSection.HELP
