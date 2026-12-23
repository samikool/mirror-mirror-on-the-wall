"""Audit round 3, group I: what only one of the TUI and the CLI could do."""
import asyncio
import re
import shutil
from pathlib import Path

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input, ListView, OptionList, Select, Static, TextArea
from typer.testing import CliRunner

from debs import make_deb
from mmw import cli
from mmw.core import config
from mmw.core.publisher.manifest import ManifestHeader, write_manifest
from mmw.core.pool import Pool
from mmw.site.mset import open_set, root_at
from site_jobs import job_done, to_section, wait_job
from test_audit3_networks import U, V, _apply, _bundle
from test_site_sections import adopted, mirror_folder  # noqa: F401
from test_site_sections import _run as _site
from test_tui_networks_page import _cfg, _done
from waiting import until

UBUNTU, DEBIAN = "https://u.example.com/ubuntu", "https://d.example.com/debian"


def _name(app):
    return type(app.screen).__name__


def _said(app):
    """The status line ("" while the page is still being built)."""
    return "".join(str(w.render()) for w in app.screen.query("#page-status"))


def _press(app, button):
    app.screen.query_one(button, Button).press()


async def _pick(app, pilot, select, value):
    """Choose in a Select, once it has mounted its parts."""
    await until(pilot, lambda: app.screen.query(f"{select} SelectCurrent #label"))
    app.screen.query_one(select, Select).value = value


def _mmw(where, *args, code=0, **kw):
    r = CliRunner().invoke(cli.app, ["--config", str(where), *map(str, args)], **kw)
    assert r.exit_code == code, r.output
    return r.output


@pytest.fixture
def conf(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_CFG_DIR", cli._CFG_DIR)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config.save(config.Config(
        settings=config.Settings(mirror_dir=tmp_path / "pool", update_check=False),
        sources=[config.SourceConfig(url=UBUNTU, name="ubuntu", suites=["jammy", "noble"], components=["main", "universe"],
                                     arches=["amd64", "arm64"]),
                 config.SourceConfig(url=DEBIAN, name="debian", suites=["bookworm"], components=["main"], arches=["amd64"])],
        networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub", bundle_dir=tmp_path / "out")]), tmp_path)
    return tmp_path


def _source(conf, name):
    return next(s for s in config.load(conf).sources if s.name == name)


def _network(conf, name="lab"):
    return next(n for n in config.load(conf).networks if n.name == name)


def _tui(conf, check, section="repositories", size=(120, 40)):
    from mmw.tui.app import MmwApp

    async def go():
        app = MmwApp(config.load(conf), conf, initial_section=section)
        app.notes = []
        app.notify = lambda m, **_: app.notes.append(m)
        async with app.run_test(size=size) as pilot:
            await _done(app, pilot)
            await check(app, pilot)
    asyncio.run(go())


# ── CLI: sources ─────────────────────────────────────────────────────────────

def test_source_edit_narrows_what_add_only_widens(conf):
    _mmw(conf, "source", "edit", "ubuntu", "--suite", "noble", "--arch", "amd64", "--deb-src", "--suite-components",
         "noble=main", "--extra-file", "https://u.example.com/x.txt", "--key-url", "https://u.example.com/k.gpg")
    s = _source(conf, "ubuntu")
    assert (s.suites, s.arches, s.components, s.include_sources) == (["noble"], ["amd64"], ["main", "universe"], True)
    assert [(o.suite, o.components) for o in s.suite_overrides] == [("noble", ["main"])]
    assert s.extra_files == ["https://u.example.com/x.txt"] and s.gpg_key_url == "https://u.example.com/k.gpg"
    _mmw(conf, "source", "edit", UBUNTU, "--suite", "all", "--suite-components", "none", "--extra-file", "none",
         "--key-url", "none", "--no-deb-src")
    s = _source(conf, "ubuntu")
    assert (s.suites, s.suite_overrides, s.extra_files, s.gpg_key_url, s.include_sources) == ([], [], [], None, False)
    assert s.arches == ["amd64"]                                                    # not named: as it was


def test_source_edit_refuses_as_the_edit_page_does(conf):
    before = config.load(conf)
    assert "already the name" in _mmw(conf, "source", "edit", "ubuntu", "--name", "debian", code=1)
    assert "already has that URL" in _mmw(conf, "source", "edit", "ubuntu", "--url", DEBIAN, code=1)
    assert "--top-n" in _mmw(conf, "source", "edit", "ubuntu", "--top-n", "3", code=1)
    assert "there is: debian, ubuntu" in _mmw(conf, "source", "edit", "nope", "--suite", "x", code=1)
    _mmw(conf, "source", "edit", "ubuntu", code=2)
    assert config.load(conf) == before


def test_a_new_address_follows_into_the_networks(conf):
    _mmw(conf, "network", "edit", "lab", "--select", "ubuntu")
    _mmw(conf, "source", "edit", "ubuntu", "--url", "https://new.example.com/ubuntu")
    assert [s.source for s in _network(conf).select] == ["https://new.example.com/ubuntu"]


def test_source_key_from_a_file_and_forgotten(conf, tmp_path):
    from mmw.core.signing import Keyring
    ring = Keyring(tmp_path / "pool")
    ring.generate("mine")
    (tmp_path / "vendor.asc").write_text(ring.public_armor("mine"))
    ring.stop_agent()
    _mmw(conf, "source", "edit", "ubuntu", "--key", tmp_path / "vendor.asc")
    assert "BEGIN PGP PUBLIC KEY" in _source(conf, "ubuntu").gpg_key
    _mmw(conf, "source", "edit", "ubuntu", "--no-key")
    assert _source(conf, "ubuntu").gpg_key is None


def test_source_edit_of_vscode_pypi_and_a_folder(conf, tmp_path):
    (tmp_path / "ids").write_text("a.b\n# no\nc.d\n")
    _mmw(conf, "add", "vscode", "--top-n", "5", "--kind", "extensions")
    _mmw(conf, "source", "edit", "vscode", "--ids-file", tmp_path / "ids", "--top-n", "none", "--kind", "all", "--name", "code")
    s = _source(conf, "code")
    assert (s.kinds, s.extensions.ids, s.extensions.top_n) == ([], ["a.b", "c.d"], None)
    _mmw(conf, "add", "pypi", "--req", "requests", "--python", "3.12")
    _mmw(conf, "source", "edit", "pypi", "--req", "numpy<2", "--glibc", "2.28")
    s = _source(conf, "pypi")
    assert (s.requirements, s.glibc, s.pythons) == (["numpy<2"], "2.28", ["3.12"])
    _mmw(conf, "add", "local", "--folder", tmp_path, "--url", "https://tools.lan/apt")
    name = next(s.name for s in config.load(conf).sources if s.provider == "apt-local")
    _mmw(conf, "source", "edit", name, "--structured", "--suite", "prod")
    assert (_source(conf, name).structured, _source(conf, name).suite) == (True, "prod")
    assert "no signing key" in _mmw(conf, "source", "edit", name, "--key", "absent", code=1)


def test_source_list_and_remove(conf):
    assert re.search(r"ubuntu .*u\.example\.com", _mmw(conf, "source", "list"))
    _mmw(conf, "source", "remove", "ubuntu", code=1)                               # no terminal to ask on
    _mmw(conf, "source", "remove", "ubuntu", "debian", "--yes")
    assert config.load(conf).sources == []


def test_source_check_says_what_upstream_has(conf, monkeypatch):
    from mmw.core import discover
    from mmw.providers.pypi import uv
    monkeypatch.setattr(discover, "list_suites", lambda url: ["noble", "oracular"])
    monkeypatch.setattr(discover, "list_components", lambda url, s: ["main"])
    monkeypatch.setattr(discover, "list_arches", lambda url, s, c: ["amd64", "riscv64"])
    said = _mmw(conf, "source", "check", "ubuntu", code=1)
    assert "oracular" in said and "riscv64" in said and "suites not there: jammy" in said
    monkeypatch.setattr("mmw.providers.vscode.provider.lookup_ids", lambda s, progress=None: [("a.b", "A"), ("c.d", None)])
    _mmw(conf, "add", "vscode", "--id", "a.b", "--id", "c.d")
    assert "c.d: not found" in _mmw(conf, "source", "check", "vscode", code=1)
    monkeypatch.setattr(uv, "compile_for", lambda lines, target, floors, **kw: type("R", (), dict(
        error=None, pins=["x"] * 3, built=[]))())
    said = _mmw(conf, "add", "pypi", "--req", "x", "--python", "3.12", "--platform", "linux-glibc", "--arch", "amd64", "--check")
    assert "✓ 3 packages" in said and not any(s.provider == "pypi" for s in config.load(conf).sources)


def test_add_takes_a_key_url_and_deb_src(conf):
    one = "deb https://x.example.com/apt stable main\n"
    _mmw(conf, "add", "--deb-src", "--key-url", "https://x.example.com/k.gpg", input=one)
    s = next(s for s in config.load(conf).sources if "x.example.com" in s.url)
    assert s.include_sources and s.gpg_key_url == "https://x.example.com/k.gpg"
    assert "one repository's key" in _mmw(conf, "add", "--key-url", "https://k", code=1,
                                          input=one + "deb https://y.example.com/apt stable main\n")


# ── CLI: networks, settings, the pool ────────────────────────────────────────

def test_network_add_edit_remove(conf, tmp_path):
    _mmw(conf, "network", "add", "dgx", "--select", "ubuntu:suites=noble:arches=arm64", "--select", "debian", "--root",
         tmp_path / "dgx", "--no-prune", "--history", "--runtime-arch", "aarch64", "--retention", "30d")
    n = _network(conf, "dgx")
    assert [(s.source, s.dims) for s in n.select] == [(UBUNTU, {"suites": ["noble"], "arches": ["arm64"]}), (DEBIAN, {})]
    assert (n.root, n.prune, n.history, n.runtime_arches, n.retention) == (tmp_path / "dgx", False, True, ["aarch64"], "30d")
    said = _mmw(conf, "network", "edit", "dgx", "--name", "gpu", "--unselect", "debian", "--root", "none", "--prune",
                "--retention", "forever")
    n = _network(conf, "gpu")
    assert [s.source for s in n.select] == [UBUNTU] and n.root is None and n.prune and "not retroactive" in said
    assert n.history and n.runtime_arches == ["aarch64"]                            # not named: as they were
    _mmw(conf, "network", "edit", "gpu", "--select", "all")
    assert _network(conf, "gpu").select == []
    assert "gpu" in _mmw(conf, "network", "list")
    _mmw(conf, "network", "remove", "gpu", code=1)
    _mmw(conf, "network", "remove", "gpu", "--yes")
    assert [n.name for n in config.load(conf).networks] == ["lab"]


@pytest.mark.parametrize("args,said", [
    (["add", "lab", "--select", "ubuntu"], "already exists"), (["add", "a b", "--select", "ubuntu"], "letters, digits"),
    (["add", "x"], "at least one repository"), (["add", "x", "--select", "nope"], "no repository 'nope'"),
    (["add", "x", "--select", "ubuntu:flavour=a"], "flavour"), (["edit", "lab", "--retention", "soon"], "retention"),
    (["edit", "lab", "--unselect", "ubuntu", "--unselect", "debian"], "leaves no repository"), (["edit", "no"], "no network")])
def test_a_wrong_network_is_refused_and_nothing_is_written(conf, args, said):
    before = config.load(conf)
    assert said in _mmw(conf, "network", *args, code=1)
    assert config.load(conf) == before


def test_removing_a_network_can_delete_what_it_published(conf, tmp_path):
    (tmp_path / "pub" / "u").mkdir(parents=True)
    (tmp_path / "pub" / "u" / "f").write_text("x")
    write_manifest(tmp_path / "pub" / ".mmw/manifest.jsonl", ManifestHeader("lab", "20261101T000000Z", None, True), [("u/f", "0")])
    said = _mmw(conf, "network", "remove", "lab", "--yes")
    assert str(tmp_path / "pub") in said and (tmp_path / "pub" / "u" / "f").exists()
    _mmw(conf, "network", "add", "lab", "--select", "ubuntu", "--root", tmp_path / "pub")
    assert "2 file(s) deleted" in _mmw(conf, "network", "remove", "lab", "--yes", "--delete-files")
    assert not (tmp_path / "pub").exists()


@pytest.mark.parametrize("record", [True, False])
def test_removing_a_network_never_deletes_what_mmw_did_not_publish(conf, tmp_path, record):
    pub = tmp_path / "pub"
    for rel in ("u/f", "UPGRADE.md", "my-site/index.html", "notes.txt"):
        (pub / rel).parent.mkdir(parents=True, exist_ok=True)
        (pub / rel).write_text("x")
    if record:
        write_manifest(pub / ".mmw/manifest.jsonl", ManifestHeader("lab", "20261101T000000Z", None, True),
                       [("UPGRADE.md", "0"), ("u/f", "0")])
    else:                                       # prune off: no record, only mmw's own names are known
        (pub / ".mmw").mkdir()
    said = _mmw(conf, "network", "remove", "lab", "--yes", "--delete-files")
    assert "which stays:" in said and "my-site" in said and "notes.txt" in said
    assert (pub / "my-site/index.html").exists() and (pub / "notes.txt").exists()
    assert not (pub / "UPGRADE.md").exists() and not (pub / ".mmw").exists() and (pub / "u").exists() is not record


def test_a_root_never_published_to_is_left_alone(conf, tmp_path):
    (tmp_path / "pub").mkdir()
    (tmp_path / "pub" / "thesis.odt").write_text("x")
    _mmw(conf, "network", "remove", "lab", "--yes", "--delete-files")
    assert (tmp_path / "pub" / "thesis.odt").exists()


def test_settings_show_and_change(conf, tmp_path):
    said = _mmw(conf, "settings", "--max-connections", "3", "--theme", "nord", "--update-check", "--mirror-dir", tmp_path / "new")
    s = config.load(conf).settings
    assert (s.max_connections, s.theme, s.update_check, s.mirror_dir) == (3, "nord", True, tmp_path / "new")
    assert s.database.is_relative_to(tmp_path / "new") and "nothing was moved" in said
    assert "no theme 'zzz'" in _mmw(conf, "settings", "--theme", "zzz", code=1)


def test_wipe_asks_and_wipes(conf, tmp_path):
    Pool(tmp_path / "pool").close()
    _mmw(conf, "wipe", code=1)
    assert (tmp_path / "pool" / ".pool").exists()
    assert "wiped" in _mmw(conf, "wipe", "--yes")
    assert not (tmp_path / "pool" / ".pool").exists()


def test_init_quiet_writes_a_config_once(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_CFG_DIR", cli._CFG_DIR)
    _mmw(tmp_path, "init", "--quiet", "--mirror-dir", tmp_path / "p", "--max-connections", "3")
    assert config.load(tmp_path).settings.max_connections == 3
    assert "exists" in _mmw(tmp_path, "init", "--quiet", code=1)


@pytest.mark.parametrize("args,sources", [
    (["sync", "--quiet", "--repo", "debian"], ["debian"]), (["dry-run", "--repo", DEBIAN], ["debian"]),
    (["sync", "--quiet", "--dry-run", "--repo", "ubuntu", "--repo", "debian"], ["ubuntu", "debian"]),
    (["sync", "--quiet", "--repo", "ubuntu-noble-main-arm64"], ["ubuntu"]), (["sync", "--quiet"], ["ubuntu", "debian"])])
def test_sync_and_dry_run_of_some_repositories(conf, monkeypatch, args, sources):
    asked, ran = [], []

    def resolve(got, **_):
        asked.append([s.name for s in got])
        return [m for s in got for m in s.to_mirrors()], [], []
    monkeypatch.setattr("mmw.commands.mirror.resolve_sources", resolve)

    async def one(mirror, *_a, **_k):
        ran.append(mirror.name)
        raise RuntimeError("not in this test")
    monkeypatch.setattr("mmw.commands.mirror.sync_mirror", one)
    monkeypatch.setattr("mmw.commands.dry_run.classify_mirror", one)
    Pool(conf / "pool").close()
    _mmw(conf, *args, code=1)
    assert asked == [sources]
    assert ran == (["ubuntu-noble-main-arm64"] if "ubuntu-noble-main-arm64" in args else
                   [m.name for n in sources for m in _source(conf, n).to_mirrors()])


def test_an_unknown_repository_syncs_nothing(conf):
    for command in (["sync", "--quiet"], ["sync"], ["dry-run"], ["retry-failed"]):
        assert "no repository 'nope'" in _mmw(conf, *command, "--repo", "nope", code=1)


# ── TUI: Sources ─────────────────────────────────────────────────────────────

def test_the_dry_run_of_a_sync_and_the_counting_retry(conf):
    got = []

    async def check(app, pilot):
        async def start(selection, **kw):
            got.append((selection, kw))
        app.start_sync = start
        app.screen.model.selected_sources = {config.normalize_url(DEBIAN)}
        app.screen.action_dry_run()
        await until(pilot, lambda: len(got) == 1)
        await until(pilot, lambda: not app.screen._flow_busy)
        app.screen.action_retry_by()
        await until(pilot, lambda: _name(app) == "FormPage" and app.screen.query("#retry-do"))
        await _pick(app, pilot, "#retry-do", "count")
        _press(app, "#btn-form-go")
        await until(pilot, lambda: len(got) == 2)
    _tui(conf, check)
    ticked = ([config.normalize_url(DEBIAN)], [])
    assert got == [(ticked, {"dry_run": True}), (ticked, {"retry_failed": True, "dry_run": True})]


def test_counting_missing_files_downloads_nothing(conf, monkeypatch):
    from mmw.core.downloader import MirrorSummary
    from mmw.tui import sync as S
    calls = []

    async def retry(mirror, **kw):
        calls.append(kw["dry_run"])
        out = MirrorSummary(mirror=mirror.name)
        out.total, out.pooled = 7, 2
        return out
    monkeypatch.setattr(S, "retry_failed_mirror", retry)
    unit = config.MirrorConfig(name="pypi", provider="pypi", source="https://pypi.org/simple", source_url="https://pypi.org/simple/")

    async def check(app, pilot):
        await app.switch_mode("sync")
        await app.screen.start(app.cfg, [unit], retry_failed=True, dry_run=True)
        await until(pilot, lambda: "5 file(s) missing" in _said(app))
        assert "nothing was downloaded" in _said(app)
    _tui(conf, check)
    assert calls == [True]


def test_a_folder_repositorys_packages(conf, tmp_path):
    folder = tmp_path / "debs"
    folder.mkdir()
    make_deb(folder, "one", "1.0")
    new = make_deb(tmp_path, "two", "2.0")
    cfg = config.load(conf)
    config.save(cfg.model_copy(update={"sources": [config.LocalAptSource(
        provider="apt-local", url="https://tools.lan/apt", folder="debs", key="tools", name="tools")]}), conf)

    async def check(app, pilot):
        await until(pilot, lambda: app.screen.highlighted() is not None)
        app.screen.action_folder_packages()
        await until(pilot, lambda: _name(app) == "FolderPackagesPage" and app.screen._names)
        _press(app, "#btn-folder-add")
        await until(pilot, lambda: _name(app) == "PathPickPage" and app.screen.query("#path-input"))
        app.screen.query_one("#path-input", Input).value = str(new)
        _press(app, "#btn-use")
        await until(pilot, lambda: _name(app) == "FolderPackagesPage" and len(app.screen._names) == 2)
        app.screen.query_one("#folder-debs", ListView).index = 0
        await until(pilot, lambda: not app.screen._flow_busy)
        _press(app, "#btn-folder-remove")
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        _press(app, "#confirm")
        await until(pilot, lambda: _name(app) == "FolderPackagesPage" and len(app.screen._names) == 1)
    _tui(conf, check)
    assert [p.name for p in folder.iterdir()] == [new.name]


def test_a_key_group_can_be_given_while_adding(tmp_path):
    from mmw.tui.ui.base import ThemedApp
    from mmw.tui.wizard_steps import StepConfirm
    step = StepConfirm([config.SourceConfig(url=UBUNTU)])

    class Host(ThemedApp):
        def compose(self):
            yield step

    async def go():
        async with Host().run_test() as pilot:
            assert step.get_label() == ""
            step.query_one("#confirm-label", Input).value = "canonical"
            await pilot.pause()
            assert step.get_label() == "canonical"
    asyncio.run(go())


def test_extension_ids_come_from_a_file(tmp_path):
    from mmw.tui.ui.base import ThemedApp
    from mmw.tui.vscode_source import EditVscodePage
    (tmp_path / "ids.txt").write_text("A.B\n# a comment\nc.d\n")
    source = config.VscodeSource(provider="vscode", extensions=config.ExtensionSelection(ids=["c.d", "e.f"]))

    async def go():
        app = ThemedApp()
        async with app.run_test(size=(120, 40)) as pilot:
            app.push_screen(page := EditVscodePage(source, existing_names=set(), existing_urls=set()))
            await until(pilot, lambda: page.query("#btn-vs-ids-file"))
            _press(app, "#btn-vs-ids-file")
            await until(pilot, lambda: _name(app) == "PathPickPage" and app.screen.query("#path-input"))
            app.screen.query_one("#path-input", Input).value = str(tmp_path / "ids.txt")
            _press(app, "#btn-use")
            await until(pilot, lambda: page.query_one("#vs-ids", TextArea).text.split() == ["c.d", "e.f", "a.b"])
    asyncio.run(go())


# ── TUI: Networks ────────────────────────────────────────────────────────────

def _two(conf, tmp_path):
    cfg = config.load(conf)
    config.save(cfg.model_copy(update={"networks": [
        config.NetworkConfig(name="a", root=tmp_path / "pa", bundle_dir=tmp_path / "ba", certs=False),
        config.NetworkConfig(name="b", root=tmp_path / "pb", bundle_dir=tmp_path / "bb", certs=False),
        config.NetworkConfig(name="c")]}), conf)


def _fake_flows(monkeypatch, ran, bad=()):
    from mmw.tui.publish_flows import PublishFlows

    class Result:
        errors, warnings, linked, skipped = (), (), 1, 0

    def flow(verb):
        async def run(self, net, view, choice=None):
            ran.append((verb, net.name, choice))
            await asyncio.sleep(0)
            view.mark_error("no") if net.name in bad else view.mark_done(Result())
        return run
    for verb in ("publish", "bundle", "dry_run"):
        monkeypatch.setattr(PublishFlows, verb, flow(verb))


def test_publish_every_network_goes_on_after_one_that_fails(conf, tmp_path, monkeypatch):
    _two(conf, tmp_path)
    ran = []
    _fake_flows(monkeypatch, ran, bad={"a"})

    async def check(app, pilot):
        app.screen.action_publish_all()
        await until(pilot, lambda: _name(app) == "PublishAllPage" and app.screen.query("#all-recheck"))
        assert "Left out, no publish root: c" in str(app.screen.query_one("#form-note").render())
        app.screen.query_one("#all-recheck", Checkbox).value = True
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "1 of 2 networks done" in _said(app))
        assert not app.screen.queued
        shown = str(app.screen.query_one("#publish-queue", Static).render()).splitlines()
        assert [x[0] for x in shown] == ["✗", "✓"]
    _tui(conf, check, "networks")
    assert [(v, n, c.recheck) for v, n, c in ran] == [("publish", "a", True), ("publish", "b", True)]


def test_a_stop_ends_the_run_over_every_network(conf, tmp_path, monkeypatch):
    from mmw.tui.publish_flows import PublishChoice, PublishFlows
    _two(conf, tmp_path)
    ran = []

    async def slow(self, net, view, choice=None):
        ran.append(net.name)
        while not view.stop_event.is_set():
            await asyncio.sleep(0.01)
        view.mark_done(None)
    monkeypatch.setattr(PublishFlows, "publish", slow)

    async def check(app, pilot):
        await app.start_transfers("publish", app.cfg.networks[:2], choice=PublishChoice())
        await until(pilot, lambda: ran == ["a"] and app.active_transfer is not None)
        await app.start_transfers("publish", app.cfg.networks[:2], choice=PublishChoice())      # a second is refused
        app.active_transfer.stop()
        await until(pilot, lambda: "of 2 networks" in _said(app))
        assert "b: not started" in str(app.screen.query_one("#publish-queue", Static).render())
    _tui(conf, check, "networks")
    assert ran == ["a"]


def test_transfer_every_network_by_its_form(conf, tmp_path, monkeypatch):
    _two(conf, tmp_path)
    ran = []
    _fake_flows(monkeypatch, ran)

    async def check(app, pilot):
        app.screen.action_transfer_all()
        await until(pilot, lambda: _name(app) == "TransferAllPage" and app.screen.query("#all-from"))
        page = app.screen
        await _pick(app, pilot, "#all-from", "date")
        await until(pilot, lambda: page.query_one("#field-all-since").display)
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "Date" in _said(app))                            # none typed yet
        page.query_one("#all-since", Input).value = "2026-11-03"
        page.query_one("#all-installer", Checkbox).value = True
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "2 of 2 networks" in _said(app))
    _tui(conf, check, "networks")
    assert [(v, n, c.since, c.from_last, c.installer, c.history) for v, n, c in ran] == [
        ("bundle", "a", "2026-11-03", True, True, None), ("bundle", "b", "2026-11-03", True, True, None)]


def test_counting_every_network_publishes_nothing(conf, tmp_path, monkeypatch):
    from mmw.core.publisher import NetworkPublishResult
    from mmw.tui.publish_flows import PublishFlows
    _two(conf, tmp_path)

    async def pre(self, net, mirrors, mirror_dir, view, **kw):
        return [], {}, NetworkPublishResult(network_name=net.name, dry_run=True)
    monkeypatch.setattr(PublishFlows, "_run_pre_publish", pre)
    monkeypatch.setattr(PublishFlows, "_execute_publish", lambda *a, **k: pytest.fail("published"))

    async def check(app, pilot):
        app.screen.action_publish_all()
        await until(pilot, lambda: _name(app) == "PublishAllPage" and app.screen.query("#all-do"))
        await _pick(app, pilot, "#all-do", "dry_run")
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "2 of 2 networks counted" in _said(app))
    _tui(conf, check, "networks")


def test_a_transfer_can_be_written_elsewhere(conf, tmp_path, monkeypatch):
    """`--out`: also for a network with no transfer output of its own."""
    from mmw.commands import bundle
    _two(conf, tmp_path)
    got = []
    monkeypatch.setattr(bundle, "bundle_network", lambda net, *a, **kw: got.append((net.name, kw["out_path"])) or type(
        "R", (), dict(sent=0, deleted=0, errors=[], warnings=[], installers=[]))())

    async def check(app, pilot):
        await until(pilot, lambda: app.screen._names == ["a", "b", "c"])
        app.screen.query_one("#net-list", ListView).index = 2
        await until(pilot, lambda: app.screen.highlighted().name == "c")
        app.screen.action_verb("bundle")
        await until(pilot, lambda: _name(app) == "BundlePickPage" and app.screen.query("#pick-out"))
        _press(app, "#btn-pick-go")
        await until(pilot, lambda: "no transfer output" in _said(app))
        app.screen.query_one("#pick-out", Input).value = str(tmp_path / "usb")
        choice = app.screen.choice()
        assert choice.out == tmp_path / "usb"
        app.screen.dismiss(None)
        from dataclasses import replace
        await until(pilot, lambda: _name(app) == "NetworksPage")
        await app.start_transfer("bundle", app.cfg.networks[2], choice=replace(choice, allow_incomplete=True))
        await until(pilot, lambda: got)
    _tui(conf, check, "networks")
    assert got == [("c", tmp_path / "usb")]


def test_certs_are_signed_for_every_network(conf, tmp_path):
    from mmw.site.certs import make_ca
    from mmw.tui.publish_modals import CertsPage
    cfg = config.load(conf)
    lab = cfg.networks[0]
    config.save(cfg.model_copy(update={"networks": [lab, lab.model_copy(update={"name": "dgx", "root": tmp_path / "p2",
                                                                                "bundle_dir": None})]}), conf)
    ca, key = make_ca(tmp_path / "ca", "test CA", b"secret")

    async def check(app, pilot):
        app.screen.action_certs()
        await until(pilot, lambda: isinstance(app.screen, CertsPage) and app.screen.query("#certs-every"))
        app.screen.query_one("#certs-ca", Input).value = str(ca)
        _press(app, "#btn-generate")
        await until(pilot, lambda: "both files" in _said(app))
        app.screen.query_one("#certs-ca-key", Input).value = str(key)
        app.screen.query_one("#certs-days", Input).value = "30"
        app.screen.query_one("#certs-every", Checkbox).value = True
        _press(app, "#btn-generate")
        await until(pilot, lambda: _name(app) == "PassphrasePage" and app.screen.query("#ca-pass"), timeout=60)
        app.screen.query_one("#ca-pass", Input).value = "secret"
        _press(app, "#btn-pass-go")
        await until(pilot, lambda: _name(app) == "ReportPage" and app.screen.query("#report-lines"), timeout=60)
        assert str(app.screen.query_one("#report-lines").render()).count("(30 days)") == 2
    _tui(conf, check, "networks")
    for name in ("lab", "dgx"):
        assert (tmp_path / "pool" / "certs" / name / "mirror.crt").exists()


def test_certs_of_a_network_without_them_makes_nothing(conf, tmp_path):
    """As `mmw certs -n`: a key nothing would serve isn't made."""
    _mmw(conf, "network", "edit", "lab", "--no-certs")
    _mmw(conf, "certs", "-n", "lab", code=1)

    async def check(app, pilot):
        app.screen.action_certs()
        await until(pilot, lambda: any("TLS certs off" in n for n in app.notes))
        assert _name(app) == "NetworksPage"
    _tui(conf, check, "networks")
    assert not (tmp_path / "pool" / "certs").exists()


def test_the_installer_on_its_own(conf, tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr("mmw.commands.installer.write_installers",
                        lambda out, **kw: got.append((out, kw["arches"])) or [out / "mmw-1-x86_64.tar"])
    monkeypatch.setattr("mmw.commands.installer.rt.resolve_wheel", lambda *a: None)

    async def check(app, pilot):
        app.screen.action_installer()
        await until(pilot, lambda: _name(app) == "FormPage" and app.screen.query("#installer-out"))
        app.screen.query_one("#installer-out", Input).value = str(tmp_path / "usb")
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "Wrote" in _said(app))
    _tui(conf, check, "networks")
    assert got == [(tmp_path / "usb", ["x86_64"])]


# ── TUI: keys, the database, history ─────────────────────────────────────────

def test_a_private_key_is_shown_when_asked_and_saved_for_you_alone(conf, tmp_path):
    from mmw.core.signing import Keyring
    from mmw.tui.signing_keys import SigningKeysPage
    ring = Keyring(tmp_path / "pool")
    ring.generate("tools")
    ring.stop_agent()
    (tmp_path / "usb").mkdir()

    async def check(app, pilot):
        app.push_screen(page := SigningKeysPage())
        await until(pilot, lambda: page.is_mounted and page._key_rows)
        page.query_one("#keys-list", ListView).index = 0
        await pilot.pause()
        page.action_export_private()
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        assert "BEGIN" not in page.query_one("#key-armor", TextArea).text
        _press(app, "#confirm")
        await until(pilot, lambda: "PRIVATE KEY BLOCK" in page.query_one("#key-armor", TextArea).text and not page._flow_busy)
        page.action_save_shown()
        await until(pilot, lambda: _name(app) == "PathPickPage" and app.screen.query("#path-input"))
        app.screen.query_one("#path-input", Input).value = str(tmp_path / "usb")
        _press(app, "#btn-use")
        await until(pilot, lambda: app.screen is page and "Saved" in _said(app))
    _tui(conf, check)
    saved = tmp_path / "usb" / "tools-private.asc"
    assert "PRIVATE KEY BLOCK" in saved.read_text() and saved.stat().st_mode & 0o777 == 0o600


def test_the_database_can_have_another_name(conf, tmp_path):
    Pool(tmp_path / "pool").close()
    (tmp_path / "fast").mkdir()

    async def check(app, pilot):
        _press(app, "#settings-database")
        await until(pilot, lambda: _name(app) == "PathPickPage" and app.screen.query("#path-input"))
        app.screen.query_one("#path-input", Input).value = str(tmp_path / "fast")
        _press(app, "#btn-use")
        await until(pilot, lambda: _name(app) == "FormPage" and app.screen.query("#database-to"))
        box = app.screen.query_one("#database-to", Input)
        box.value = box.value.replace("mmw.db", "lab.db")
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "Database moved" in _said(app))
    _tui(conf, check, "settings")
    assert config.load(conf).settings.database == tmp_path / "fast" / "lab.db"


def test_history_compares_any_two_points(tmp_path, monkeypatch):
    from mmw.commands import history as command
    from mmw.tui.history import HistoryPage
    row = lambda i, day: type("Row", (), dict(  # noqa: E731
        repo="r", suite="s", heading="s", date=f"202611{day:02d}T000000Z", size=1, held=True, scoped=False, marks=(),
        current=i == 3, point=i, label=None))()
    rows, asked = [row(3, 3), row(2, 2), row(1, 1)], []
    monkeypatch.setattr(command, "prepare", lambda *a, **k: rows)
    monkeypatch.setattr(command, "last_synced", lambda cfg: {})
    monkeypatch.setattr(command, "carried_by", lambda cfg: {})
    monkeypatch.setattr(command, "diff_plan", lambda cfg, repo, a, b, suite: asked.append((a, b)) or [])
    config.save(_cfg(tmp_path, "lab"), tmp_path)

    async def check(app, pilot):
        app.push_screen(page := HistoryPage())
        await until(pilot, lambda: page.is_mounted and len(page._rows) == 4)
        page.query_one(DataTable).move_cursor(row=3)                                # 1 Nov, the oldest
        await pilot.pause()
        page.action_compare_row()
        await until(pilot, lambda: _name(app) == "MoreMenu" and app.screen.query("#more-list"))
        app.screen.query_one("#more-list", OptionList).highlighted = 0              # 3 Nov
        await pilot.press("enter")
        await until(pilot, lambda: _name(app) == "ChangesPage" and asked)
    _tui(tmp_path, check)
    assert asked == [("20261101T000000Z", "20261103T000000Z")]


# ── the far side: an older bundle, holding, roots ────────────────────────────

def test_an_older_bundle_is_said_before_it_is_applied(tmp_path):
    from mmw.site.apply import plan_apply, plan_set_apply
    from mmw.tui.site.apply_flow import ApplyReviewPage
    old, new = (_bundle(tmp_path, "oak", n, {U: ["s"]}) for n in (1, 2))
    _apply(tmp_path / "m", old)
    assert not any("older" in x for x in _apply(tmp_path / "m", new, dry_run=True).lines)
    _apply(tmp_path / "m", new)
    from mmw.site import recents
    recents.remember(str(tmp_path / "m"))
    said = _mmw(tmp_path, "site", "apply", old, "--dry-run")
    assert "older than oak's newest one here" in said and "stay as the newer one has them" in " ".join(said.split())
    mset = open_set([str(tmp_path / "m")])
    placing = plan_set_apply(mset, str(old))
    page = ApplyReviewPage(plan_apply(mset, str(old)), str(old), placing.lines, placing.foreign, older=placing.older)
    assert placing.older and "older than oak's" in placing.lines[0] and page._totals().startswith("not applied: its keys")
    assert not plan_set_apply(mset, str(_bundle(tmp_path, "oak", 3, {U: ["s"]}))).older


def test_apply_can_hold_a_repository_it_would_move(tmp_path):
    from mmw.site import recents
    root = tmp_path / "m"
    _apply(root, _bundle(tmp_path, "oak", 1, {U: ["s"], V: ["x"]}))
    recents.remember(str(root))
    src = _bundle(tmp_path, "oak", 2, {U: ["s"], V: ["x"]})
    assert "has no repository 'Q'" in _mmw(tmp_path, "site", "apply", src, "--hold", "Q", code=1)
    _mmw(tmp_path, "site", "apply", src, "--hold", "u")
    states = {st.label: st.held for st in open_set([str(root)]).roots[0].status()}
    assert states == {"U": True, "V": False}


def test_open_new_makes_another_root(tmp_path):
    from mmw.site import recents
    _apply(tmp_path / "m", _bundle(tmp_path, "oak", 1, {U: ["s"]}))
    recents.remember(str(tmp_path / "m"))
    (tmp_path / "two").mkdir()
    assert "new root two" in _mmw(tmp_path, "site", "open", tmp_path / "two", "--new")
    assert sorted(r.info.name for r in open_set().roots) == ["m", "two"]
    _mmw(tmp_path, "site", "open", tmp_path / "two", "--root", tmp_path / "m", code=2)


def _mirrors(tmp_path):
    from mmw.site import recents
    for network, key in (("oak", U), ("elm", V)):
        _apply(tmp_path / network, _bundle(tmp_path, network, 1, {key: ["s"]}))
        recents.remember(str(tmp_path / network))


def test_another_mirror_is_a_pick_away(tmp_path, monkeypatch):
    from mmw.commands import site
    from mmw.tui.site.app import SiteApp
    _mirrors(tmp_path)
    apps = []
    monkeypatch.setattr("mmw.cli._run_tui", apps.append)
    assert site.manage() == 0                                                       # several, none named: asked, not refused

    async def go():
        app = apps[0]
        assert isinstance(app, SiteApp) and app.mset.network == "elm"               # the one opened last, under the question
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: _name(app) == "MoreMenu" and app.screen.query("#more-list"))
            menu = app.screen.query_one("#more-list", OptionList)
            assert menu.get_option_at_index(0).disabled                             # elm: open already
            menu.highlighted = 1
            await pilot.press("enter")
            await until(pilot, lambda: app.mset.network == "oak" and _name(app) == "SiteHomePage")
            await until(pilot, lambda: [s.label for s in app.screen._states] == ["U"])
            assert "oak" in app.title
    asyncio.run(go())


# ── the far side: serving ────────────────────────────────────────────────────

def _days(tmp_path, days=(1, 2, 3), network="oak"):
    from mmw.site import recents
    for n in days:
        _apply(tmp_path / "m", _bundle(tmp_path, network, n, {U: ["s", "t"], V: ["x"]}))
    recents.remember(str(tmp_path / "m"))
    return open_set([str(tmp_path / "m")])


def _served(tmp_path):
    from mmw.site.ops import suite_of
    from mmw.site.versionref import day
    root = root_at(str(tmp_path / "m"))
    return {(st.label, suite_of(t)): day(p.date)[-2:] for st in root.status() for t, rows in root.history(st.repo)
            for p, _t, _f, mark in rows if mark == "serving" and t.name}


async def _home(app, pilot):
    await until(pilot, lambda: _name(app) == "SiteHomePage" and app.screen._states and app.screen._history)
    return app.screen


def test_a_whole_repository_as_of_a_date_then_everything_forward(tmp_path):
    mset = _days(tmp_path)

    async def check(app, pilot):
        home = await _home(app, pilot)
        repo = home.selected_repo()
        home.action_serve_date()
        await until(pilot, lambda: _name(app) == "FormPage" and app.screen.query("#serve-date"))
        app.screen.query_one("#serve-date", Input).value = "2026-11-01"
        _press(app, "#btn-form-go")
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        _press(app, "#confirm")
        await wait_job(pilot, app, "ActionRun")
        assert "pinned" in job_done(app)
        label = next(s.label for s in home._states if s.repo == repo)
        assert _served(tmp_path) == {("U", "s"): "01", ("U", "t"): "01", ("V", "x"): "03"} and label == "U"
        await app.switch_mode("repositories")
        home.action_forward_all()
        await until(pilot, lambda: _name(app) == "ConfirmDialog" and app.screen.query("#confirm"))
        _press(app, "#confirm")
        await until(pilot, lambda: "moved forward: 1" in job_done(app))
        assert set(_served(tmp_path).values()) == {"03"}
    _site(mset, check)


def test_the_far_side_compares_any_two_points(tmp_path):
    mset = _days(tmp_path)

    async def check(app, pilot):
        home = await _home(app, pilot)
        home.action_compare()
        await until(pilot, lambda: _name(app) == "MoreMenu" and app.screen.query("#more-list"))
        menu = app.screen.query_one("#more-list", OptionList)
        assert menu.option_count == 2
        menu.highlighted = 1                                                        # the oldest
        await pilot.press("enter")
        await until(pilot, lambda: _name(app) == "ChangesPage")
        assert "2026-11-01" in app.screen.subtitle and "2026-11-03" in app.screen.subtitle
    _site(mset, check)


# ── the far side: certificates ───────────────────────────────────────────────

def test_another_ca_when_the_first_is_gone(adopted, tmp_path):  # noqa: F811
    from mmw.site import certs
    old, new = (certs.make_ca(tmp_path / n, f"{n} CA", None) for n in ("old", "new"))
    certs.load_ca(*old, None)
    shutil.rmtree(tmp_path / "old")

    async def check(app, pilot):
        serving = await to_section(pilot, app, "serving")
        serving.action_another_ca()
        await until(pilot, lambda: _name(app) == "CaSetupPage" and app.screen.query("#btn-ca-load"))
        assert "can't be read" in str(app.screen.query_one("#ca-setup-text").render())
        _press(app, "#btn-ca-load")
        for path in new:
            await until(pilot, lambda path=path: _name(app) == "PathPickPage" and app.screen.query("#path-input")
                        and ("key" in app.screen.TITLE) == (path == new[1]))
            app.screen.query_one("#path-input", Input).value = str(path)
            _press(app, "#btn-use")
        await until(pilot, lambda: "signed" in _said(app))
        assert certs.show_ca()[2] == new[0].resolve()
    _site(adopted, check)


def test_a_new_ca_gets_the_name_typed(adopted, tmp_path):  # noqa: F811
    from mmw.site import certs

    async def check(app, pilot):
        (await to_section(pilot, app, "serving")).action_another_ca()
        await until(pilot, lambda: _name(app) == "CaSetupPage" and app.screen.query("#btn-ca-make"))
        _press(app, "#btn-ca-make")
        await until(pilot, lambda: _name(app) == "PathPickPage" and app.screen.query("#path-input"))
        app.screen.query_one("#path-input", Input).value = str(tmp_path / "ca")
        _press(app, "#btn-use")
        await until(pilot, lambda: _name(app) == "PassphrasePage" and app.screen.query("#ca-name"))
        app.screen.query_one("#ca-name", Input).value = "Vault CA"
        _press(app, "#btn-pass-go")
        await until(pilot, lambda: "signed" in _said(app), timeout=60)
        assert "Vault CA" in certs.show_ca()[0]
    _site(adopted, check)


def test_certificates_for_other_days_again_and_collected(adopted, tmp_path):  # noqa: F811
    from cryptography import x509
    from mmw.site import certs
    certs.load_ca(*certs.make_ca(tmp_path / "ca", "CA", None), None)
    certs.sign_set(adopted, password=None)

    async def check(app, pilot):
        serving = await to_section(pilot, app, "serving")
        serving.action_certs_with()
        await until(pilot, lambda: _name(app) == "FormPage" and app.screen.query("#certs-out"))
        app.screen.query_one("#certs-days", Input).value = "10"
        app.screen.query_one("#certs-force", Checkbox).value = True
        app.screen.query_one("#certs-out", Input).value = str(tmp_path / "npm")
        _press(app, "#btn-form-go")
        await until(pilot, lambda: "collected in" in _said(app))
        assert serving._how["days"] == 730 and not serving._how["force"]            # for that signing only
    _site(adopted, check)
    crt = x509.load_pem_x509_certificate((Path(adopted.roots[0].info.path) / ".mmw/tls/mirror.crt").read_bytes())
    assert (crt.not_valid_after_utc - crt.not_valid_before_utc).days == 10
    assert (tmp_path / "npm" / "ca.crt").exists() and len(list((tmp_path / "npm").glob("*.key"))) == 1


# ── the far side: adopting ───────────────────────────────────────────────────

def test_adopt_names_the_root_and_the_repository(tmp_path, monkeypatch):
    from mmw.site import ops
    from mmw.tui.site import adopt_flow
    mset = _days(tmp_path, (1,))
    ops.add_root(mset, str(tmp_path / "two"))
    asked = []
    monkeypatch.setattr("mmw.commands.site.adopt", lambda path, root, repo, *a, **kw: asked.append((root, repo)) or 0)

    async def check(app, pilot):
        (await to_section(pilot, app, "mirror")).action_adopt()
        await until(pilot, lambda: _name(app) == "AdoptPage" and app.screen.query("#adopt-repo") and app.screen.query("#adopt-root"))
        page = app.screen
        page.query_one("#adopt-path", Input).value = str(tmp_path)
        await _pick(app, pilot, "#adopt-root", str(tmp_path / "two"))
        await _pick(app, pilot, "#adopt-repo", next(s.repo for s in app.section("mirror")._states if s.label == "U"))
        await pilot.pause()
        _press(app, "#btn-adopt-look")
        await until(pilot, lambda: page._looked is not None)
        assert isinstance(page._looked, adopt_flow.AdoptChoice)
        _press(app, "#btn-adopt-go")
        await wait_job(pilot, app, "AdoptRun")
    _site(open_set(), check)
    assert [str(r) for r, _ in asked] == [str(tmp_path / "two")] * 2 and {repo for _, repo in asked} == {U}
