"""Audit round 3, group C: what is recorded as a point, when two states are
one, and when a point counts as complete."""
import asyncio
import json
import tarfile

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.core import config, points
from mmw.core.downloader import MirrorSummary
from mmw.core.pool import KIND_META, KIND_PKG, Pool
from mmw.core.publisher import publish_network
from mmw.core.publisher.bundle import bundle_network
from mmw.core.repository_points import current_repository_points, record_repository, set_current_repository_points
from mmw.core.verify import verify_mirror, verify_publish_unit
from mmw.providers import get_provider
from mmw.site import ops
from mmw.site.apply import apply_to_set
from mmw.site.db import SiteDB
from mmw.site.home import init_root
from mmw.site.mset import open_set
from mmw.site.tracks import PointDraft, split_tracks, waiting_ident
from site_apt_rows import Repo, sha
from site_format3 import write_format3
from test_provider_points import _cfg, _net, _record
from test_pypi_publish import _bump_pysocks, _src, _sync


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def clock(monkeypatch):
    """Every stamp mmw takes is `clock.now`; `clock.day(n)` sets it."""
    from mmw.core import snapshots
    from mmw.core.publisher import manifest

    class Clock:
        now = "20261201T120000Z"

        def day(self, n):
            self.now = f"202612{n:02d}T120000Z"
    c = Clock()
    for module in (manifest, snapshots):
        monkeypatch.setattr(module, "now_stamp", lambda: c.now)
    return c


def _current(md, repo):
    with Pool(md, read_only=True) as pool:
        return current_repository_points(pool, repo)


# ── two states are one point, or they are not ───────────────────────────────

DESC, STATS = ".vscode-meta/extensions/linux-x64/p.a.json", ".vscode-meta/statistics/linux-x64.json"


def _code_unit():
    src = config.VscodeSource(provider="vscode", kinds=["extensions"], platforms=["linux-x64"],
                              extensions=config.ExtensionSelection(ids=["p.a"]))
    return next(u for u in get_provider("vscode").expand(src) if u.dims.get("platform"))


def _refs(pool, unit, **bodies):
    entries = []
    for path, body in bodies.items():
        data = body.encode()
        pool.add(data, sha(data), "sha256", path.rsplit("/", 1)[-1], len(data))
        entries.append((sha(data), path, KIND_META if path.startswith(".") else KIND_PKG))
    pool.reconcile_refs(unit.name, entries, source=unit.source)
    pool.record_mirror(unit)


def _state(pool, unit, stamp, *others, **bodies):
    """Refs of `unit` at `stamp` holding these bodies, recorded (with `others`) and made current."""
    _refs(pool, unit, **bodies)
    recorded = record_repository(pool, "vscode", [unit, *others], None, stamp)
    set_current_repository_points(pool, "vscode", recorded)
    return recorded[0][:2]


def _build(n, installs=1):
    url = f"https://p.gallerycdn.vsassets.io/{n}.vsix"
    desc = {"publisher": {"publisherName": "p"}, "extensionName": "a",
            "versions": [{"version": f"{n}.0.0", "targetPlatform": "linux-x64",
                          "files": [{"assetType": "Microsoft.VisualStudio.Services.VSIXPackage", "source": url}]}]}
    return {DESC: json.dumps(desc), STATS: json.dumps({"p.a": installs}), url[8:]: f"vsix {n}"}


def test_install_counts_alone_make_no_point_and_a_state_that_returns_makes_one(tmp_path):
    unit = _code_unit()
    with Pool(tmp_path) as pool:
        first, new = _state(pool, unit, "20261201T120000Z", **_build(1))
        assert new
        assert _state(pool, unit, "20261202T120000Z", **_build(1, installs=2)) == (first, False)
        stats = pool._conn.execute("SELECT count(*) FROM point_unit_files f JOIN snapshot_paths p ON p.id = f.path "
                                   "WHERE f.point = ? AND p.path = ?", (first, STATS)).fetchone()[0]
        assert stats == 1                                            # a point never changes
        second, _ = _state(pool, unit, "20261203T120000Z", **_build(2))
        back, new = _state(pool, unit, "20261204T120000Z", **_build(1, installs=3))
        assert new and len({first, second, back}) == 3
        assert pool.points_of([back])[back].date == "20261204T120000Z"
        assert _state(pool, unit, "20261205T120000Z", **_build(1, installs=4)) == (back, False)


def test_a_point_an_older_mmw_named_by_its_counts_too_is_still_the_same(tmp_path):
    unit = _code_unit()
    with Pool(tmp_path) as pool:
        first, _ = _state(pool, unit, "20261201T120000Z", **_build(1))
        pool._conn.execute("UPDATE points SET ident = 'state:content:old' WHERE id = ?", (first,))
        pool._conn.commit()
        assert _state(pool, unit, "20261202T120000Z", **_build(1, installs=2)) == (first, False)


def _far(tmp_path, net, bundle):
    root = tmp_path / "far"
    if not root.exists():
        init_root(root, name="main", set_id="s1", network=net.name)
    apply_to_set(open_set([str(root)]), str(bundle), place={"*": str(root)}, say=lambda *a: None)
    return root


def _yanked(up, why):
    project = up.projects["pysocks"]
    project["serial"] += 1000
    for f in project["files"]:
        f["yanked"] = why


def _pages(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in (root / "pypi-data").rglob("*") if p.is_file()}


def test_an_unyanked_release_reaches_the_far_side(tmp_path, up, clock):
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    md, seen = cfg.settings.mirror_dir, []
    for n, why in enumerate((False, "CVE", False), 1):
        clock.day(n)
        _yanked(up, why)
        _sync(cfg)
        _record(cfg)
        seen += _current(md, "pypi")
        publish_network(lab, cfg, md)
        far = _far(tmp_path, lab, bundle_network(lab, cfg, md).out_path)
        assert _pages(far) == _pages(lab.root), n
    assert len(set(seen)) == 3
    with pytest.raises(ValueError, match="nothing to send"):
        bundle_network(lab, cfg, md)
    # Each day is still there, on both sides.
    from mmw.commands.history import prepare
    assert [r.date[6:8] for r in prepare(cfg) if r.repo == "pypi"] == ["03", "02", "01"]
    from mmw.core.transfer_ranges import available_transfer_dates
    assert [d[6:8] for d in available_transfer_dates(lab, md, cfg=cfg)] == ["03", "02", "01"]
    hist = ops.history(far / ".mmw/site", "pypi")
    assert [p.date[6:8] for _t, rows in hist for p, *_ in rows] == ["03", "02", "01"]


def test_a_selection_put_back_reaches_the_far_side(tmp_path, up, clock):
    """The same day's point under A, then B, then A again: only the arrival tells them apart."""
    lab = _net("lab", tmp_path)
    src = config.PypiSource(provider="pypi", pythons=["3.11", "3.12"], platforms=["linux-glibc"],
                            arches=["amd64"], all=True)
    cfg = _cfg(tmp_path, [src], [lab])
    md = cfg.settings.mirror_dir
    _sync(cfg)
    _record(cfg)
    served = []
    for n, python in enumerate(("3.11", "3.12", "3.11", "3.11"), 2):
        clock.day(n)
        net = lab.model_copy(update={"select": [config.NetworkSelect(source=src.url, pythons=[python])]})
        now = cfg.model_copy(update={"networks": [net]})
        far = _far(tmp_path, net, bundle_network(net, now, md, full=n == 5).out_path)
        served.append(_pages(far))
    assert served[0] != served[1] and served[2] == served[0] == served[3]


# ── half a sync of PyPI or VS Code is not a point ───────────────────────────

def _outcomes(units, bad=(), **why):
    return [MirrorSummary(mirror=u.name, total=1, **(why or {"failed": 1}) if u.name in bad else {}) for u in units]


def _after(cfg, units, outcomes):
    said, failed = [], []
    points.record_points_after_sync(cfg, cfg.settings.mirror_dir, {u.source for u in units}, say=said.append,
                                    outcomes=outcomes, attempted=units, failed=failed)
    return "\n".join(said), failed


def test_half_a_sync_records_no_point_and_the_whole_one_does(tmp_path, up):
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    md = cfg.settings.mirror_dir
    units = _sync(cfg)
    assert _after(cfg, units, _outcomes(units))[1] == []
    whole = _current(md, "pypi")
    _bump_pysocks(up)
    _sync(cfg)
    bad = units[0].name
    said, failed = _after(cfg, units, _outcomes(units, {bad}))
    assert _current(md, "pypi") == whole and failed == ["PyPI"]
    assert "PyPI: no point recorded" in said and bad in said
    said, failed = _after(cfg, units[1:], _outcomes(units[1:]))       # the failed part is still behind
    assert _current(md, "pypi") == whole and bad in said
    assert _after(cfg, units, _outcomes(units))[1] == [] and _current(md, "pypi") != whole


def test_a_first_sync_that_half_failed_is_refused_not_published_as_it_is(tmp_path, up):
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [_src()], [lab])
    units = _sync(cfg)
    said, _failed = _after(cfg, units, _outcomes(units, {units[0].name}))
    assert "nothing of it yet" in said and _current(cfg.settings.mirror_dir, "pypi") == []
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        assert not pool.network_tracks("lab") or not [t for t in pool.network_tracks("lab") if t.repo == "pypi"]
        for u in units:
            assert "no sync of PyPI has completed" in verify_publish_unit(u, lab, cfg.settings.mirror_dir, pool).error


def test_a_retry_counts_only_for_the_files_it_brought(tmp_path, up):
    cfg = _cfg(tmp_path, [_src()], [])
    md, units = cfg.settings.mirror_dir, _sync(cfg)
    a, b = units[0].name, units[1].name

    def cured(*outcomes):
        return [o.mirror for o in points.cured_by_retry(md, units, outcomes)]
    _after(cfg, units, _outcomes(units, {a}))
    assert cured(MirrorSummary(mirror=a, total=2, downloaded=2), MirrorSummary(mirror=b)) == [a]
    assert cured(MirrorSummary(mirror=a, total=2, failed=1)) == []
    assert cured(MirrorSummary(mirror=a)) == []                       # nothing on its list: that wasn't it
    _after(cfg, units, _outcomes(units, {a}, metadata_ok=False))      # its index couldn't be read
    assert cured(MirrorSummary(mirror=a, total=2, downloaded=2)) == []


def _half_synced(tmp_path):
    cfg = _cfg(tmp_path, [_src()], [_net("lab", tmp_path)])
    config.save(cfg, tmp_path)
    units = _sync(cfg)
    _after(cfg, units, _outcomes(units, {units[0].name}))
    assert _current(cfg.settings.mirror_dir, "pypi") == []

    async def retried(mirror, **_kw):
        return MirrorSummary(mirror=mirror.name, total=int(mirror.name == units[0].name))
    return cfg, units, retried


def test_retry_failed_records_the_point_it_completed(tmp_path, up, monkeypatch):
    from mmw.commands import retry_failed
    cfg, _units, retried = _half_synced(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(retry_failed, "retry_failed_mirror", retried)
    r = CliRunner().invoke(cli.app, ["retry-failed", "--dry-run"])
    assert r.exit_code == 0 and _current(cfg.settings.mirror_dir, "pypi") == []
    r = CliRunner().invoke(cli.app, ["retry-failed"])
    assert r.exit_code == 0 and "New repository point(s) — PyPI" in r.output, r.output
    assert _current(cfg.settings.mirror_dir, "pypi")


def test_the_tuis_retry_records_it_too(tmp_path, up, monkeypatch):
    from mmw.tui import sync as tui_sync
    from mmw.tui.app import MmwApp
    from waiting import until
    cfg, _units, retried = _half_synced(tmp_path)
    monkeypatch.setattr(tui_sync, "retry_failed_mirror", retried)
    app = MmwApp(cfg, tmp_path)

    async def go():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await app.start_sync(([], []), retry_failed=True)
            await until(pilot, lambda: _current(cfg.settings.mirror_dir, "pypi"))
    asyncio.run(go())


def test_extensions_that_cant_be_resolved_fail_the_sync_of_their_units(monkeypatch):
    from mmw.providers.vscode import provider as prov
    src = config.VscodeSource(provider="vscode", kinds=["extensions", "desktop"], platforms=["linux-x64"],
                              extensions=config.ExtensionSelection(ids=["p.a"]))
    vscode = get_provider("vscode")
    monkeypatch.setitem(vscode.catalog, src.identity, {})             # an earlier resolve in this process
    monkeypatch.setattr(prov.mp, "by_names", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("gallery down")))
    r = vscode.resolve(src)
    assert any("gallery down" in e for e in r.errors)
    extensions = [u for u in r.mirrors if u.dims["kind"] == "extensions"]
    assert len(extensions) == 2 and len(r.mirrors) > 2
    for u in extensions:
        with pytest.raises(RuntimeError, match="gallery down"):
            vscode.fetch_all(u, None)


# ── what a unit without files, or without a sync, says ──────────────────────

def test_a_unit_with_nothing_public_is_synced_all_the_same(tmp_path):
    unit = _code_unit()
    universal = unit.model_copy(update={"name": "universal", "dims": {"kind": "extensions"}})
    net = config.NetworkConfig(name="lab")
    with Pool(tmp_path) as pool:
        _refs(pool, universal, **{".vscode-meta/statistics/universal.json": "{}"})
        _state(pool, unit, "20261201T120000Z", universal, **_build(1))
        assert verify_publish_unit(universal, net, tmp_path, pool).complete
        never = next(u for u in get_provider("vscode").expand(config.VscodeSource(
            provider="vscode", kinds=["extensions"], platforms=["win32-x64"])) if u.dims.get("platform"))
        assert "nothing recorded to ship" in verify_publish_unit(never, net, tmp_path, pool).error


def test_a_selection_that_leaves_nothing_says_what_to_do(tmp_path):
    with Pool(tmp_path) as pool, pytest.raises(ValueError, match="leaves no file of VS Code .* remove the source"):
        _state(pool, _code_unit(), "20261201T120000Z", **{STATS: "{}"})


def test_verify_counts_pypi_files(tmp_path, up):
    cfg = _cfg(tmp_path, [_src()], [])
    units = _sync(cfg)
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        got = {u.name: verify_mirror(u, cfg.settings.mirror_dir, pool).total for u in units}
        assert got == {u.name: len(pool.mirror_files([u.name], kinds=(KIND_PKG,))) for u in units}
    assert sum(got.values()) > 0


def test_publish_and_bundle_name_what_never_synced(tmp_path, up):
    lab = _net("lab", tmp_path)
    code = config.VscodeSource(provider="vscode", kinds=["desktop"], platforms=["linux-x64"])
    debian = config.SourceConfig(url="http://deb.test/debian", suites=["sid"], components=["main"])
    cfg = _cfg(tmp_path, [_src(), code, debian], [lab])
    md = cfg.settings.mirror_dir
    _sync(cfg.model_copy(update={"sources": cfg.sources[:1]}))
    _record(cfg, {cfg.sources[0].identity})
    for result in (publish_network(lab, cfg, md), bundle_network(lab, cfg, md)):
        left_out = [w for w in result.warnings if "left out" in w]
        assert len(left_out) == 2 and "VS Code" in left_out[0] and debian.name in left_out[1], result.warnings
    only = lab.model_copy(update={"select": [config.NetworkSelect(source=_src().url)]})
    assert not [w for w in publish_network(only, cfg, md).warnings if "left out" in w]
    wider = cfg.model_copy(update={"sources": [_src().model_copy(update={"pythons": ["3.12", "3.13"]})]})
    assert [w for w in publish_network(lab, wider, md).warnings if "3.13" in w and "not synced yet" in w]


# ── a recorded unit is read back as the unit it was ─────────────────────────

def test_a_recorded_unit_keeps_its_identity():
    folder = dict(provider="apt-local", url="https://tools.lab/apt", folder="/d", key="k")
    sources = [config.LocalAptSource(**folder), config.LocalAptSource(**folder, structured=True),
               config.SourceConfig(url="http://a.test/debian", suites=["sid"], components=["main"]),
               config.SourceConfig(url="http://a.test/x86_64", provider="apt-flat"),
               config.SourceConfig(url="http://a.test/any", provider="apt-flat")]
    for src in sources:
        for unit in get_provider(src.provider).expand(src):
            assert config.MirrorConfig.model_validate(unit.legacy_dict()).dims == unit.dims


@pytest.mark.parametrize("structured", [False, True])
def test_a_folder_repository_is_bundled(tmp_path, structured):
    from debs import make_deb
    from test_apt_local import _sync_local
    from test_apt_local import _src as local
    make_deb(tmp_path / "debs", "tool", "1.0")
    src = local(tmp_path, structured=structured)
    unit, summary, pub = _sync_local(tmp_path, src)
    net = config.NetworkConfig(name="lab", root=pub, bundle_dir=tmp_path / "usb")
    cfg = config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[src], networks=[net])
    assert _after(cfg, [unit], [summary])[1] == []
    far = _far(tmp_path, net, bundle_network(net, cfg, tmp_path / "m").out_path)
    assert list(far.glob("tools.lab/apt/**/tool_1.0_amd64.deb"))


def test_a_file_just_added_is_in_the_pool(tmp_path, monkeypatch):
    import time

    from mmw.core import pool as pool_mod
    real = pool_mod._DeferredWriter._commit_rows
    monkeypatch.setattr(pool_mod._DeferredWriter, "_commit_rows",
                        lambda self, rows: (time.sleep(0.2), real(self, rows))[1])
    with Pool(tmp_path) as pool:
        for body, read in ((b"a", lambda cs: pool.blob_info([cs]).get(cs)), (b"b", pool.blob_file)):
            pool.add(body, sha(body), "sha256", "x", 1)
            assert read(sha(body)) is not None


def test_a_yanked_source_only_pin_resolves():
    from pypi_fakes import FakeUniverse, dist
    from test_pypi_requirements import UNIVERSAL, BuildRequires, compiler, names, ok, run
    u = FakeUniverse(dist("a", "1.0", kind="sdist", yanked="bad"), dist("tools", "1"))
    r = run(u, compiler({("app",): ok(("a", "1.0")), ("tools",): ok(("tools", "1"))}),
            build_fn=lambda f: BuildRequires(["tools"]))
    assert not r.failed and names(r.keep, UNIVERSAL) == ["a-1.0.tar.gz", "tools-1-py3-none-any.whl"]


# ── a part with files missing never spoils a point that can be served ───────

BASE, REPO = "ex.org/debian", "debian"


def _day(n, arches=("amd64", "arm64")):
    """One day's Release over both architectures; the rows of those in `arches`."""
    repo = Repo(BASE)
    listed = []
    for arch in ("amd64", "arm64"):
        deb = repo.deb(f"pool/t_{n}_{arch}.deb")
        text = f"Package: t\nVersion: {n}\nArchitecture: {arch}\nFilename: {deb}\n\n".encode()
        name = f"main/binary-{arch}/Packages"
        repo.put(f"dists/noble/{name}", text)
        listed.append(f" {sha(text)} {len(text)} {name}\n")
    repo.put("dists/noble/Release", (f"Suite: noble\nCodename: noble\nDate: {n:02d} Nov 2026 00:00:00 UTC\n"
                                     "SHA256:\n" + "".join(listed)).encode())
    gone = {a for a in ("amd64", "arm64") if a not in arches}
    repo.rows = {p: cs for p, cs in repo.rows.items() if not any(a in p for a in gone)}
    return repo


def _bring(root, tmp_path, network, n, arches, lost=(), created=None):
    """Apply `network`'s bundle of day `n`; files whose path has a word of `lost` aren't in it."""
    repo = _day(n, arches)
    stamp = created or f"202611{n:02d}T060000Z"
    pts = [(d, stamp, None) for d in split_tracks(repo.rows, [BASE], repo.read, stamp)]
    here = {cs: repo.blobs[cs] for p, cs in repo.rows.items() if not any(w in p for w in lost)}
    path = write_format3(tmp_path / f"{network}-{stamp}.tar", network, {REPO: ("Debian", [BASE], pts)}, here,
                         created=stamp, selection=True)
    return apply_to_set(open_set([str(root)]), path, place={"*": str(root)}, say=lambda *a: None)


@pytest.fixture
def far(tmp_path):
    root = tmp_path / "srv"
    init_root(root, name="main", set_id="s1", network="oak")
    return root


def _debs(root):
    return sorted(p.name for p in (root / BASE / "pool").rglob("*.deb"))


def _marks(root):
    return [(p.date[6:8], mark) for _t, rows in ops.history(root / ".mmw/site", REPO) for p, *_x, mark in rows]


def test_another_networks_incomplete_part_waits_beside_the_point_served(far, tmp_path):
    _bring(far, tmp_path, "oak", 1, ["amd64"])
    _bring(far, tmp_path, "oak", 3, ["amd64"])
    r = _bring(far, tmp_path, "elm", 3, ["arm64"], lost=["t_3_arm64"])
    assert _debs(far) == ["t_3_amd64.deb"]                       # was: back to day 1
    assert any("1 file(s) missing — waiting beside" in line and "mmw bundle -n elm" in line for line in r.lines)
    assert sorted(_marks(far)) == [("01", "previous"), ("03", "incomplete"), ("03", "serving")]
    home = far / ".mmw/site"
    ops.serve(home, REPO, "2026-11-01")
    ops.serve(home, REPO, "2026-11-03")                          # the day names the point, not what waits
    assert _debs(far) == ["t_3_amd64.deb"]
    ops.forward(home, REPO)
    assert ops.verify(home) == []
    # Its files come, by whichever bundle: it joins, and that day has both.
    r = _bring(far, tmp_path, "elm", 3, ["arm64"], created="20261104T060000Z")
    assert _debs(far) == ["t_3_amd64.deb", "t_3_arm64.deb"]
    assert _marks(far) == [("03", "serving"), ("01", "previous")]


def test_what_waits_joins_when_another_bundle_brings_its_files(far, tmp_path):
    _bring(far, tmp_path, "oak", 3, ["amd64"])
    _bring(far, tmp_path, "elm", 3, ["arm64"], lost=["t_3_arm64"])
    repo = _day(3)                                               # the missing deb, as part of another day's point
    late = _day(5)
    late.put("pool/t_3_arm64.deb", repo.blobs[repo.rows[f"{BASE}/pool/t_3_arm64.deb"]])
    stamp = "20261105T060000Z"
    pts = [(d, stamp, None) for d in split_tracks(late.rows, [BASE], late.read, stamp)]
    path = write_format3(tmp_path / "late.tar", "elm", {REPO: ("Debian", [BASE], pts)}, late.blobs, created=stamp,
                         selection=True)
    apply_to_set(open_set([str(far)]), path, place={"*": str(far)}, say=lambda *a: None)
    with SiteDB(far / ".mmw/site") as db:
        (t,) = [t for t in db.tracks(REPO) if t.name]
        assert not [p for p in db.points(t.id) if p.waiting]
        day3 = next(p for p in db.points(t.id) if p.date.startswith("20261103"))
        assert any("arm64.deb" in p for p in db.point_files(day3.id))
        assert db.brought(t.id, "elm") in {p.ident for p in db.points(t.id)}


def test_a_day_stored_incomplete_is_served_once_a_whole_part_of_it_comes(far, tmp_path):
    """One network: a bundle is lost, then the selection is narrowed and sent whole."""
    both = ["amd64", "arm64"]
    _bring(far, tmp_path, "oak", 1, both)
    _bring(far, tmp_path, "oak", 3, both, lost=["t_3_arm64"])
    assert _debs(far) == ["t_1_amd64.deb", "t_1_arm64.deb"]
    _bring(far, tmp_path, "oak", 3, ["amd64"], created="20261104T060000Z")
    assert _debs(far) == ["t_3_amd64.deb"]                       # was: still day 1, asking for the same bundle
    _bring(far, tmp_path, "elm", 3, ["arm64"], created="20261105T060000Z")
    assert _debs(far) == ["t_3_amd64.deb", "t_3_arm64.deb"] and ("03", "incomplete") not in _marks(far)


def test_a_deleted_day_comes_back_with_the_files_it_is_brought(far, tmp_path):
    home = far / ".mmw/site"
    _bring(far, tmp_path, "oak", 1, ["amd64"])
    _bring(far, tmp_path, "elm", 1, ["arm64"])
    _bring(far, tmp_path, "oak", 2, ["amd64"])
    _bring(far, tmp_path, "oak", 3, ["amd64"])
    ops.delete_point(home, REPO, "2026-11-01", force=True)
    _bring(far, tmp_path, "oak", 1, ["amd64"], created="20261104T060000Z")
    assert ("01", "incomplete") not in _marks(far)
    ops.serve(home, REPO, "2026-11-01")
    assert _debs(far) == ["t_1_amd64.deb"]


def test_what_waits_goes_with_its_point_and_takes_no_place_of_another(far, tmp_path):
    home = far / ".mmw/site"
    for n in (1, 2, 3):
        _bring(far, tmp_path, "oak", n, ["amd64"])
    _bring(far, tmp_path, "oak", 1, ["amd64", "arm64"], lost=["t_1_arm64"], created="20261104T060000Z")
    _bring(far, tmp_path, "oak", 3, ["amd64", "arm64"], lost=["t_3_arm64"], created="20261105T060000Z")
    ops.keep_here(home, 2)
    assert [i.date for i in ops.clean_plan_here(home)] == ["2026-11-01", "2026-11-01"]
    ops.clean(home)
    assert _marks(far).count(("03", "incomplete")) == 1 and ("02", "previous") in _marks(far)


def test_merging_two_repositories_doesnt_spoil_the_newer_ones_point(tmp_path):
    """A complete point meets the same Release with files missing: kept apart there too."""
    with SiteDB(tmp_path) as db:
        t = db.ensure_track("R", "h/dists/noble", {"Suite": "noble"})
        here = {"a", "b"}
        whole = PointDraft("h/dists/noble", "release:r", "20261101T000000Z", {}, {"h/dists/noble/Release": "a"})
        pid, _ = db.import_point(t, whole, {}, "s", None, available=here.__contains__)
        part = PointDraft(whole.track, whole.ident, whole.date, {}, {**whole.files, "h/x": "b", "h/y": "gone"})
        beside, status = db.import_point(t, part, {}, "s", None, available=here.__contains__)
        assert status == "new" and beside != pid and db.point_files(pid) == whole.files
        assert db.point(beside).ident == waiting_ident("release:r") and db.point(beside).waiting
        here.add("gone")
        assert db.join_waiting(t, here.__contains__) == 1
        assert [p.id for p in db.points(t)] == [pid] and db.point_files(pid) == part.files


def test_of_two_points_of_one_moment_the_date_names_the_later_one(tmp_path):
    from mmw.site.versionref import as_of_points
    with SiteDB(tmp_path) as db:
        t = db.ensure_track("pypi", "", {})
        ids = [db.import_point(t, PointDraft("", f"content:{x}", "20261101T000000Z", {}, {"h/x": x}), {}, "s", None)[0]
               for x in ("ff", "00")]
        assert as_of_points(db.points(t), "2026-11-01").id == ids[1] == db.points(t)[0].id


# ── a suite's source files are its own, however its index is written ────────

SOURCES = f"{BASE}/dists/sid/main/source/Sources"
DSC = f"{BASE}/pool/main/t/tool/tool_%d.dsc"


def _with_source(n):
    """A suite as Debian writes it: `Directory:` after the file lists."""
    repo = Repo(BASE)
    dsc = f"dsc {n}".encode()
    repo.put(f"pool/main/t/tool/tool_{n}.dsc", dsc)
    index = (f"Package: tool\nVersion: {n}\nFiles:\n 0123 5 tool_{n}.dsc\nChecksums-Sha256:\n {sha(dsc)} 5 tool_{n}.dsc\n"
             "Directory: pool/main/t/tool\nPriority: optional\n\n").encode()
    repo.put("dists/sid/main/source/Sources", index)
    repo.put("dists/sid/Release", (f"Suite: sid\nCodename: sid\nDate: {n:02d} Nov 2026 00:00:00 UTC\nSHA256:\n"
                                   f" {sha(index)} {len(index)} main/source/Sources\n").encode())
    return repo


def _old_split(repo, stamp):
    """As mmw up to 1.5.14 split it: the source files belong to no suite."""
    from dataclasses import replace
    (d,) = split_tracks(repo.rows, [BASE], repo.read, stamp)
    loose = {p: cs for p, cs in d.files.items() if p.endswith(".dsc")}
    from mmw.site.tracks import content_ident
    return [replace(d, files={p: cs for p, cs in d.files.items() if p not in loose}),
            PointDraft("", content_ident(loose), stamp, {}, loose)]


def test_debians_source_files_belong_to_their_suite():
    repo = _with_source(1)
    (d,) = split_tracks(repo.rows, [BASE], repo.read, "s")
    assert d.track == f"{BASE}/dists/sid" and DSC % 1 in d.files


def _source_bundle(tmp_path, n, drafts, blobs):
    stamp = f"202611{n:02d}T060000Z"
    return write_format3(tmp_path / f"{n}.tar", "oak", {REPO: ("Debian", [BASE], [(d, stamp, None) for d in drafts])},
                         blobs, created=stamp, selection=True)


@pytest.mark.parametrize("applied_by", ["old", "new"])
def test_going_back_a_day_brings_that_days_sources(far, tmp_path, monkeypatch, applied_by):
    """Bundles an older mmw made: the far side ties them as they come; what an
    older far side stored is tied when it is next opened."""
    from mmw.site import timeline
    home = far / ".mmw/site"
    with monkeypatch.context() as m:
        if applied_by == "old":
            m.setattr(timeline, "_with_sources", lambda _s, points: list(points))
        for n in (1, 2):
            repo = _with_source(n)
            path = _source_bundle(tmp_path, n, _old_split(repo, f"202611{n:02d}T060000Z"), repo.blobs)
            apply_to_set(open_set([str(far)]), path, place={"*": str(far)}, say=lambda *a: None)
    if applied_by == "old":
        with SiteDB(home) as db:
            db.delete_meta(timeline.SOURCES_TIED)
    ops.serve(home, REPO, "2026-11-01", track="sid")
    assert (far / (DSC % 1)).exists()
    assert ops.verify(home) == [] and ops.verify_points(home) == []


def test_the_connected_side_ties_what_it_recorded_and_sends_nothing_again(tmp_path):
    from mmw.core.legacy_points import SOURCES as STEP
    from mmw.core.repository_points import record_repository as record
    src = config.SourceConfig(url=f"http://{BASE}", suites=["sid"], components=["main"], arches=["amd64"],
                              include_sources=True)
    lab = _net("lab", tmp_path)
    cfg = _cfg(tmp_path, [src], [lab])
    md = cfg.settings.mirror_dir
    (unit,) = cfg.mirrors

    def refs(pool, repo):
        for p, cs in repo.rows.items():
            pool.add(repo.blobs[cs], cs, "sha256", p.rsplit("/", 1)[-1], len(repo.blobs[cs]))
        pool.reconcile_refs(unit.name, [(cs, p[len(BASE) + 1:], KIND_PKG if "/pool/" in p else KIND_META)
                                        for p, cs in repo.rows.items()], source=unit.source)
        pool.record_mirror(unit)
    from mmw.core import point_check
    from mmw.site import tracks
    real = tracks._referenced

    def days(old):
        for n in (1, 2) if old else (2,):
            with Pool(md) as pool, pytest.MonkeyPatch.context() as m:
                for module in (tracks, point_check) if old else ():
                    m.setattr(module, "_referenced", lambda lines, stem, base: set() if stem == "Sources"
                              else real(lines, stem, base))
                refs(pool, _with_source(n))
                recorded = record(pool, src.identity, [unit], md, f"202611{n:02d}T060000Z")
                set_current_repository_points(pool, src.identity, recorded)
            yield {d.track: (pid, new) for pid, new, d in recorded}
    first, second = days(old=True)
    assert set(first) == {"", f"{BASE}/dists/sid"}
    bundle_network(lab, cfg, md)
    with Pool(md) as pool:
        assert DSC % 1 not in pool.point_files(first[f"{BASE}/dists/sid"][0])
        pool._conn.execute("DELETE FROM history_upgrades WHERE name = ?", (STEP,))
        pool._conn.commit()
    with Pool(md) as pool:                                       # opened by this mmw: tied
        for n, was in ((1, first), (2, second)):
            assert DSC % n in pool.point_files(was[f"{BASE}/dists/sid"][0])
    (again,) = days(old=False)
    assert again == {f"{BASE}/dists/sid": (second[f"{BASE}/dists/sid"][0], False)}      # the same point
    out = bundle_network(lab, cfg, md)                           # says only that the loose files are the suite's now
    with tarfile.open(out.out_path) as tar:
        assert not [m for m in tar.getnames() if m.startswith("blobs/")
                    and tar.extractfile(m).read().startswith(b"dsc")]
    publish_network(lab, cfg, md)
    assert (lab.root / (DSC % 2)).exists()
