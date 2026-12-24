"""Audit round 3, group J: the command line, mmw.toml and what they say."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from textual.widgets import Input, ListView
from typer.testing import CliRunner

from apt_upstream import UpstreamRepo
from debs import make_deb
from mmw import cli
from mmw.core import config
from mmw.core import update as U
from mmw.core.pool import Pool
from mmw.core.signing import Keyring, SigningError
from mmw.site.db import SiteDB
from mmw.site.home import init_root
from mmw.site.mset import open_set, root_at
from test_audit3_networks import U as UREPO, _apply, _bundle
from test_audit3_parity import _mmw, _tui, conf  # noqa: F401
from test_completion import complete
from waiting import until

TOML = '''# my mirror
[settings]
mirror_dir = "{pool}"   # the big disk
database = "{pool}/.pool/mmw.db"
update_check = false
# not too many
max_connections = 12 # was 20

# Ubuntu, for the lab
[[sources]]
url = "http://archive.ubuntu.com/ubuntu"
suites = [
  "noble",   # LTS
  "noble-updates",
]
components = ["main"] # only main
gpg_key_name = "a # b.gpg" # c
extra_files = ["https://archive.ubuntu.com/x"]
# arches = ["arm64"]

# Docker, below it
[[sources]]
url = "https://download.docker.com/linux/ubuntu"
components = ["stable"]
include_sources = false  # not yet

  # the suite that differs
  [[sources.suite_overrides]]
  suite = "noble"
  components = ["test"]

[[networks]]
name = "lab"
root = "/srv/lab"
certs = true # yes

  # only amd64
  [[networks.select]]
  source = "http://archive.ubuntu.com/ubuntu"
  arches = ["amd64"]

# the end
'''


# ── 90: the comments in mmw.toml ─────────────────────────────────────────────

@pytest.fixture
def written(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_CFG_DIR", cli._CFG_DIR)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    text = TOML.format(pool=tmp_path / "pool")
    (tmp_path / "mmw.toml").write_text(text)
    return tmp_path, text


def _lines(where, text):
    """(lines gone, lines new) since `text`."""
    now = (where / "mmw.toml").read_text().splitlines()
    then = text.splitlines()
    return [ln for ln in then if ln not in now], [ln for ln in now if ln not in then]


def test_a_save_that_changes_nothing_leaves_the_file_as_it_is(written):
    where, text = written
    config.save(config.load(where), where)
    assert (where / "mmw.toml").read_text() == text


def test_a_change_touches_its_own_lines_only(written):
    where, text = written
    _mmw(where, "settings", "--max-connections", "5")
    assert _lines(where, text) == (["max_connections = 12 # was 20"], ["max_connections = 5 # was 20"])
    _mmw(where, "keep", "7", "--repo", "http://archive.ubuntu.com/ubuntu")
    gone, new = _lines(where, text)
    assert "keep_points = 7" in new and gone == ["max_connections = 12 # was 20"]
    assert config.load(where).sources[0].keep_points == 7
    _mmw(where, "network", "edit", "lab", "--no-certs")
    assert "certs = false # yes" in (where / "mmw.toml").read_text()


def test_entries_added_and_removed_leave_the_others_alone(written):
    where, text = written
    cfg = config.load(where)
    config.save(cfg.model_copy(update={"sources": [cfg.sources[1], config.SourceConfig(url="http://x.test/z")]}), where)
    now = (where / "mmw.toml").read_text()
    assert "Ubuntu, for the lab" not in now and "# my mirror" in now and "# the end" in now
    assert "# Docker, below it\n[[sources]]\nurl = \"https://download.docker.com" in now
    assert [s.url for s in config.load(where).sources] == ["https://download.docker.com/linux/ubuntu", "http://x.test/z"]


def test_a_renamed_network_keeps_its_comments(written):
    where, _text = written
    cfg = config.load(where)
    config.save(cfg.model_copy(update={"networks": [cfg.networks[0].model_copy(update={"name": "oak"})]}), where)
    now = (where / "mmw.toml").read_text()
    assert 'name = "oak"' in now and "certs = true # yes" in now and "# only amd64" in now


@pytest.mark.parametrize("text", [
    'networks = [{name = "a"}]\n[settings]\nmirror_dir = "/x"\n',
    '[settings]\nmirror_dir = "/x"\nmax_connections = 3\n[[networks]]\nname="a"\nselect=[{source="http://u.test/u"}]',
    '[ settings ]\n"mirror_dir" = "/x" # c\n[[ networks ]]\nname = \'a\'\n[[networks.select]]\nsource = """http://u.test/u"""\n',
    '[settings]\r\nmirror_dir = "/x"\r\n# c\r\n[[networks]]\r\nname = "a"\r\n',
])
def test_whatever_way_it_is_written_the_save_says_what_was_saved(tmp_path, text):
    (tmp_path / "mmw.toml").write_bytes(text.encode())
    cfg = config.load(tmp_path)
    new = cfg.model_copy(update={
        "settings": cfg.settings.model_copy(update={"max_connections": 9}),
        "networks": [cfg.networks[0].model_copy(update={"prune": False, "root": Path("/srv/#a")}),
                     config.NetworkConfig(name="b")]})
    config.save(new, tmp_path)
    assert config._config_data(config.load(tmp_path)) == config._config_data(new)


# ── 76: an architecture one suite doesn't have ───────────────────────────────

@pytest.fixture
def two_suites(tmp_path, monkeypatch):
    """bookworm has amd64, trixie riscv64 too; the source asks for both."""
    monkeypatch.setattr(cli, "_CFG_DIR", cli._CFG_DIR)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    debs = tmp_path / "debs"
    up = UpstreamRepo(tmp_path, {("bookworm", "main"): [make_deb(debs, "tool", "1.0")],
                                 ("trixie", "main"): [make_deb(debs, "tool", "2.0"), make_deb(debs, "tool", "2.0", "riscv64")]},
                      arches=("amd64", "riscv64"), suite_arches={"bookworm": ("amd64",)})
    config.save(config.Config(settings=config.Settings(mirror_dir=tmp_path / "pool", update_check=False),
                              sources=[up.source(["bookworm", "trixie"]).model_copy(update={"name": "deb"})],
                              networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub", bundle_dir=tmp_path / "out",
                                                             nginx=False, certs=False)]), tmp_path)
    yield tmp_path, up
    up.close()


SKIPPED = "bookworm has no riscv64 — left out of that suite"


def test_a_suite_without_an_architecture_is_mirrored_without_it(two_suites):
    where, up = two_suites
    dry = _mmw(where, "dry-run")
    assert SKIPPED in dry and "trixie has no" not in dry
    assert SKIPPED in _mmw(where, "sync", "--quiet")
    assert SKIPPED in _mmw(where, "sync", "--quiet")               # said each time, and never a failure
    _mmw(where, "verify")
    _mmw(where, "publish", "--quiet")
    _mmw(where, "bundle", "-n", "lab")
    dists = next((where / "pub").glob("*/ubuntu/dists"))
    assert (dists / "bookworm/main/binary-amd64/Packages.xz").is_file()
    assert (dists / "trixie/main/binary-riscv64/Packages.xz").is_file()
    assert sorted(p.name for p in dists.parent.rglob("*.deb")) == ["tool_1.0_amd64.deb", "tool_2.0_amd64.deb",
                                                                  "tool_2.0_riscv64.deb"]


def test_the_tuis_dry_run_says_it_too(two_suites):
    where, _up = two_suites
    Pool(where / "pool").close()

    async def check(app, pilot):
        unit = next(m for m in app.cfg.mirrors if m.suite == "bookworm" and m.arch == "riscv64")
        await app.screen.start(app.cfg, [unit], dry_run=True)
        await until(pilot, lambda: any(c._done for c in app.screen.query("MirrorCard")))
        await until(pilot, lambda: any(SKIPPED in str(w.render()) for w in app.screen.query("Static, Label")))
    _tui(where, check, section="sync")


# ── 78: trixie's keyrings ────────────────────────────────────────────────────

def test_keys_dir_finds_pgp_keyrings(conf):  # noqa: F811
    ring = Keyring(conf / "k")
    ring.generate("deb")
    from mmw.core.keys import dearmor
    (conf / "keyrings").mkdir()
    (conf / "keyrings/debian-archive-keyring.pgp").write_bytes(dearmor(ring.public_armor("deb")))
    ring.stop_agent()
    (conf / "debian.sources").write_text("Types: deb\nURIs: http://deb.test/debian\nSuites: trixie\nComponents: main\n"
                                         "Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp\n")
    _mmw(conf, "add", "-f", conf / "debian.sources", "--keys-dir", conf / "keyrings")
    assert "BEGIN PGP" in next(s for s in config.load(conf).sources if "deb.test" in s.url).gpg_key


# ── 79: suite names, a key's end, an old day's Valid-Until ───────────────────

def test_a_suite_goes_by_its_directory_not_its_alias():
    from mmw.site.tracks import track_suite
    at = "d.org/debian/dists/"
    assert track_suite({"name": at + "bookworm", "suite": "oldstable", "codename": "bookworm"}) == "bookworm"
    assert track_suite({"name": at + "stable", "suite": "stable", "codename": "trixie"}) == "stable"
    assert track_suite({"name": "d.org/flat", "suite": None, "codename": None}) == "flat"
    assert track_suite({"name": "", "suite": None, "codename": None}) == "files"


def _aliased(tmp_path, root, n):
    fields = {UREPO: {"Suite": "stable"}}
    _apply(root, _bundle(tmp_path, "oak", n, {UREPO: ["noble", "jammy"]}, fields=fields))


def test_an_alias_two_suites_share_never_stands_for_the_wrong_one(tmp_path):
    root = tmp_path / "srv"
    init_root(root, name="main", set_id="s1", network="oak")
    _aliased(tmp_path, root, 1)
    _aliased(tmp_path, root, 2)
    from mmw.site import ops
    home = open_set([str(root)]).roots[0].home
    said = ops.serve_preview(home, "U", "2026-11-01")
    assert sorted(line.split()[0] for line in said.target) == ["jammy", "noble"]
    assert [line.split()[0] for line in ops.serve_preview(home, "U", "2026-11-01", "noble").target if "11-01" in line] == ["noble"]


def _ending_key(tmp_path, when):
    """A private key, armoured, that ends `when` (gpg's words)."""
    home = tmp_path / "gh"
    home.mkdir(mode=0o700, exist_ok=True)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback", "--passphrase", ""]
    subprocess.run([*gpg, "--faked-system-time", "20200101T000000", "--quick-gen-key", "k <k@example.com>", "ed25519",
                    "sign", when], check=True, capture_output=True)
    armor = subprocess.run([*gpg, "--armor", "--export-secret-keys"], check=True, capture_output=True, text=True).stdout
    subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"], capture_output=True)
    return armor


def test_a_signing_key_with_an_end_date_says_so(conf):  # noqa: F811
    soon = datetime.now(timezone.utc) + timedelta(days=20)
    (conf / "k.asc").write_text(_ending_key(conf, soon.strftime("%Y%m%dT%H%M%S")))
    assert f"expires on {soon:%Y-%m-%d}" in _mmw(conf, "signing-key", "import", "soon", "-f", conf / "k.asc")
    assert f"expires {soon:%Y-%m-%d}" in _mmw(conf, "signing-key", "list")


def test_an_expired_key_is_named_as_that(conf, monkeypatch):  # noqa: F811
    (conf / "k.asc").write_text(_ending_key(conf, "20210101T000000"))
    out = _mmw(conf, "signing-key", "import", "old", "-f", conf / "k.asc", code=1)
    assert "expired on 2021-01-01" in out and "passphrase" not in out
    ring = Keyring(config.load(conf).settings.mirror_dir)
    monkeypatch.setattr(Keyring, "remove", lambda self, name: None)          # as one that ended after its import
    with pytest.raises(SigningError):
        ring.import_armored((conf / "k.asc").read_text(), "old")
    with pytest.raises(SigningError, match="signing key 'old': it expired on 2021-01-01"):
        ring.clearsign("old", b"x")
    assert "expired 2021-01-01" in _mmw(conf, "signing-key", "list")
    ring.stop_agent()


def test_a_file_that_is_no_key_isnt_called_a_public_one(conf):  # noqa: F811
    (conf / "x.txt").write_text("hello")
    out = _mmw(conf, "signing-key", "import", "x", "-f", conf / "x.txt", code=1)
    assert "public key" not in out and "PRIVATE KEY BLOCK" in out


@pytest.fixture
def old_day(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    init_root(root, name="main", set_id="s1", network="oak")
    for n, last in ((1, "Mon, 02 Nov 2026 00:00:00 UTC"), (2, "Mon, 02 Nov 2099 00:00:00 UTC")):
        _apply(root, _bundle(tmp_path, "oak", n, {UREPO: ["noble"]}, until=last))
    from mmw.site import recents
    recents.remember(str(root))
    return root


def test_serving_a_day_past_its_valid_until_says_apt_refuses_it(old_day):
    run = CliRunner().invoke(cli.app, ["site", "serve", "U", "2026-11-01", "--yes"])
    assert run.exit_code == 0 and run.output.count("past its Valid-Until (2026-11-02)") == 1, run.output
    run = CliRunner().invoke(cli.app, ["site", "serve", "U", "2026-11-02", "--yes"])
    assert run.exit_code == 0 and "Valid-Until" not in run.output, run.output


def test_so_does_serving_a_bundles_day_and_the_tui(old_day):
    from mmw.site import ops
    said = []
    ops.serve_bundle([s for s in ops.bundle_plan(open_set([str(old_day)]), "2026-11-01") if s.changes], warn=said.append)
    assert len(said) == 1 and "past its Valid-Until" in said[0]
    assert root_at(str(old_day)).serve_preview(UREPO, "2026-11-01").warnings == []        # served already


# ── 87, 114: merge ───────────────────────────────────────────────────────────

@pytest.fixture
def mixed(conf):  # noqa: F811
    cfg = config.load(conf)
    config.save(cfg.model_copy(update={"sources": [*cfg.sources, config.PypiSource(
        provider="pypi", pythons=["3.12"], platforms=["linux-glibc"], requirements=["six"])]}), conf)
    Pool(cfg.settings.mirror_dir).close()
    return conf


@pytest.mark.parametrize("pair", [("pypi", "ubuntu"), ("ubuntu", "pypi")])
def test_only_apt_repositories_merge(mixed, pair):
    before = (mixed / "mmw.toml").read_text()
    for extra in (["--dry-run"], ["--yes"]):
        assert "only APT repositories can be merged" in _mmw(mixed, "merge", *pair, *extra, code=1)
    assert (mixed / "mmw.toml").read_text() == before


def test_the_tui_offers_only_apt_repositories_to_merge(mixed):
    async def check(app, pilot):
        rows = app.screen._rows
        listing = app.screen.query_one("#repo-list", ListView)

        def at(name):
            return next(i for i, r in enumerate(rows) if r.kind == "source" and r.source.name == name)
        listing.index = at("pypi")
        await pilot.pause()
        await pilot.press("m")
        await until(pilot, lambda: any("only APT repositories" in str(n) for n in app.notes))
        listing.index = at("ubuntu")
        await pilot.pause()
        await pilot.press("m")
        await until(pilot, lambda: app.screen.query("SelectionList"))
        options = app.screen.query_one("SelectionList")
        await until(pilot, lambda: options.option_count)
        assert [str(options.get_option_at_index(i).value).split()[0] for i in range(options.option_count)] == ["debian"]
    _tui(mixed, check)


def test_merge_and_history_complete(mixed, monkeypatch):
    monkeypatch.chdir(mixed)
    assert "ubuntu" in complete("merge", "") and "pypi" not in complete("merge", "")
    assert not any("ubuntu" in c for c in complete("merge", "ubuntu", "")) and "debian" in complete("merge", "ubuntu", "")


def test_history_dates_complete_for_label_and_delete(two_suites, monkeypatch):
    where, _up = two_suites
    _mmw(where, "sync", "--quiet")
    monkeypatch.chdir(where)
    for command in ("label", "delete"):
        assert "2022-04-21" in complete("history", command, "deb", "")


def test_zsh_offers_a_name_with_an_apostrophe_whole(tmp_path):
    from mmw.completion_bash import _zsh_word
    name = """deb ian's "$x" `y`:z"""
    # As zsh reads it: the single-quoted word of the eval, then a double-quoted one inside it.
    once = subprocess.run(["bash", "-c", f"printf %s '\"{_zsh_word(name)}\"'"], capture_output=True, text=True).stdout
    twice = subprocess.run(["bash", "-c", f"printf %s {once}"], capture_output=True, text=True).stdout
    assert twice == name.replace(":", "\\:")


# ── 89, 113: signing of a layer ──────────────────────────────────────────────

@pytest.fixture
def layered(conf):  # noqa: F811
    ring = Keyring(config.load(conf).settings.mirror_dir)
    ring.generate("k")
    ring.stop_agent()
    deb = conf / "pool/layers/lab/ubuntu/noble/main"
    deb.mkdir(parents=True)
    make_deb(deb, "own", "1.0")
    Pool(conf / "pool").close()
    _mmw(conf, "packages", "signing", "ubuntu", "-n", "lab", "--resign", "k", "--drop-valid-until")
    return conf


def test_upstreams_signature_is_refused_before_anything_is_saved(layered):
    before = (layered / "mmw.toml").read_text()
    out = _mmw(layered, "packages", "signing", "ubuntu", "-n", "lab", "--upstream", code=1)
    assert "has custom packages" in out and (layered / "mmw.toml").read_text() == before


def test_leaving_resign_lets_valid_until_be(layered):
    assert "ubuntu on lab: unsigned" in _mmw(layered, "packages", "signing", "ubuntu", "-n", "lab", "--unsigned")
    (layer,) = config.load(layered).networks[0].layers
    assert (layer.signing, layer.drop_valid_until) == ("unsigned", False)
    out = _mmw(layered, "packages", "signing", "ubuntu", "-n", "lab", "--drop-valid-until", code=2)
    assert "--resign KEY" in out


def test_the_far_side_too(old_day):
    home = open_set([str(old_day)]).roots[0].home
    ring = Keyring(home)
    ring.generate("k")
    ring.stop_agent()
    for args in (["--resign", "k", "--drop-valid-until"], ["--unsigned"]):
        run = CliRunner().invoke(cli.app, ["site", "packages", "signing", "U", *args])
        assert run.exit_code == 0, run.output
    from mmw.site.layers import site_layer_dir
    deb = site_layer_dir(home, UREPO) / "noble/main"
    deb.mkdir(parents=True)
    make_deb(deb, "own", "1.0")
    run = CliRunner().invoke(cli.app, ["site", "packages", "signing", "U", "--upstream"])
    assert run.exit_code == 1 and "cannot stay" in run.output, run.output
    with SiteDB(home) as db:
        assert db.layer(UREPO).signing == "unsigned"


# ── 113, 116: certificates, contradicting options, a suite that isn't there ──

@pytest.mark.parametrize("days", ["0", "-1", "99999999"])
def test_a_certificates_days_are_checked(conf, old_day, days):  # noqa: F811
    for args in (["certs"], ["site", "certs"]):
        out = _mmw(conf, *args, "--days", days, code=2)
        assert "36500" in out and "Traceback" not in out


def test_signing_doesnt_first_say_not_signed_yet(tmp_path, capsys):
    from mmw.commands.certs import report_cert
    assert report_cert(tmp_path, ["a"], signing=True) and capsys.readouterr().out == ""
    report_cert(tmp_path, ["a"])
    assert "not signed yet" in capsys.readouterr().out


def test_keep_and_keep_all_are_one_choice(old_day):
    run = CliRunner().invoke(cli.app, ["site", "settings", "--keep", "3", "--keep-all"])
    assert run.exit_code == 2 and "one choice" in run.output
    assert open_set([str(old_day)]).roots[0].keep_setting() != "3"


def test_keep_says_when_the_suite_isnt_there(conf):  # noqa: F811
    out = _mmw(conf, "keep", "5", "--repo", "ubuntu", "--suite", "nobel")
    assert "ubuntu has no suite 'nobel' — it has jammy, noble" in out
    assert "no suite" not in _mmw(conf, "keep", "5", "--repo", "ubuntu", "--suite", "noble")
    assert "no suite" not in _mmw(conf, "keep", "default", "--repo", "ubuntu", "--suite", "nobel")


def test_so_does_the_tuis_edit_source(conf):  # noqa: F811
    async def check(app, pilot):
        listing = app.screen.query_one("#repo-list", ListView)
        listing.index = next(i for i, r in enumerate(app.screen._rows) if r.kind == "source" and r.source.name == "ubuntu")
        await pilot.pause()
        await pilot.press("e")
        await until(pilot, lambda: app.screen.query("#edit-source-keep-suites"))
        app.screen.query_one("#edit-source-keep-suites", Input).value = "nobel=3"
        await pilot.pause()
        app.screen._save() if hasattr(app.screen, "_save") else await pilot.press("ctrl+s")
        await until(pilot, lambda: any("no suite 'nobel'" in str(n) for n in app.notes))
    _tui(conf, check)


# ── 111: an update that upgraded nothing ─────────────────────────────────────

@pytest.mark.parametrize("said,why", [
    ("Nothing to upgrade", "try again later"),
    ("Nothing to upgrade\nhint: it is pinned; use uv tool install x@latest", "it is pinned; use uv tool install x@latest")])
def test_an_update_that_upgraded_nothing_is_no_update(said, why):
    ok, last = U.run_update(U.InstallKind("uv-tool", ["printf", "%s\n", said], ""), progress=lambda line: None)
    assert not ok and "found nothing to upgrade" in last and why in last


def test_an_update_that_changed_the_version_is_one(monkeypatch):
    seen = iter(["1.0", "1.1"])
    monkeypatch.setattr(U, "current_version", lambda: next(seen))
    assert U.run_update(U.InstallKind("uv-tool", ["true"], ""), progress=lambda line: None) == (True, "")


# ── 112: starting nginx ──────────────────────────────────────────────────────

def test_the_commands_that_start_nginx_name_this_root(tmp_path):
    from mmw.core.publisher.nginx_container import deployment_files
    from mmw.site.apply import start_nginx
    root = tmp_path / "s & r"
    for rel, body in deployment_files("lab.one", with_gallery=True).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(body)
    (root / "vscode-gallery").mkdir()
    for tar in ("nginx/n.tar", "vscode-gallery/p.tar"):
        (root / tar).write_text("")
    *loads, fill, up = start_nginx(root)
    assert [cmd.split(" -i ")[0] for cmd in loads] == ["docker load"] * 2
    (tmp_path / "h").mkdir()
    subprocess.run(["bash", "-c", fill], check=True, env={**os.environ, "HOME": str(tmp_path / "h")})
    (made,) = (tmp_path / "h").iterdir()
    assert up == f"docker compose -f ~/{made.name} up -d"
    text = made.read_text()
    assert "/path/to" not in text and json.dumps(f"{root}:/srv/mmw:ro") in text and f"{root}/vscode-gallery:/data:ro" in text
