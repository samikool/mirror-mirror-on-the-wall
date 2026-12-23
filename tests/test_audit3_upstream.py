"""Audit round 3, group D: PyPI and VS Code — what upstream says, half says, or no longer has."""
import asyncio
import concurrent.futures
import hashlib
import io
import json
import zipfile
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from mmw.core import config, downloader
from mmw.core.points import record_points_after_sync
from mmw.core.pool import Pool
from mmw.core.repository_points import current_repository_points
from mmw.core.resolve import resolve_sources
from mmw.core.sync_engine import sync_mirror
from mmw.providers.base import ResolveContext
from mmw.providers.pypi import index
from mmw.providers.pypi.closure import keep_closure
from mmw.providers.pypi.requirements import resolve_requirements
from mmw.providers.pypi.targets import Floors, Target, requires_python_ok
from pypi_fakes import FakePyPI, FakeUniverse, dist, file_entry, metadata_text

PLAT = "cp312-cp312-manylinux_2_17_x86_64"
T = Target("3.12", "linux-glibc", "amd64")


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _day(cfg):
    """One sync as `mmw sync` runs it. `.said`: notes, `.errors`: what makes it exit 1, `.points`: recorded."""
    md = cfg.settings.mirror_dir
    units, notes, errors = resolve_sources(cfg.sources, context=ResolveContext.from_config(cfg))
    summaries = []

    async def go():
        with Pool(md) as pool, concurrent.futures.ThreadPoolExecutor(4) as ex:
            for u in units:
                summaries.append(await sync_mirror(u, pool=pool, mirror_dir=md, max_connections=4, executor=ex))
    asyncio.run(go())
    lines, failed = [], []
    record_points_after_sync(cfg, md, {u.source for u in units}, say=lines.append, outcomes=summaries,
                             attempted=units, failed=failed)
    with Pool(md, read_only=True) as pool:
        files = {p for pid in current_repository_points(pool, cfg.sources[0].provider)
                 for p in pool.point_files(pid)}
        held = {u.name: {p for p, *_ in pool.mirror_files([u.name])} for u in units}
    warned = [w for s in summaries for w in s.warnings]
    return SimpleNamespace(said="\n".join([*notes, *warned]), errors=errors, ok=all(s.ok for s in summaries),
                           whole=not failed, files={p.rsplit("/", 1)[1] for p in files if not p.endswith(".metadata")},
                           paths=files, held=held, units=units,
                           why=[e for s in summaries for e in s.errors + s.metadata_errors])


# ── PyPI ────────────────────────────────────────────────────────────────────

def _wheel(name, version, *, requires=(), tag="py3-none-any", **kw):
    meta = metadata_text(name, version, requires=requires)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{name}-{version}.dist-info/METADATA", meta)
    return file_entry(f"{name}-{version}-{tag}.whl", metadata=meta, body=buf.getvalue(), **kw)


@pytest.fixture
def pypi(monkeypatch):
    fake = FakePyPI()
    monkeypatch.setattr(index, "_client", fake.client)
    monkeypatch.setattr(downloader, "_thread_client", fake.client)
    fake.add("plat", [_wheel("plat", "1.0", tag=PLAT)])
    return fake


def _put(fake, name, *files):
    fake.add(name, list(files), serial=max((p["serial"] for p in fake.projects.values()), default=0) + 1)


def _pypi_cfg(tmp_path, **kw):
    src = config.PypiSource(provider="pypi", pythons=["3.12"], platforms=["linux-glibc"], arches=["amd64"],
                            **(kw or {"all": True}))
    return config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[src],
                         networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub", nginx=False)])


def _path(entry):
    return urlsplit(entry["url"]).path


@pytest.mark.parametrize("status", [404, 410])
def test_a_file_pypi_lists_but_doesnt_have_is_left_out_the_second_time(tmp_path, pypi, status):
    old, new = _wheel("a", "1.0"), _wheel("a", "2.0")
    _put(pypi, "a", old)
    cfg = _pypi_cfg(tmp_path)
    assert _day(cfg).whole
    _put(pypi, "a", old, new)
    pypi.answer[_path(new)] = (status, b"")
    day = _day(cfg)
    assert not day.ok and not day.whole and "a-2.0-py3-none-any.whl" not in day.files      # it may be back in a minute
    _put(pypi, "b", _wheel("b", "1.0"))
    for _ in range(2):                                          # and it stays left out, not every other time
        day = _day(cfg)
        assert day.ok and day.whole and not day.errors
        assert {"a-1.0-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files
        assert "a-2.0-py3-none-any.whl" not in day.files
        assert "⚠" in day.said and "a-2.0-py3-none-any.whl" in day.said
    pypi.answer.clear()
    day = _day(cfg)
    assert day.whole and "a-2.0-py3-none-any.whl" in day.files and "⚠" not in day.said


def test_a_file_that_merely_failed_goes_on_holding_the_point_back(tmp_path, pypi):
    _put(pypi, "a", _wheel("a", "1.0"))
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    new = _wheel("a", "2.0")
    _put(pypi, "a", _wheel("a", "1.0"), new)
    pypi.answer[_path(new)] = (503, b"")
    for _ in range(3):
        day = _day(cfg)
        assert not day.whole and "a-2.0-py3-none-any.whl" not in day.files


def test_a_file_server_that_has_nothing_is_broken_not_believed(tmp_path, pypi, monkeypatch):
    from mmw.providers import absent
    monkeypatch.setattr(absent, "LIMIT", 2)
    _put(pypi, "a", _wheel("a", "1.0"))
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    for n in "bcd":
        new = _wheel(n, "1.0")
        _put(pypi, n, new)
        pypi.answer[_path(new)] = (404, b"")
    for _ in range(3):
        assert not _day(cfg).whole


def test_a_file_that_never_came_is_forgotten_once_pypi_deletes_it(tmp_path, pypi):
    a1, a2, a3 = (_wheel("a", v) for v in ("1.0", "2.0", "3.0"))
    _put(pypi, "a", a1)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    _put(pypi, "a", a1, a2)
    pypi.answer[_path(a2)] = (503, b"")
    assert not _day(cfg).whole
    _put(pypi, "a", a1, a3)                                                 # 2.0 is deleted, 3.0 released
    pypi.answer[_path(a2)] = (404, b"")
    day = _day(cfg)
    assert day.ok and day.whole and {"a-1.0-py3-none-any.whl", "a-3.0-py3-none-any.whl"} <= day.files
    assert "a==2.0" in day.said


def test_a_list_falls_back_to_a_release_whose_file_exists():
    """uv picks lib 2.0, whose only file is gone: resolved again without it."""
    files = {f.version: f for f, _ in (dist("lib", "1.0"), dist("lib", "2.0"))}
    asked = []

    def compile_fn(lines, target, exclude=()):
        asked.append(set(exclude))
        return SimpleNamespace(error=None, pins=[("lib", "1.0" if ("lib", "2.0") in exclude else "2.0")])
    universe = SimpleNamespace(files=lambda name: [files["1.0"]], lacks=lambda n, v: v == "2.0")
    r = resolve_requirements(["lib"], [T], Floors(), sdists=False, universe=universe, compile_fn=compile_fn,
                             build_fn=None)
    assert not r.failed and [f.version for f in r.keep.files["universal"].values()] == ["1.0"]
    assert asked == [set(), {("lib", "2.0")}]


def test_a_real_list_falls_back_too(tmp_path, up):
    cfg = _pypi_cfg(tmp_path, requirements=["pysocks"])
    assert _day(cfg).whole
    new = _wheel("pysocks", "9.0.0")
    up.projects["pysocks"]["files"].append(new)
    up.projects["pysocks"]["serial"] += 1
    up.answer[_path(new)] = (404, b"")
    assert not _day(cfg).whole
    day = _day(cfg)
    assert day.whole and not day.errors and "pysocks-9.0.0-py3-none-any.whl" not in day.files
    assert any(f.lower().startswith("pysocks-1") for f in day.files)


def test_requires_python_is_asked_of_every_patch():
    t39 = Target("3.9", "linux-glibc", "amd64")
    assert requires_python_ok(">=3.8,!=3.9.0,!=3.9.1", t39) and requires_python_ok(">=3.9.2", t39)
    assert requires_python_ok("<3.9.1", t39) and requires_python_ok("==3.9.7", t39)
    assert not requires_python_ok(">=3.10", t39) and not requires_python_ok("<3.9", t39)


def test_dependencies_of_early_and_late_patches_both_come():
    u = FakeUniverse(dist("a", "1.0", requires=['old<2; python_full_version < "3.12.3"',
                                                'new<2; python_full_version >= "3.12.4"',
                                                'never<2; python_full_version >= "3.13"']),
                     *(dist(n, v) for n in ("old", "new", "never") for v in ("1.0", "2.0")))
    keep, _ = keep_closure(u, [T], Floors(), sdists=False)
    assert {(f.project, f.version) for f in keep.files["universal"].values()} == {
        ("a", "1.0"), ("old", "1.0"), ("old", "2.0"), ("new", "1.0"), ("new", "2.0"), ("never", "2.0")}


def test_a_list_is_resolved_for_the_first_and_the_last_patch(tmp_path, up):
    """uv takes 3.12 for 3.12.0: a release that needs 3.12.3 was never found."""
    from mmw.providers.pypi import uv as uvmod
    up.add("late", [_wheel("late", "1.0"), _wheel("late", "2.0", requires_python=">=3.12.3")])
    up.add("only", [_wheel("only", "1.0", requires_python=">=3.12.3")])

    def pins(*lines):
        got = uvmod.compile_for(list(lines), T, Floors(), index_url=uvmod.INDEX_URL, cache_dir=tmp_path / "uv")
        return got.error, sorted(got.pins)
    assert pins("late") == (None, [("late", "1.0"), ("late", "2.0")])
    assert pins("only") == (None, [("only", "1.0")])
    assert pins("nothere")[0]


def test_a_stale_page_is_read_again_next_time(tmp_path, pypi):
    a1, a2 = _wheel("a", "1.0"), _wheel("a", "2.0")
    _put(pypi, "a", a1)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    stale = pypi.client().get("https://pypi.org/simple/a/").content
    _put(pypi, "a", a1, a2)
    pypi.answer["/simple/a/"] = (200, stale)                # the listing has moved on, the cache's page hasn't
    day = _day(cfg)
    assert "⚠" in day.said and " a" in day.said
    pypi.answer.clear()
    assert "a-2.0-py3-none-any.whl" in _day(cfg).files
    asked = len(pypi.requests)
    _day(cfg)
    assert not [r for r in pypi.requests[asked:] if urlsplit(str(r.url)).path == "/simple/a/"]


def test_a_404_for_a_listed_project_is_believed_the_second_time(tmp_path, pypi):
    a1, a2 = _wheel("a", "1.0"), _wheel("a", "2.0")
    _put(pypi, "a", a1)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    _put(pypi, "a", a1, a2)
    pypi.status["a"] = 404
    day = _day(cfg)
    assert day.errors and "a-1.0-py3-none-any.whl" in day.files
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        assert not _yanked(pool, day)
    day = _day(cfg)                                         # PyPI means it (a project held back for malware)
    assert not day.errors and "⚠" in day.said
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        assert _yanked(pool, day) == {"a-1.0-py3-none-any.whl": "removed from PyPI"}
    pypi.status.clear()
    assert "a-2.0-py3-none-any.whl" in _day(cfg).files      # still asked for, so it comes back by itself


def _yanked(pool, day):
    from mmw.providers.pypi import records
    unit = next(u for u in day.units if not u.dims)
    recs = records.load(pool.resolve(unit.name, records.RECORDS_PATH).read_bytes())
    return {r.filename: r.yanked for r in recs.values() if r.yanked}


def test_a_page_that_cant_be_read_fails_the_sync(tmp_path, pypi):
    _put(pypi, "a", _wheel("a", "1.0"))
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    _put(pypi, "a", _wheel("a", "1.0"), _wheel("a", "2.0"))
    pypi.status["a"] = 500
    day = _day(cfg)
    assert any("project page" in e for e in day.errors) and "a-1.0-py3-none-any.whl" in day.files


def _needs_b(pypi, tmp_path):
    """a 1.0 needs b<2; then a 1.1, which needs it too, comes out."""
    _put(pypi, "b", _wheel("b", "1.0"), _wheel("b", "2.0"))
    a1, a2 = _wheel("a", "1.0", requires=["b<2"]), _wheel("a", "1.1", requires=["b<2"])
    _put(pypi, "a", a1)
    cfg = _pypi_cfg(tmp_path)
    cfg.networks[0].retention = "current"
    assert "b-1.0-py3-none-any.whl" in _day(cfg).files
    _put(pypi, "a", a1, a2)
    return cfg, a2


def test_metadata_pypi_doesnt_have_is_read_from_the_wheel(tmp_path, pypi):
    cfg, a2 = _needs_b(pypi, tmp_path)
    pypi.answer[_path(a2) + ".metadata"] = (404, b"")
    day = _day(cfg)
    assert not day.errors and {"a-1.1-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files


def test_a_release_whose_metadata_cant_be_read_waits(tmp_path, pypi):
    cfg, a2 = _needs_b(pypi, tmp_path)
    pypi.answer[_path(a2) + ".metadata"] = (500, b"")
    day = _day(cfg)
    assert any("a==1.1" in e for e in day.errors)
    assert day.whole and {"a-1.0-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files
    assert "a-1.1-py3-none-any.whl" not in day.files
    pypi.answer.clear()
    assert "a-1.1-py3-none-any.whl" in _day(cfg).files


# ── VS Code ─────────────────────────────────────────────────────────────────

S = "Microsoft.VisualStudio.Services."
VSIX, MANIFEST = S + "VSIXPackage", "Microsoft.VisualStudio.Code.Manifest"


def _vsix(text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("extension/package.json", text * 50)
    return buf.getvalue()


class Market:
    """The Marketplace, its CDN and the update API."""

    def __init__(self):
        self.exts, self.builds, self.body, self.answer, self.queries = {}, {}, {}, {}, []

    def ext(self, ident, *versions):
        self.exts[ident] = list(versions)

    def version(self, ident, v, platform=None, *, pre=False, deps=(), stated=True, assets=()):
        pub, name = ident.split(".")
        at = f"https://{pub}.gallerycdn.vsassets.io/extensions/{pub}/{name}/{v}/{platform or 'u'}"
        self.body[f"{at}/{VSIX}"] = package = _vsix(f"{ident} {v} {platform}")
        self.body[f"{at}/{MANIFEST}"] = json.dumps({"name": name, "version": v}).encode()
        for asset in assets:
            self.body[f"{at}/{asset}"] = f"{asset} of {v}".encode()
        props = {"Microsoft.VisualStudio.Code.ExtensionDependencies": ",".join(deps)}
        props |= {"Microsoft.VisualStudio.Code.PreRelease": "true"} if pre else {}
        props |= {S + "VsixSha256": hashlib.sha256(package).hexdigest()} if stated else {}
        return {"version": v, "assetUri": at, "properties": [{"key": k, "value": x} for k, x in props.items()],
                "files": [{"assetType": t, "source": f"{at}/{t}"} for t in (VSIX, MANIFEST, *assets)],
                **({"targetPlatform": platform} if platform else {})}

    def build(self, ident, n):
        commit = str(n) * 40
        url = f"https://vscode.download.prss.microsoft.com/download/stable/{commit}/{ident}.tar.gz"
        self.body[url] = f"{ident} {n}".encode()
        self.builds[ident] = {"url": url, "version": commit, "productVersion": f"1.{n}", "timestamp": n,
                              "sha256hash": hashlib.sha256(self.body[url]).hexdigest()}
        return url

    def __call__(self, request):
        url = str(request.url)
        if url in self.answer:
            status, body = self.answer[url]
            return httpx.Response(status, content=body)
        if request.url.path.endswith("/extensionquery"):
            asked = json.loads(request.content)
            self.queries.append(asked)
            names = [c["value"].lower() for c in asked["filters"][0]["criteria"] if c["filterType"] == 7]
            found = []
            for ident in names:
                versions, seen = [], set()
                for v in self.exts.get(ident, []):              # listed newest first
                    if asked["flags"] == 403 or v.get("targetPlatform") not in seen:
                        versions.append(v)
                    seen.add(v.get("targetPlatform"))
                if versions:
                    pub, name = ident.split(".")
                    found.append({"publisher": {"publisherName": pub}, "extensionName": name, "versions": versions})
            return httpx.Response(200, json={"results": [{"extensions": found}]})
        if request.url.host == "update.code.visualstudio.com":
            build = self.builds.get(request.url.path.split("/")[3])
            return httpx.Response(200, json=build) if build else httpx.Response(404)
        if request.url.host == "main.vscode-cdn.net":
            return httpx.Response(200, json={"malicious": []})
        return httpx.Response(200, content=self.body[url]) if url in self.body else httpx.Response(404)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True)


@pytest.fixture
def market(monkeypatch):
    from mmw.providers.vscode import marketplace, provider
    fake = Market()
    monkeypatch.setattr(provider, "_client", fake.client)
    monkeypatch.setattr(downloader, "_thread_client", fake.client)
    monkeypatch.setattr(marketplace, "BACKOFF", 0.0)
    return fake


def _code_cfg(tmp_path, *kinds, platforms=("linux-x64",), **sel):
    src = config.VscodeSource(provider="vscode", kinds=list(kinds), platforms=list(platforms), qualities=["stable"],
                              extensions=config.ExtensionSelection(**sel))
    return config.Config(settings=config.Settings(mirror_dir=tmp_path / "m"), sources=[src],
                         networks=[config.NetworkConfig(name="lab", root=tmp_path / "pub", nginx=False)])


def _served(cfg):
    """({id: {(version, platform)}}, {identity: (latest, [builds])}) as the gallery would answer."""
    from mmw.core.resolve import network_mirrors
    from mmw.providers.vscode import publish
    md = cfg.settings.mirror_dir
    units = network_mirrors(cfg.networks[0], cfg, md)
    with Pool(md, read_only=True) as pool:
        exts = {f"{e['publisher']['publisherName']}.{e['extensionName']}":
                {(v["version"], v.get("targetPlatform")) for v in e["versions"]} for e in publish.catalog(pool, units)}
        return exts, {i: (q["stable"]["latest"][0], sorted(c[0] for c in q["stable"]["builds"]))
                      for i, q in publish.updates(pool, units).items()}


SERVER, CLI = "server-linux-x64", "cli-alpine-x64"


def test_a_server_build_that_isnt_there_doesnt_stop_the_next_ones(tmp_path, market):
    cfg = _code_cfg(tmp_path, "server")

    def commit(n):
        market.build(CLI, n)
        return market.build(SERVER, n)
    commit(1)
    assert _day(cfg).whole
    market.answer[commit(2)] = (404, b"")
    assert not _day(cfg).whole                                  # it may be back in a minute
    day = _day(cfg)                                             # it isn't: the one before stays the latest
    assert day.whole and "⚠" not in "".join(day.why) and SERVER in day.said
    assert _served(cfg)[1] == {SERVER: ("1", ["1"]), CLI: ("2", ["1", "2"])}
    commit(3)
    assert _day(cfg).whole and _served(cfg)[1][SERVER] == ("3", ["1", "3"])


def test_a_build_never_held_isnt_kept_as_a_previous_one(tmp_path, market):
    cfg = _code_cfg(tmp_path, "server")
    market.build(CLI, 1), market.build(SERVER, 1)
    _day(cfg)
    market.answer[market.build(SERVER, 2)] = (503, b"")
    assert not _day(cfg).whole
    market.build(SERVER, 3)
    assert _day(cfg).whole and _served(cfg)[1][SERVER] == ("3", ["1", "3"])


def test_an_extension_whose_package_isnt_there_falls_back(tmp_path, market):
    a1 = market.version("p.a", "1.0.0", deps=["p.old"])
    market.ext("p.old", market.version("p.old", "1.0.0"))
    market.ext("p.a", a1)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"])
    assert _day(cfg).whole
    a2 = market.version("p.a", "2.0.0", assets=["Icon"])
    market.ext("p.a", a2, a1)
    market.answer[a2["files"][0]["source"]] = (404, b"")
    assert not _day(cfg).whole
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and "p.a@2.0.0" in day.said
        assert _served(cfg)[0] == {"p.a": {("1.0.0", None)}, "p.old": {("1.0.0", None)}}
    a3 = market.version("p.a", "3.0.0", assets=["Icon"])
    market.ext("p.a", a3, a2, a1)
    market.answer[a3["files"][2]["source"]] = (404, b"")        # its package is there, its icon isn't
    assert not _day(cfg).whole
    day = _day(cfg)
    assert day.whole and "Icon" in day.said and _served(cfg)[0]["p.a"] == {("3.0.0", None)}


def test_a_build_the_update_api_forgets_stays_and_is_said(tmp_path, market):
    cfg = _code_cfg(tmp_path, "server", "desktop")
    names = (SERVER, CLI, "linux-x64", "linux-deb-x64")
    for n in (1, 2):
        for ident in names:
            market.build(ident, n)
        _day(cfg)
    before = _served(cfg)[1]
    gone = {i: market.builds.pop(i) for i in (SERVER, "linux-deb-x64")}
    day = _day(cfg)
    assert day.whole and _served(cfg)[1] == before
    assert SERVER in day.said and "linux-deb-x64" in day.said and "linux-rpm-x64" not in day.said  # never had one
    market.builds.update(gone)
    assert SERVER not in _day(cfg).said and _served(cfg)[1] == before
    for ident in (SERVER, CLI):                                 # every build of the unit
        market.builds.pop(ident)
    assert _day(cfg).whole and _served(cfg)[1] == before


def test_a_pulled_build_isnt_the_latest_and_the_far_side_hears_of_it(tmp_path, market):
    from mmw.core.publisher.bundle import bundle_network
    cfg = _code_cfg(tmp_path, "server")
    lab, md = cfg.networks[0], cfg.settings.mirror_dir
    lab.bundle_dir = tmp_path / "out"
    first = [market.build(i, 1) and market.builds[i] for i in (SERVER, CLI)]
    _day(cfg)
    for i in (SERVER, CLI):
        market.build(i, 2)
    day = _day(cfg)
    assert not any(".vscode-meta/latest/" in p for files in day.held.values() for p in files)   # nothing to say
    bundle_network(lab, cfg, md)
    market.builds[SERVER], market.builds[CLI] = first
    _day(cfg)
    assert _served(cfg)[1] == {SERVER: ("1", ["1", "2"]), CLI: ("1", ["1", "2"])}
    assert not bundle_network(lab, cfg, md).errors              # no file came or went; it is news all the same
    with pytest.raises(ValueError, match="nothing to send"):
        bundle_network(lab, cfg, md)
    for i in (SERVER, CLI):
        market.build(i, 3)
    _day(cfg)
    assert _served(cfg)[1][SERVER] == ("3", ["1", "2", "3"])


def test_prereleases_come_beside_the_release(tmp_path, market):
    release, pre = market.version("p.a", "1.0.0"), market.version("p.a", "1.1.0", pre=True)
    old = market.version("p.a", "0.9.0", pre=True)
    market.ext("p.a", pre, release, old)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"], prerelease=True)
    _day(cfg)
    assert _served(cfg)[0] == {"p.a": {("1.0.0", None), ("1.1.0", None)}}
    market.ext("p.a", market.version("p.a", "2.0.0"), pre, release)         # newer than any pre-release
    _day(cfg)
    assert _served(cfg)[0] == {"p.a": {("2.0.0", None)}}


def test_dependencies_come_for_every_version_chosen(tmp_path, market):
    market.ext("p.a", market.version("p.a", "2.0.0", "win32-x64"),
               market.version("p.a", "1.0.0", "linux-x64", deps=["p.old"]))
    market.ext("p.old", market.version("p.old", "1.0.0"))
    cfg = _code_cfg(tmp_path, "extensions", platforms=("linux-x64", "win32-x64"), ids=["p.a"])
    _day(cfg)
    assert "p.old" in _served(cfg)[0]


@pytest.mark.parametrize("stated", [True, False])
@pytest.mark.parametrize("answer", [b"", b"<html>please log in</html>", "short"])
def test_a_wrong_answer_is_never_kept_as_the_extension(tmp_path, market, stated, answer):
    a = market.version("p.a", "1.0.0", stated=stated)
    market.ext("p.a", a)
    package = a["files"][0]["source"]
    market.answer[package] = (200, market.body[package][:-30] if answer == "short" else answer)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"])
    day = _day(cfg)
    assert not day.ok and not day.whole
    market.answer.clear()
    assert _day(cfg).whole
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        held = pool.resolve("vscode-extensions-universal", package.removeprefix("https://"))
        assert held.read_bytes() == market.body[package]


def test_a_manifest_that_isnt_one_is_refused_too(tmp_path, market):
    a = market.version("p.a", "1.0.0")
    market.ext("p.a", a)
    market.answer[a["files"][1]["source"]] = (200, b"<html>please log in</html>")
    assert not _day(_code_cfg(tmp_path, "extensions", ids=["p.a"])).whole


def test_a_package_an_older_mmw_stored_wrong_is_fetched_again(tmp_path, market):
    a = market.version("p.a", "1.0.0")
    market.ext("p.a", a)
    package = a["files"][0]["source"]
    with Pool(tmp_path / "m") as pool:
        junk = b"<html>please log in</html>"
        pool.add(junk, hashlib.sha256(junk).hexdigest(), "sha256", VSIX, len(junk), source_url=package)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"])
    assert _day(cfg).whole
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        held = pool.resolve("vscode-extensions-universal", package.removeprefix("https://"))
        assert held.read_bytes() == market.body[package]


def test_an_escaped_asset_is_stored_where_nginx_looks(tmp_path, market):
    from mmw.providers.vscode.provider import asset_repo_path
    a = market.version("p.a", "1.0.0", assets=["Tr%20x"])
    market.ext("p.a", a)
    day = _day(_code_cfg(tmp_path, "extensions", ids=["p.a"]))
    assert any(p.endswith("/1.0.0/u/Tr x") for p in day.paths) and not any("%20" in p for p in day.paths)
    for bad in ("a%2Fb", "%2E%2E/b", "a%5Cb", "a%00b", "a%0Ab", "a%FFb"):
        assert asset_repo_path(f"https://h.example/{bad}") is None
    assert asset_repo_path("https://h.example/a+b") == "h.example/a+b"


# ── resuming ────────────────────────────────────────────────────────────────

class Flaky:
    """The first answer breaks off after `cut` bytes; `then(request)` answers what follows."""

    def __init__(self, body, then, etag='"1"', cut=70_000):
        self.body, self.then, self.etag, self.cut, self.requests = body, then, etag, cut, []

    def __call__(self, request):
        self.requests.append(request)
        if len(self.requests) > 1:
            return self.then(request)

        def broken():
            yield self.body[:self.cut]
            raise httpx.ReadError("reset")
        return httpx.Response(200, headers={"etag": self.etag} if self.etag else {}, content=broken())


def _fetch(tmp_path, monkeypatch, flaky, known=False):
    from mmw.core.downloader import download_mirror
    from mmw.providers.base import PackageInfo
    monkeypatch.setattr(downloader, "_thread_client",
                        lambda: httpx.Client(transport=httpx.MockTransport(flaky)))
    want = PackageInfo(name="x", url="https://h.example/x", repo_path="h.example/x", filename="x", size=0,
                       checksum=hashlib.sha256(flaky.body).hexdigest() if known else "", checksum_type="sha256",
                       checksum_known=known)

    async def go():
        with Pool(tmp_path) as pool:
            summary = await download_mirror([want], [], pool, "u", 1)
            blob = pool.resolve("u", "h.example/x")
            return summary, blob.read_bytes() if blob else None
    return asyncio.run(go())


BODY = bytes(range(256)) * 400


def _rest(request, body=BODY, shift=0):
    start = int(request.headers["range"].split("=")[1].rstrip("-")) + shift
    return httpx.Response(206, headers={"content-range": f"bytes {start}-{len(body) - 1}/{len(body)}"},
                          content=body[start:])


def test_a_file_without_a_checksum_resumes_only_the_same_file(tmp_path, monkeypatch):
    f = Flaky(BODY, _rest)
    assert _fetch(tmp_path / "1", monkeypatch, f)[1] == BODY
    assert f.requests[1].headers["if-range"] == '"1"' and "range" in f.requests[1].headers
    changed = b"new" * 40_000                                   # If-Range: the whole new file, not its end
    f = Flaky(BODY, lambda r: httpx.Response(200, content=changed))
    assert _fetch(tmp_path / "2", monkeypatch, f)[1] == changed


@pytest.mark.parametrize("etag", [None, 'W/"1"'])
def test_without_an_etag_it_starts_again(tmp_path, monkeypatch, etag):
    f = Flaky(BODY, lambda r: _rest(r) if "range" in r.headers else httpx.Response(200, content=BODY), etag=etag)
    assert _fetch(tmp_path, monkeypatch, f)[1] == BODY
    assert "range" not in f.requests[1].headers


@pytest.mark.parametrize("known", [True, False])
def test_a_resume_from_another_byte_is_refused(tmp_path, monkeypatch, known):
    f = Flaky(BODY, lambda r: _rest(r, shift=-10) if "range" in r.headers else httpx.Response(200, content=BODY))
    assert _fetch(tmp_path, monkeypatch, f, known)[1] == BODY
    assert len(f.requests) == 3                                 # cut, refused, whole


def test_a_resume_that_ends_early_is_refused(tmp_path, monkeypatch):
    def early(r):
        if "range" not in r.headers:
            return httpx.Response(200, content=BODY)
        got = _rest(r)
        return httpx.Response(206, headers={"content-range": got.headers["content-range"]},
                              content=iter([got.content[:-500]]))
    f = Flaky(BODY, early)
    assert _fetch(tmp_path, monkeypatch, f)[1] == BODY


# ── the renderer, killed ────────────────────────────────────────────────────

def _shards(root, **projects):
    from mmw.providers.pypi import simple
    from mmw.providers.pypi.records import Record
    import shutil
    shutil.rmtree(root / "pypi-data", ignore_errors=True)
    recs = {}
    for name, version in projects.items():
        file = f"{name}-{version}-py3-none-any.whl"
        recs[f"f/{file}"] = Record(name, version, file, f"https://f/{file}", "0" * 64, 1, None, False, None, None)
    for rel, data in simple.point_pages(set(recs), recs).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


def _said(root):
    simple = root / "pypi.org/simple"
    return {d.name: json.loads((d / "index.json").read_text())["versions"] for d in simple.iterdir() if d.is_dir()}


def test_a_render_killed_halfway_is_undone_by_the_next(tmp_path):
    from mmw.resources import pypi_render
    old, new = {f"p{i}": "1.0" for i in range(8)}, {f"p{i}": "2.0" for i in range(12)}
    _shards(tmp_path, **old)
    pypi_render.render(tmp_path)
    _shards(tmp_path, **new)
    batches = []

    def killed(pages):
        batches.append(1)
        if len(batches) == 5:
            raise KeyboardInterrupt
        return pypi_render.write_pages(pages)
    with pytest.raises(KeyboardInterrupt):
        pypi_render.render(tmp_path, write_pages=killed)
    assert _said(tmp_path) != {n: [v] for n, v in old.items()}
    assert pypi_render.unfinished(tmp_path)
    _shards(tmp_path, **old)                                    # back to the point before
    pypi_render.render(tmp_path)
    assert _said(tmp_path) == {n: [v] for n, v in old.items()}
    assert not pypi_render.unfinished(tmp_path)


def test_verify_says_pages_a_kill_left_and_repair_makes_them(tmp_path):
    from bandersnatch_tree import make_tree
    from mmw.providers.pypi.bandersnatch import find_bandersnatch
    from mmw.site import ops
    from mmw.site.home import init_root
    from mmw.site.provider_tree import adopt_provider_tree
    root = tmp_path / "srv"
    home = init_root(root, name="main", set_id="s1", network="lab")
    adopt_provider_tree(home, find_bandersnatch(make_tree(tmp_path / "bs", {
        "Demo": [("demo-1.0-py3-none-any.whl", b"w")]})))
    assert ops.verify(home) == []
    page = root / "pypi.org/simple/demo/index.html"
    right = page.read_bytes()
    state = root / "pypi.org/.mmw-rendered/shards.json"
    state.write_text(json.dumps({k: ["", v[1]] for k, v in json.loads(state.read_text()).items()}))
    page.write_bytes(b"half")
    assert any("pypi.org" in p for p in ops.verify(home))
    assert ops.repair(home) and page.read_bytes() == right and ops.verify(home) == []


# ── adopting ────────────────────────────────────────────────────────────────

@pytest.fixture
def site_(tmp_path):
    from mmw.site.home import init_root
    root = tmp_path / "srv"
    return init_root(root, name="main", set_id="s1", network="lab"), root


def test_a_missing_file_costs_an_adopted_pypi_mirror_only_itself(site_, tmp_path):
    from bandersnatch_tree import make_tree, package_path
    from mmw.providers.pypi.bandersnatch import find_bandersnatch
    from mmw.site import ops
    from mmw.site.provider_tree import adopt_provider_tree
    home, root = site_
    lost = b"lost"
    bs = make_tree(tmp_path / "bs", {"demo": [("demo-1.0-py3-none-any.whl", b"1"), ("demo-2.0-py3-none-any.whl", lost)],
                                     "gone": [("gone-1.0-py3-none-any.whl", b"gone")]})
    for name, data in (("demo-2.0-py3-none-any.whl", lost), ("gone-1.0-py3-none-any.whl", b"gone")):
        (bs / "web/packages" / package_path(name, data)).unlink()
    result = adopt_provider_tree(home, find_bandersnatch(bs))
    assert not result.incomplete and result.left_out == {"pypi": 2}
    assert _said(root) == {"demo": ["1.0"]} and ops.verify(home) == []
    file = bs / "web/packages" / package_path("demo-2.0-py3-none-any.whl", lost)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(lost)                                      # put back, and adopted again
    result = adopt_provider_tree(home, find_bandersnatch(bs))
    assert result.left_out == {"pypi": 1} and _said(root) == {"demo": ["1.0", "2.0"]}
    file.unlink()                                               # gone again: this mirror has its own copy now
    assert adopt_provider_tree(home, find_bandersnatch(bs)).left_out == {"pypi": 1}
    assert _said(root) == {"demo": ["1.0", "2.0"]}


def test_a_missing_installer_costs_an_adopted_vscode_mirror_only_itself(site_, tmp_path):
    from vscodeoffline_tree import build, extension, make_tree, version
    from mmw.providers.vscode.vscodeoffline import find_vscodeoffline
    from mmw.site.provider_tree import adopt_provider_tree
    home, root = site_
    url = "https://vscode.download.prss.microsoft.com/dbazure/download/stable/{}/vscode-server-linux-x64.tar.gz"
    art = make_tree(tmp_path / "vso", [extension("acme", "tool", [version("acme", "tool", "1.0.0")])],
                    [build(SERVER, "stable", "a" * 40, url.format("a" * 40))], updated="2026-11-05T12:00:00")
    next((art / "installers" / SERVER / "stable").glob("vscode-*.tar.gz")).unlink()
    result = adopt_provider_tree(home, find_vscodeoffline(art))
    assert not result.incomplete and result.left_out == {"vscode": 1}
    assert json.loads((root / "vscode-gallery/updates.json").read_text()) == {}
    assert json.loads((root / "vscode-gallery/catalog.json").read_text())[0]["extensionName"] == "tool"


def test_adopt_leaves_out_an_extension_its_own_list_calls_malicious(tmp_path):
    from vscodeoffline_tree import extension, make_tree, version
    from mmw.providers.vscode.vscodeoffline import find_vscodeoffline
    art = make_tree(tmp_path / "vso", [extension("Acme", n, [version("Acme", n, "1.0.0")]) for n in ("tool", "evil")],
                    [], updated="2026-11-05T12:00:00")
    (art / "malicious.json").write_text(json.dumps({"malicious": ["acme.evil"]}))
    tree = find_vscodeoffline(art)
    assert [e["extensionName"] for e in json.loads(tree.generated["vscode-gallery/catalog.json"])] == ["tool"]
    assert not any("evil" in p for p in tree.files)
    assert any("acme.evil" in w and "malicious" in w for w in tree.warnings)


# ── what changed ────────────────────────────────────────────────────────────

def _changes(a, b):
    from mmw.core.point_diff import diff, lines, packages_of, summary
    d = diff(*(packages_of(dict.fromkeys(files, "0" * 64), lambda path: None) for files in (a, b)))
    return summary(d), lines(d)


def test_diff_reads_pypi_files():
    at = "files.pythonhosted.org/packages/ab/cd/"
    a = [at + n for n in ("a-1.0-py3-none-any.whl", "a-1.0-py3-none-any.whl.metadata", "b-1.0rc1.tar.gz",
                          "Down_x-2.0-py3-none-any.whl", "gone-1-py3-none-any.whl")]
    b = [at + n for n in ("a-1.0-py3-none-any.whl", "a-1.10-py3-none-any.whl", "a-1.9-py3-none-any.whl",
                          "b-1.0.tar.gz", "down_x-1.0-py3-none-any.whl", "new-3-py3-none-any.whl")]
    assert _changes(a, b) == ("+1 ~2 −1 ↓1", ["~ a 1.0 → 1.10", "~ b 1.0rc1 → 1.0", "↓ down-x 2.0 → 1.0",
                                              "+ new 3", "− gone 1"])


def test_diff_reads_vscode_files():
    def ext(v):
        return f"p.gallerycdn.vsassets.io/extensions/p/a/{v}/17/{VSIX}"

    def server(c):
        return f"vscode.download.prss.microsoft.com/dbazure/download/stable/{c * 40}/vscode-server-linux-x64.tar.gz"
    assert _changes([ext("1.9.0"), server("1")], [ext("1.10.0"), server("1"), server("2")]) == (
        "+1 ~1 −0", ["~ p.a 1.9.0 → 1.10.0", "+ vscode-server-linux-x64.tar.gz stable 2222222"])


def test_history_and_the_bundle_count_pypi_changes(tmp_path, pypi):
    from mmw.commands.history import diff_plan
    from mmw.core.point_diff import summary
    from mmw.core.publisher.bundle import bundle_network
    from mmw.core import snapshots
    from mmw.core.publisher import manifest
    cfg = _pypi_cfg(tmp_path)
    cfg.networks[0].bundle_dir = tmp_path / "out"
    with pytest.MonkeyPatch.context() as m:
        for n in (1, 2):
            for module in (manifest, snapshots):
                m.setattr(module, "now_stamp", lambda: f"2026120{n}T120000Z")
            _put(pypi, "a", _wheel("a", f"{n}.0"))
            _day(cfg)
            made = bundle_network(cfg.networks[0], cfg, cfg.settings.mirror_dir)
        (d,) = diff_plan(cfg, "pypi", "2026-12-01")
        assert summary(d.changes) == "+0 ~1 −0"
    import tarfile
    with tarfile.open(made.out_path) as tar:
        header = json.loads(next(tar.extractfile(m) for m in tar if m.name.endswith("manifest.jsonl")
                                 or "manifest" in m.name).readline())
    assert header["points"]["pypi"]["changes"] == {"files": [0, 0, 1, 0]}


def test_a_vsix_is_refused_before_any_question(site_, tmp_path):
    from typer.testing import CliRunner
    from vscodeoffline_tree import extension, make_tree, version
    from mmw import cli
    from mmw.providers.vscode.vscodeoffline import find_vscodeoffline
    from mmw.site.provider_tree import adopt_provider_tree
    home, root = site_
    adopt_provider_tree(home, find_vscodeoffline(make_tree(
        tmp_path / "vso", [extension("acme", "tool", [version("acme", "tool", "1.0.0")])], [], updated=None)))
    (tmp_path / "x.vsix").write_bytes(b"PK")
    for args in (["--repo", "vscode"], []):
        r = CliRunner().invoke(cli.app, ["site", "packages", "add", str(tmp_path / "x.vsix"), "--root", str(root), *args])
        assert r.exit_code and "extension" in r.output and "--resign" not in r.output, r.output


# ── what was left out, said to the end ──────────────────────────────────────

def _cards_cfg(tmp_path, market):
    for n in (1, 2):
        for ident in (SERVER, CLI):
            market.build(ident, n)
        _day(cfg := _code_cfg(tmp_path, "server"))
    market.builds.pop(SERVER)
    config.save(cfg, tmp_path)
    return cfg


def test_the_cli_says_it_again_at_the_end(tmp_path, market, monkeypatch):
    from typer.testing import CliRunner
    from mmw import cli
    _cards_cfg(tmp_path, market)
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(cli.app, ["sync", "--quiet"])
    assert r.exit_code == 0, r.output
    assert SERVER in r.output.split("Transferred", 1)[1] and "names no build any more" in r.output


def test_the_tui_keeps_it_on_the_card(tmp_path, market):
    from textual.widgets import Label
    from mmw.tui.app import MmwApp
    from mmw.tui.sync import MirrorCard
    from waiting import until
    app = MmwApp(_cards_cfg(tmp_path, market), tmp_path)

    async def go():
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            await app.start_sync(([], []))
            await until(pilot, lambda: any(c.has_class("warn") for c in app.screen.query(MirrorCard)))
            (card,) = app.screen.query(MirrorCard)
            assert SERVER in str(card.query_one("#pkg", Label).render())
    asyncio.run(go())
