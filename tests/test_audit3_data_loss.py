"""Audit round 3, group A: what lost data or let a private key out."""
import asyncio

import pytest
from site_apt_rows import Repo
from site_format3 import write_format3
from typer.testing import CliRunner

from apt_tree import make_tree
from mmw import cli
from mmw.core import certs, config, points
from mmw.core.pool import Pool
from mmw.core.publisher.nginx import nginx_files
from mmw.site import adopt, ops
from mmw.site.apply import apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import init_root, load_site, parse_keep, parse_lag
from mmw.site.mset import open_set
from mmw.site.tracks import PointDraft, split_tracks


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


# ── a TLS key is there whole, or not at all ─────────────────────────────────

def test_a_kill_while_writing_the_key_leaves_none(tmp_path, monkeypatch):
    def killed(*_a):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(certs.disk_io.ops, "fsync", killed)
        with pytest.raises(KeyboardInterrupt):
            certs.generate_key_and_csr(["a.test"], tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_an_empty_key_an_older_mmw_left_is_made_again(tmp_path):
    (tmp_path / "mirror.key").write_bytes(b"")
    key, _cnf, _csr = certs.generate_key_and_csr(["a.test"], tmp_path)
    assert b"PRIVATE KEY" in key.read_bytes() and key.stat().st_mode & 0o777 == 0o600


def test_a_damaged_key_is_never_replaced(tmp_path):
    (tmp_path / "mirror.key").write_bytes(b"half a key")
    with pytest.raises(ValueError):
        certs.generate_key_and_csr(["a.test"], tmp_path)
    assert (tmp_path / "mirror.key").read_bytes() == b"half a key"


def test_a_key_made_by_another_process_meanwhile_stays(tmp_path):
    (tmp_path / "k").write_bytes(b"theirs")
    assert certs.write_private_key(tmp_path / "k", b"mine") is False
    assert [p.name for p in tmp_path.iterdir()] == ["k"] and (tmp_path / "k").read_bytes() == b"theirs"


# ── prune keeps a configured PyPI or VS Code source's history ───────────────

@pytest.mark.parametrize("name,source", [
    ("pypi", config.PypiSource(provider="pypi", all=True)),
    ("vscode", config.VscodeSource(provider="vscode"))])
def test_prune_keeps_a_configured_provider(tmp_path, name, source):
    cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path, keep_points=2), sources=[source])
    gone_cfg = cfg.model_copy(update={"sources": []})
    with Pool(tmp_path) as pool:
        for d in (1, 2, 3):
            pool.record_point(name, PointDraft("", f"files:{d}", f"202611{d:02d}T000000Z", {}, {f"x/{d}": f"c{d}"}),
                              f"202611{d:02d}T120000Z")
        assert len(points.retention_plan(pool, [], cfg=cfg)) == 1           # by keep_points, like any other
        assert points.orphaned_histories(pool, cfg) == []
        assert points.orphaned_histories(pool, gone_cfg) == [(name, 3)]     # really removed: said


# ── Clean up keeps what another network's next bundle builds on ─────────────

BASE, REPO = "ex.org/debian", "debian"


def _bring(root, tmp_path, network, day):
    repo = Repo(BASE)
    repo.suite("noble", f"{day:02d} Nov 2026 00:00:00 UTC", [])
    stamp = f"202611{day:02d}T000000Z"
    pts = [(d, stamp, None) for d in split_tracks(repo.rows, [BASE], repo.read, stamp)]
    path = write_format3(tmp_path / f"{network}-{day}.tar", network, {REPO: ("Debian", [BASE], pts)},
                         repo.blobs, created=stamp, selection=True)
    return apply_to_set(open_set([str(root)]), path, place={"*": str(root)}, say=lambda *a: None)


@pytest.fixture
def two_networks(tmp_path):
    root = tmp_path / "srv"
    home = init_root(root, name="main", set_id="s1", network="oak")
    _bring(root, tmp_path, "oak", 1)
    _bring(root, tmp_path, "elm", 2)
    for day in (3, 4, 5):
        _bring(root, tmp_path, "oak", day)
    ops.keep_here(home, 1)
    return home, root


def test_clean_keeps_each_networks_newest(two_networks):
    home, _root = two_networks
    assert [i.date for i in ops.clean_plan_here(home)] == ["2026-11-03", "2026-11-01"]   # 5 served, 4 before, 2 elm's


def test_clean_keeps_a_guess_until_a_network_is_known(two_networks):
    home, _root = two_networks
    with SiteDB(home) as db:
        db.delete_metas(list(db.metas("brought:")))
        (t,) = [t for t in db.tracks(REPO) if t.name]
        assert set(ops._networks_newest(db, t)) == {db.points(t.id)[0].id}   # one slice here: its newest


def test_delete_says_whose_newest_it_is_and_yes_overrides(two_networks):
    home, _root = two_networks
    with pytest.raises(ValueError, match="newest from elm.*--yes"):
        ops.delete_point(home, REPO, "2026-11-02")
    ops.delete_point(home, REPO, "2026-11-02", force=True)
    with SiteDB(home) as db:
        (t,) = [t for t in db.tracks(REPO) if t.name]
        assert [p.date[6:8] for p in db.points(t.id)] == ["05", "04", "03", "01"]


@pytest.mark.parametrize("day,name,says", [("02", None, "newest point one of"), ("03", "golden", "labelled golden")])
def test_the_tui_asks_and_deletes_what_the_cli_wants_yes_for(two_networks, day, name, says):
    from textual.widgets import DataTable

    from mmw.tui.site.app import SiteApp
    from mmw.tui.ui.dialog import ConfirmDialog
    from waiting import until
    home, root = two_networks
    if name:
        ops.label_point(home, REPO, f"2026-11-{day}", name)

    def held():
        with SiteDB(home) as db:
            return [p.date[6:8] for t in db.tracks(REPO) if t.name for p in db.points(t.id)]

    async def go():
        app = SiteApp(open_set([str(root)]))
        async with app.run_test(size=(140, 45)) as pilot:
            await until(pilot, lambda: app.screen.query("#site-history")
                        and app.screen.query_one("#site-history", DataTable).row_count >= 5)
            table = app.screen.query_one("#site-history", DataTable)
            table.move_cursor(row=next(i for i in range(table.row_count) if f"{day} Nov" in str(table.get_row_at(i)[0])))
            await pilot.pause()
            app.screen.action_delete()
            await until(pilot, lambda: isinstance(app.screen, ConfirmDialog) and app.screen.query("Button"))
            assert says in " ".join(str(w.render()) for w in app.screen.query("Static, Label"))
            app.screen.dismiss(True)
            await until(pilot, lambda: day not in held())
    asyncio.run(go())
    assert len(held()) == 4


# ── the TUI writes its change onto the file as it is now ────────────────────

def _app(tmp_path, extra=""):
    from mmw.tui.app import MmwApp
    (tmp_path / "mmw.toml").write_text(f'[settings]\nmirror_dir = "{tmp_path / "m"}"\nmax_connections = 4\n{extra}')
    return MmwApp(config.load(tmp_path), tmp_path)


def _in(app, go):
    async def run():
        async with app.run_test():
            await go()
    asyncio.run(run())


SRC = '\n[[sources]]\nurl = "http://a.test/debian"\nprovider = "apt"\nsuites = ["sid"]\n'


def test_a_save_keeps_what_another_program_wrote(tmp_path):
    app = _app(tmp_path)

    async def go():
        now = config.load(tmp_path)
        config.save(now.model_copy(update={
            "settings": now.settings.model_copy(update={"keep_points": 7}),
            "sources": [config.SourceConfig(url="http://b.test/debian", suites=["sid"])]}), tmp_path)
        # The settings form saves every field it shows, keep_points as this app read it.
        await app.save_settings(max_connections=9, keep_points="all")
    _in(app, go)
    saved = config.load(tmp_path)
    assert (saved.settings.max_connections, saved.settings.keep_points) == (9, 7)
    assert [s.url for s in saved.sources] == ["http://b.test/debian"]
    assert app.cfg.settings.keep_points == 7


def test_a_file_that_cannot_be_read_is_not_overwritten(tmp_path):
    app = _app(tmp_path)

    async def go():
        (tmp_path / "mmw.toml").write_text("max = = 1\n")
        with pytest.raises(ValueError, match="nothing was written"):
            await app.save_settings(max_connections=9)
    _in(app, go)
    assert (tmp_path / "mmw.toml").read_text() == "max = = 1\n"


def test_an_edit_of_an_entry_changed_meanwhile_is_refused(tmp_path):
    seen = _app(tmp_path, SRC).cfg.sources[0]
    now = config.load(tmp_path)
    assert config.as_seen(now, "sources", seen) is now
    wider = now.model_copy(update={"sources": [seen.model_copy(update={"suites": ["sid", "trixie"]})]})
    with pytest.raises(ValueError, match="changed in mmw.toml"):
        config.as_seen(wider, "sources", seen)
    with pytest.raises(ValueError, match="removed from mmw.toml"):
        config.as_seen(now.model_copy(update={"sources": []}), "sources", seen)


def test_an_entry_as_the_editor_leaves_it_is_not_a_change(tmp_path):
    """A form gives every dimension, empty ones too; the file leaves them out."""
    select = config.NetworkSelect(source="http://a.test/debian", suites=[], components=[], arches=[])
    cfg = _app(tmp_path, SRC).cfg.model_copy(update={"networks": [config.NetworkConfig(name="lab", select=[select])]})
    config.save(cfg, tmp_path)
    now = config.load(tmp_path)
    assert config.as_seen(now, "networks", cfg.networks[0]) is now


# ── adopting again never takes in what mmw itself made ──────────────────────

def _adopt(path, *extra):
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(path), *extra, "--yes"])
    assert r.exit_code == 0, r.output
    return r


def _held(home):
    with SiteDB(home) as db:
        return {p for st in db.repo_states() for t in db.tracks(st.repo) for pt in db.points(t.id)
                for p in db.point_files(pt.id)}


def test_adopting_the_archives_own_folder_twice_takes_in_nothing_of_mmws(tmp_path):
    d = make_tree(tmp_path / "deb.test/debian", day=1)
    (d / "README").write_text("upstream's own")
    _adopt(d, "--as", "deb.test/debian")
    home = d / ".mmw/site"
    (d / ".mmw/tls").mkdir(exist_ok=True)
    (d / ".mmw/tls/mirror.key").write_text("private")
    first = _held(home)
    assert "deb.test/debian/README" in first and list(d.rglob(".mmw-dated"))
    _adopt(d)
    assert _held(home) == first


def test_adopting_the_folder_above_twice_takes_in_no_dated_tree(tmp_path):
    make_tree(tmp_path / "www/deb.test/debian", day=1)
    _adopt(tmp_path / "www")
    first = _held(tmp_path / "www/.mmw/site")
    _adopt(tmp_path / "www")
    assert _held(tmp_path / "www/.mmw/site") == first


def test_verify_names_a_point_holding_private_files_and_its_fix_works(tmp_path, monkeypatch):
    d = make_tree(tmp_path / "deb.test/debian", day=1)
    _adopt(d, "--as", "deb.test/debian")
    with monkeypatch.context() as m:                         # as mmw up to 1.5.14 did
        m.setattr(adopt, "_mirror_made", lambda _p: False)
        m.setattr(adopt, "_root_made", lambda _r: set())
        _adopt(d)
    home = d / ".mmw/site"
    leaked = [p for p in d.rglob("site.toml") if p.parent != home]
    assert leaked
    r = CliRunner().invoke(cli.app, ["site", "verify"])
    assert r.exit_code == 4 and "private .mmw files" in r.output and "replace every signing key" in r.output
    with SiteDB(home) as db:
        label = db.repo_states()[0].label
        t = next(t for t in db.tracks(db.repo_states()[0].repo) if not t.name)
        day = db.points(t.id)[0].date
    when = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
    r = CliRunner().invoke(cli.app, ["site", "delete", label, when, "--track", "files", "--yes"])
    assert r.exit_code == 0, r.output
    assert not [p for p in d.rglob("site.toml") if p.parent != home]
    assert ops.verify(home) == []


def test_nginx_never_serves_a_private_folder():
    from mmw.providers.base import Site
    unit = config.MirrorConfig(name="a", provider="apt", source="http://a.test/debian",
                               source_url="http://a.test/debian", suite="sid", component="main", arch="amd64")
    conf = nginx_files([unit], "/srv/mmw", sites=[Site("pypi.org", root="pypi.org")])["nginx/mirror.conf"].decode()
    assert conf.count("server {") == 2 == conf.count(r"location ~ /\.mmw(/|$) {")


# ── a keep or lag no date can hold ──────────────────────────────────────────

def test_ages_and_counts_have_a_limit():
    for bad in ("999999d", "9" * 30 + "d", "9" * 30, "36501d", "²"):
        with pytest.raises(ValueError):
            parse_keep(bad)
    with pytest.raises(ValueError):
        parse_lag("999999d")
    assert (parse_keep("36500d"), parse_keep("090d"), parse_lag("7d"), parse_lag("00d")) == \
        ("36500d", "090d", "7d", None)


def test_a_mirror_already_locked_up_by_one_opens_again(two_networks):
    home, _root = two_networks
    text = (home / "site.toml").read_text().replace("keep = 1", 'keep = "999999999d"\nlag = "999999d"')
    (home / "site.toml").write_text(text)
    assert (load_site(home).keep, load_site(home).lag) == ("all", "36500d")
    assert CliRunner().invoke(cli.app, ["site", "status"]).exit_code == 0
    r = CliRunner().invoke(cli.app, ["site", "settings", "--lag", "none"])
    assert r.exit_code == 0 and load_site(home).lag is None, r.output
