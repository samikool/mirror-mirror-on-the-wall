"""Audit round 3, row 117: a file whose bytes never match what upstream states is left out the second time
(`providers.absent`), like one that isn't there, and never stored."""
import datetime
import json

import httpx
import pytest

from mmw.core.pool import Pool
from mmw.providers import absent
from mmw.providers.pypi.provider import ABSENT_PATH
from pypi_fakes import metadata_text, sha
from test_audit3_upstream import (  # noqa: F401 — fixtures
    CLI, MANIFEST, SERVER, VSIX, _code_cfg, _day, _own_state, _path, _put, _pypi_cfg, _served, _wheel, market, pypi)

NEW = "a-2.0-py3-none-any.whl"
JUNK = b"not what was uploaded" * 40


class Counted(httpx.SyncByteStream):
    """A body that knows whether it was read."""
    def __init__(self, body, log):
        self.body, self.log = body, log

    def __iter__(self):
        self.log.append(len(self.body))
        yield self.body


@pytest.fixture
def served(monkeypatch):
    """{url: (body, headers)} answered instead of the fake's own; `.read[url]`: how often whole."""
    class Served(dict):
        read: dict = {}

        def over(self, fake):
            own = type(fake).__call__

            def answer(this, request):
                url = str(request.url)
                if url not in self:
                    return own(this, request)
                body, headers = self[url]
                return httpx.Response(200, headers={"content-length": str(len(body)), **headers},
                                      stream=Counted(body, self.read.setdefault(url, [])))
            monkeypatch.setattr(type(fake), "__call__", answer)

        def reads(self, url):
            """…since last asked."""
            n = len(self.read.get(url, []))
            self.read.pop(url, None)
            return n
    out = Served()
    out.read = {}
    return out


def _in_pool(cfg, body):
    with Pool(cfg.settings.mirror_dir, read_only=True) as pool:
        return pool.contains(sha(body))


@pytest.fixture
def wrong(tmp_path, pypi, served):  # noqa: F811
    """a 1.0 is mirrored; a 2.0 came out, and its bytes are wrong."""
    served.over(pypi)
    old, new = _wheel("a", "1.0"), _wheel("a", "2.0")
    _put(pypi, "a", old)
    cfg = _pypi_cfg(tmp_path)
    assert _day(cfg).whole
    _put(pypi, "a", old, new)
    served[new["url"]] = JUNK, {"etag": '"x"'}
    return cfg, old, new


def test_a_file_with_the_wrong_bytes_is_left_out_the_second_time(pypi, served, wrong):  # noqa: F811
    cfg, _old, new = wrong
    day = _day(cfg)
    assert not day.ok and not day.whole and NEW not in day.files            # it may be a bad moment
    served.reads(new["url"])
    _put(pypi, "b", _wheel("b", "1.0"))
    for reads in (1, 0, 0):                     # read whole once, to be sure; then its ETag tells
        day = _day(cfg)
        assert day.ok and day.whole and not day.errors
        assert {"a-1.0-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files and NEW not in day.files
        assert "⚠" in day.said and NEW in day.said and "checksum" in day.said and "removed from PyPI" not in day.said
        assert served.reads(new["url"]) == reads
    assert not _in_pool(cfg, JUNK)
    del served[new["url"]]
    day = _day(cfg)
    assert day.whole and NEW in day.files and "⚠" not in day.said


def test_other_wrong_bytes_are_still_wrong(served, wrong):
    cfg, _old, new = wrong
    _day(cfg), _day(cfg)
    served.reads(new["url"])
    served[new["url"]] = JUNK + b"!", {"etag": '"y"'}
    for reads in (1, 0):
        day = _day(cfg)
        assert day.whole and NEW in day.said and served.reads(new["url"]) == reads


def test_without_an_etag_or_a_date_it_is_read_each_time(served, wrong):
    cfg, _old, new = wrong
    served[new["url"]] = JUNK, {}
    _day(cfg)
    for _ in range(2):
        served.reads(new["url"])
        assert _day(cfg).whole and served.reads(new["url"]) == 1


def test_a_cache_that_puts_its_copy_right_under_the_same_etag_is_noticed(served, wrong, monkeypatch):
    cfg, _old, new = wrong
    body = new["_body"]
    served[new["url"]] = b"x" * len(body), {"etag": '"x"'}
    _day(cfg), _day(cfg)
    served[new["url"]] = body, {"etag": '"x"'}
    assert NEW not in _day(cfg).files

    class Later(datetime.date):
        @classmethod
        def today(cls):
            return datetime.date.today() + datetime.timedelta(days=absent.READ_AGAIN)
    monkeypatch.setattr(absent, "date", Later)
    assert NEW in _day(cfg).files


def test_one_left_out_stays_so_when_it_cant_be_told(pypi, served, wrong):  # noqa: F811
    cfg, _old, new = wrong
    _day(cfg), _day(cfg)
    del served[new["url"]]
    for answer in ((503, b""), (200, b"<!doctype html><title>log in"), (404, b"")):
        pypi.answer[_path(new)] = answer
        day = _day(cfg)
        assert day.whole and NEW in day.said, answer
    pypi.answer.clear()
    assert NEW in _day(cfg).files


def test_a_login_page_isnt_a_wrong_file(pypi, tmp_path):  # noqa: F811
    _put(pypi, "a", _wheel("a", "1.0"))
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    new = _wheel("a", "2.0")
    _put(pypi, "a", _wheel("a", "1.0"), new)
    pypi.answer[_path(new)] = (200, b"<html>please log in</html>")
    for _ in range(3):
        assert not _day(cfg).whole


def test_too_many_wrong_files_are_a_broken_server(pypi, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(absent, "LIMIT", 2)
    _put(pypi, "a", _wheel("a", "1.0"))
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    for n, answer in (("b", (404, b"")), ("c", (200, JUNK)), ("d", (200, JUNK))):       # lost and wrong count together
        new = _wheel(n, "1.0")
        _put(pypi, n, new)
        pypi.answer[_path(new)] = answer
    for _ in range(3):
        assert not _day(cfg).whole


def test_a_file_whose_right_bytes_came_from_elsewhere_isnt_left_out(served, wrong):
    cfg, _old, new = wrong
    _day(cfg), _day(cfg)
    with Pool(cfg.settings.mirror_dir) as pool:
        pool.add(new["_body"], sha(new["_body"]), "sha256", new["filename"], len(new["_body"]))
    day = _day(cfg)
    assert day.whole and NEW in day.files and "⚠" not in day.said


@pytest.mark.parametrize("answer", [(404, b""), (200, JUNK)])
def test_a_file_left_out_is_forgotten_once_pypi_deletes_it(pypi, tmp_path, answer):  # noqa: F811
    old, new = _wheel("a", "1.0"), _wheel("a", "2.0")
    _put(pypi, "a", old)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    _put(pypi, "a", old, new)
    pypi.answer[_path(new)] = answer
    _day(cfg)
    assert NEW in _day(cfg).said
    _put(pypi, "a", old)
    day = _day(cfg)
    assert day.whole and "⚠" not in day.said
    assert not any(ABSENT_PATH in files for files in day.held.values())


def test_a_lists_pages_tell_what_is_left_out():
    from mmw.providers.pypi import index
    from mmw.providers.pypi.provider import _PinnedUniverse
    from mmw.providers.base import ResolveContext
    cache = index.IndexCache(None)
    good, bad = (index.parse_project("a", {"files": [
        {k: v for k, v in _wheel("a", ver).items() if k[0] != "_"}]})[0][0] for ver in ("1.0", "2.0"))
    cache.put_projects([("a", 1, [good, bad])])
    universe = _PinnedUniverse(cache, ResolveContext())
    universe.fresh.add("a")
    cache.absent = absent.LeftOut(wrong={(bad.url, bad.sha256): absent.Wrong(bad.url, bad.sha256)})
    assert universe.files("a") == [good] and universe.lacks("a", "2.0") and not universe.lacks("a", "1.0")
    cache.absent = absent.LeftOut(wrong={(bad.url, "0" * 64): absent.Wrong(bad.url, "0" * 64)})     # another file now
    assert universe.files("a") == [good, bad]


# ── core metadata ───────────────────────────────────────────────────────────

def _needing_b(pypi):  # noqa: F811
    """a 1.0; then a 1.1, which needs b<2."""
    _put(pypi, "b", _wheel("b", "1.0"), _wheel("b", "2.0"))
    a1, a2 = _wheel("a", "1.0"), _wheel("a", "1.1", requires=["b<2"])
    _put(pypi, "a", a1)
    return a1, a2


@pytest.mark.parametrize("answer", [(200, b"Metadata-Version: 2.1\nName: a\n"), (404, b"")])
def test_metadata_that_isnt_the_stated_one_is_read_from_the_wheel(pypi, tmp_path, answer):  # noqa: F811
    a1, a2 = _needing_b(pypi)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    _put(pypi, "a", a1, a2)
    pypi.answer[_path(a2) + ".metadata"] = answer
    day = _day(cfg)
    assert day.whole and not day.errors and {"a-1.1-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files
    assert any(p.endswith("a-1.1-py3-none-any.whl.metadata") for p in day.paths)        # the wheel's is the stated one


def test_metadata_whose_stated_checksum_is_wrong_is_left_off(pypi, tmp_path):  # noqa: F811
    """Not even the wheel's own matches: the release comes, with what it needs, and pip reads the wheel."""
    a1, a2 = _needing_b(pypi)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    a2["core-metadata"] = a2["data-dist-info-metadata"] = {"sha256": sha(b"something else")}
    _put(pypi, "a", a1, a2)
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and not day.errors and {"a-1.1-py3-none-any.whl", "b-1.0-py3-none-any.whl"} <= day.files
        assert "a-1.1-py3-none-any.whl.metadata" in day.said
        assert not any(p.endswith("a-1.1-py3-none-any.whl.metadata") for p in day.paths)


def test_a_wheel_that_isnt_the_stated_one_says_nothing_of_what_it_needs(pypi, tmp_path):  # noqa: F811
    a1, a2 = _needing_b(pypi)
    cfg = _pypi_cfg(tmp_path)
    _day(cfg)
    a2["core-metadata"] = a2["data-dist-info-metadata"] = {"sha256": sha(b"something else")}
    a2["_body"] = _wheel("a", "1.1", requires=["b>=2"])["_body"]
    _put(pypi, "a", a1, a2)
    day = _day(cfg)
    assert any("a==1.1" in e for e in day.errors) and "a-1.1-py3-none-any.whl" not in day.files


def _pysocks_9(up, answer, suffix=""):
    new = _wheel("pysocks", "9.0.0")
    up.projects["pysocks"]["files"].append(new)
    up.projects["pysocks"]["serial"] += 1
    up.answer[_path(new) + suffix] = answer


def test_a_real_list_takes_a_release_whose_bytes_are_right(tmp_path, up):
    cfg = _pypi_cfg(tmp_path, requirements=["pysocks"])
    assert _day(cfg).whole
    _pysocks_9(up, (200, JUNK))
    assert not _day(cfg).whole
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and not day.errors and "pysocks-9.0.0-py3-none-any.whl" in day.said
        assert "pysocks-9.0.0-py3-none-any.whl" not in day.files
        assert any(f.lower().startswith("pysocks-1") for f in day.files)


def test_wrong_metadata_doesnt_hold_a_lists_point_back(tmp_path, up):
    """A list's wheels are never read for metadata: the sync itself finds it wrong."""
    cfg = _pypi_cfg(tmp_path, requirements=["pysocks"])
    assert _day(cfg).whole
    _pysocks_9(up, (200, metadata_text("pysocks", "9.0.0") + b"Summary: other\n"), ".metadata")
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and "pysocks-9.0.0-py3-none-any.whl" in day.files
        assert "pysocks-9.0.0-py3-none-any.whl.metadata" in day.said
        assert not any(p.endswith("9.0.0-py3-none-any.whl.metadata") for p in day.paths)
    up.answer.clear()
    day = _day(cfg)
    assert "⚠" not in day.said and any(p.endswith("9.0.0-py3-none-any.whl.metadata") for p in day.paths)


# ── VS Code ─────────────────────────────────────────────────────────────────

def test_an_extension_with_the_wrong_bytes_falls_back(tmp_path, market):  # noqa: F811
    a1, a2 = market.version("p.a", "1.0.0"), market.version("p.a", "2.0.0")
    market.ext("p.a", a1)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"])
    assert _day(cfg).whole
    market.ext("p.a", a2, a1)
    package = a2["files"][0]["source"]
    right, market.body[package] = market.body[package], JUNK
    assert not _day(cfg).whole
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and "p.a@2.0.0" in day.said and "checksum" in day.said
        assert _served(cfg)[0] == {"p.a": {("1.0.0", None)}}
    assert not _in_pool(cfg, JUNK)
    # Microsoft states another checksum: a file not heard of before, whatever its URL.
    for p in a2["properties"]:
        if p["key"].endswith("VsixSha256"):
            p["value"] = sha(JUNK + b"?")
    day = _day(cfg)
    assert not day.whole and "p.a@2.0.0" not in day.said
    assert _day(cfg).whole and _served(cfg)[0] == {"p.a": {("1.0.0", None)}}
    for p in a2["properties"]:
        if p["key"].endswith("VsixSha256"):
            p["value"] = sha(right)
    market.body[package] = right
    assert _day(cfg).whole and _served(cfg)[0] == {"p.a": {("2.0.0", None)}}


@pytest.mark.parametrize("asset, stated", [(VSIX, False), (MANIFEST, True)])
def test_a_broken_file_with_no_stated_checksum_is_left_out_too(tmp_path, market, asset, stated):  # noqa: F811
    a1, a2 = market.version("p.a", "1.0.0"), market.version("p.a", "2.0.0", stated=stated)
    market.ext("p.a", a1)
    cfg = _code_cfg(tmp_path, "extensions", ids=["p.a"])
    _day(cfg)
    market.ext("p.a", a2, a1)
    url = next(f["source"] for f in a2["files"] if f["assetType"] == asset)
    right, market.body[url] = market.body[url], JUNK
    assert not _day(cfg).whole
    day = _day(cfg)
    assert day.whole and "p.a@2.0.0" in day.said and "broken" in day.said
    assert _served(cfg)[0] == {"p.a": {("1.0.0" if asset == VSIX else "2.0.0", None)}}
    market.body[url] = right
    day = _day(cfg)
    assert day.whole and "⚠" not in day.said and _served(cfg)[0] == {"p.a": {("2.0.0", None)}}


def test_a_build_with_the_wrong_bytes_doesnt_stop_the_next_ones(tmp_path, market):  # noqa: F811
    cfg = _code_cfg(tmp_path, "server")

    def commit(n):
        market.build(CLI, n)
        return market.build(SERVER, n)
    commit(1)
    assert _day(cfg).whole
    market.body[commit(2)] = JUNK
    assert not _day(cfg).whole
    for _ in range(2):
        day = _day(cfg)
        assert day.whole and SERVER in day.said and "checksum" in day.said
        assert _served(cfg)[1] == {SERVER: ("1", ["1"]), CLI: ("2", ["1", "2"])}
    commit(3)
    assert _day(cfg).whole and _served(cfg)[1][SERVER] == ("3", ["1", "3"])


# ── what is remembered ──────────────────────────────────────────────────────

def test_an_older_mmws_note_is_read_and_a_newer_one_doesnt_stop_it():
    assert absent._load(b'["https://h/a"]') == absent.LeftOut(frozenset({"https://h/a"}))
    w = absent.Wrong("https://h/b", "0" * 64, read="2026-12-23", marks=('"x"', "3"))
    left = absent.LeftOut(frozenset({"https://h/a"}), {(w.url, w.stated): w})
    assert absent._load(absent.dump(left)) == left
    assert {u for u in json.loads(absent.dump(left)) if isinstance(u, str)} == {"https://h/a"}      # as 1.5.x reads it
    for junk in (b"{", b"3", b'[{"url": 1}]', None):
        assert absent._load(junk) == absent.LeftOut()
