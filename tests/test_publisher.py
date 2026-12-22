import hashlib
from pathlib import Path

import pytest

from mmw.core import config
from mmw.core.pool import KIND_META, KIND_PKG, KIND_RELEASE, Pool
from mmw.core.publisher import (
    MirrorPublishResult,
    NetworkPublishResult,
    TreeSink,
    parse_meta_release_lts,
    publish_base,
    publish_group,
)


def _mirror(url: str, **kw) -> config.MirrorConfig:
    defaults = dict(name="m", provider="apt", label="custom")
    defaults.update(kw)
    return config.MirrorConfig(source_url=url, **defaults)


def _network(root: Path, **kw) -> config.NetworkConfig:
    return config.NetworkConfig(name="net", root=root, **kw)


@pytest.fixture
def pool(tmp_path):
    p = Pool(tmp_path / "mirror")
    yield p
    p.close()


def _seed(pool: Pool, content: bytes, name: str) -> str:
    checksum = hashlib.sha256(content).hexdigest()
    pool.add(content, checksum, "sha256", name, len(content))
    return checksum


def test_publish_base(tmp_path):
    net = _network(tmp_path / "pub")
    m = _mirror("https://dl.rockylinux.org/pub/rocky/9.4/BaseOS/x86_64/os/")
    assert publish_base(net, m) == tmp_path / "pub" / "dl.rockylinux.org" / "pub/rocky/9.4/BaseOS/x86_64/os"


def test_result_aggregation():
    r = NetworkPublishResult(network_name="n", mirrors=[
        MirrorPublishResult(mirror_name="a", linked=2, linked_bytes=10, skipped=1, skipped_bytes=5),
        MirrorPublishResult(mirror_name="b", pruned=3, pruned_bytes=7, errors=["x"]),
    ], pool_pruned=1, pool_pruned_bytes=2)
    assert r.linked == 2
    assert r.skipped == 1
    assert r.pruned == 4
    assert r.pruned_bytes == 9
    assert r.total_files == 3
    assert r.total_bytes == 15
    assert r.errors == ["x"]


META_RELEASE_LTS = """\
Dist: focal
Name: Focal Fossa
Version: 20.04.6 LTS
Supported: 1

Dist: jammy
Name: Jammy Jellyfish
Version: 22.04 LTS
Supported: 1
"""


def test_parse_meta_release_lts(pool):
    cs = _seed(pool, META_RELEASE_LTS.encode(), "meta-release-lts")
    pool.reconcile_refs("ubuntu-jammy-main", [
        (cs, "changelogs.ubuntu.com/meta-release-lts", KIND_META),
    ])
    assert parse_meta_release_lts(pool) == [("focal", "20.04.6"), ("jammy", "22.04")]


def test_parse_meta_release_lts_missing(pool):
    assert parse_meta_release_lts(pool) == []


def _seed_rpm_mirror(pool: Pool, name="m") -> config.MirrorConfig:
    m = _mirror("https://example.com/repo/", name=name)
    pkg = _seed(pool, b"rpm-bytes", "bash.rpm")
    primary = _seed(pool, b"<primary/>", "primary.xml.gz")
    repomd = _seed(pool, b"<repomd/>", "repomd.xml")
    pool.reconcile_refs(name, [
        (pkg, "Packages/bash.rpm", KIND_PKG),
        (primary, "repodata/abc-primary.xml.gz", KIND_META),
        (repomd, "repodata/repomd.xml", KIND_RELEASE),
    ])
    return m


def test_publish_group_links_and_skips(tmp_path, pool):
    m = _seed_rpm_mirror(pool)
    net = _network(tmp_path / "pub")

    result = publish_group([m], TreeSink(net.root), pool)
    assert result.errors == []
    assert result.linked == 3
    dst = publish_base(net, m)
    assert (dst / "Packages" / "bash.rpm").read_bytes() == b"rpm-bytes"
    assert (dst / "repodata" / "repomd.xml").exists()

    # second run: everything already current
    result2 = publish_group([m], TreeSink(net.root), pool)
    assert result2.linked == 0
    assert result2.skipped == 3


def test_publish_group_release_files_land_last(tmp_path, pool):
    m = _seed_rpm_mirror(pool)
    net = _network(tmp_path / "pub")
    order = []

    def progress(dst, status):
        if status.startswith("linked"):
            order.append(Path(dst).name)

    publish_group([m], TreeSink(net.root), pool, progress=progress)
    assert order[-1] == "repomd.xml"  # trust root placed after everything else


def test_publish_group_prunes_stale(tmp_path, pool):
    m = _seed_rpm_mirror(pool)
    net = _network(tmp_path / "pub")
    publish_group([m], TreeSink(net.root), pool)

    stale = publish_base(net, m) / "Packages" / "old.rpm"
    stale.write_bytes(b"stale")

    result = publish_group([m], TreeSink(net.root), pool, prune=True)
    assert result.pruned == 1
    assert not stale.exists()

    # prune=False leaves stale files alone
    stale.write_bytes(b"stale")
    result = publish_group([m], TreeSink(net.root), pool, prune=False)
    assert result.pruned == 0
    assert stale.exists()


def test_publish_group_unsynced_mirror(tmp_path, pool):
    m = _mirror("https://example.com/repo/")
    net = _network(tmp_path / "pub")
    result = publish_group([m], TreeSink(net.root), pool)
    assert result.errors
    assert result.linked == 0


def test_prune_scan_reports_progress_and_prunes_root_level(tmp_path, pool, monkeypatch):
    """The destination walk must report, or a multi-minute scan reads as a hang."""
    from mmw.core.publisher import sinks as sinks_mod
    monkeypatch.setattr(sinks_mod, "_SCAN_REPORT_EVERY", 1)

    m = _seed_rpm_mirror(pool)
    net = _network(tmp_path / "pub")
    publish_group([m], TreeSink(net.root), pool)

    dst = publish_base(net, m)
    (dst / "stale-at-root").write_bytes(b"x")        # depth 0 — path built from "."
    (dst / "Packages" / "old.rpm").write_bytes(b"x")  # nested

    statuses = []
    result = publish_group(
        [m], TreeSink(net.root, progress=lambda d, s: statuses.append(s)), pool,
        progress=lambda d, s: statuses.append(s), prune=True)

    assert result.pruned == 2
    assert not (dst / "stale-at-root").exists()
    assert not (dst / "Packages" / "old.rpm").exists()
    assert (dst / "Packages" / "bash.rpm").exists()

    assert statuses[0] == "enumerate-start"
    assert any(s.startswith("enumerate-done:") for s in statuses)
    assert "prune-scan-start" in statuses
    assert any(s.startswith("prune-scan-progress:") for s in statuses)
    done = next(s for s in statuses if s.startswith("prune-scan-done:"))
    _, checked, removed = done.split(":")
    assert int(checked) == 5  # 3 published + 2 stale
    assert int(removed) == 2


def test_prune_scan_keeps_by_hash_entries(tmp_path, pool):
    """by-hash files aren't in `keep` — the walk must skip that subtree, not eat it."""
    m = _mirror("https://deb.example.com/debian/", name="apt-m", provider="apt",
                suite="bookworm", component="main", arch="amd64")
    cs = _seed(pool, b"pkgs-index", "Packages.gz")
    rel = _seed(pool, b"release", "InRelease")
    pool.reconcile_refs("apt-m", [
        (cs, "dists/bookworm/main/binary-amd64/Packages.gz", KIND_META),
        (rel, "dists/bookworm/InRelease", KIND_RELEASE),
    ])
    net = _network(tmp_path / "pub")
    publish_group([m], TreeSink(net.root), pool)

    bh = publish_base(net, m) / "dists/bookworm/main/binary-amd64/by-hash/SHA256" / cs
    assert bh.exists()
    publish_group([m], TreeSink(net.root), pool, prune=True)
    assert bh.exists()  # current generation survives the prune walk


@pytest.mark.parametrize("recorded", [False, True])
def test_a_dropped_suite_leaves_nothing_behind(tmp_path, pool, recorded):
    """Its by-hash copies go too — even one a published suite has the same content as."""
    same = _seed(pool, b"empty index", "Packages.gz")
    units = []
    for suite in ("bookworm", "sid"):
        units.append(_mirror("https://deb.example.com/debian/", name=suite, provider="apt",
                             suite=suite, component="main", arch="amd64"))
        rel = _seed(pool, suite.encode(), "InRelease")
        pool.reconcile_refs(suite, [(same, f"dists/{suite}/main/binary-amd64/Packages.gz", KIND_META),
                                    (rel, f"dists/{suite}/InRelease", KIND_RELEASE)])
    root = tmp_path / "pub"
    first = TreeSink(root)
    publish_group(units, first, pool)
    dists = root / units[0].mirror_base / "dists"
    assert (dists / "sid/main/binary-amd64/by-hash/SHA256" / same).exists()
    sink = TreeSink(root, prev=dict(first.manifest_rows) if recorded else None)
    publish_group(units[:1], sink, pool, prune=True)
    assert [d.name for d in dists.iterdir()] == ["bookworm"]
    assert (dists / "bookworm/main/binary-amd64/by-hash/SHA256" / same).exists()


def test_link_rows_hands_a_sink_whole_runs_with_release_files_last():
    from mmw.core.publisher.links import _link_rows
    from mmw.core.publisher.results import MirrorPublishResult

    class Many:
        def __init__(self):
            self.errors, self.runs = [], []

        def link_many(self, items):
            self.runs.append([kind for *_, kind in items])
            for _src, rel, _size, _cs, _kind in items:
                if rel.endswith("bad"):
                    self.errors.append(f"{rel}: boom")
                    yield "error", self.errors[-1]
                else:
                    yield "linked", None

    # PyPI's shape: each file then its .metadata, release files last.
    rows = ([(f"pool/{i}", "/p", 1, KIND_PKG, "c") for i in range(2)]
            + [("dists/Packages.bad", "/p", 1, KIND_META, "c"), ("pool/2", "/p", 1, KIND_PKG, "c"),
               ("dists/Sources", "/p", 1, KIND_META, "c")]
            + [("dists/InRelease", "/p", 1, KIND_RELEASE, "c")])
    sink, result = Many(), MirrorPublishResult(mirror_name="m")

    assert _link_rows(rows, "base", sink, result, None, None, by_hash=False)

    assert sink.runs == [[KIND_PKG, KIND_PKG, KIND_META, KIND_PKG, KIND_META], [KIND_RELEASE]]
    assert result.linked == 5
    assert result.errors == ["base/dists/Packages.bad: boom"]


def test_publish_by_host_links_a_pypi_tree_in_whole_runs():
    """What PyPI publish actually hands the sink: path-ordered rows, each
    file then its .metadata. Runs of one meant no thread ever got a second
    file — correct output, serial speed."""
    from types import SimpleNamespace

    from mmw.core.publisher.links import _LINK_CHUNK, publish_by_host

    class Many:
        def __init__(self):
            self.errors, self.runs = [], []

        def link_many(self, items):
            self.runs.append(len(items))
            return iter([("linked", None)] * len(items))

    rows = []
    for i in range(3000):
        path = f"files.pythonhosted.org/packages/{i:04x}/p-{i}-py3-none-any.whl"
        rows += [(path, "/p", 1, KIND_PKG, "c"), (f"{path}.metadata", "/p", 1, KIND_META, "c")]
    sink = Many()
    ctx = SimpleNamespace(sink=sink, progress=None, stop_event=None, mirror_start_callback=None, prune=False)

    publish_by_host(ctx, rows)

    assert sink.runs == [_LINK_CHUNK, _LINK_CHUNK, 6000 - 2 * _LINK_CHUNK]


def test_publish_by_host_counts_the_files_the_bar_counts():
    """The bar counts package files; a host's `.metadata` rows are
    `linked-meta`. Counting them too left a full PyPI publish at 51 %."""
    from types import SimpleNamespace

    from mmw.core.publisher.links import publish_by_host

    class Many:
        errors: list = []

        def link_many(self, items):
            return iter([("linked", None)] * len(items))

    rows = []
    for i in range(10):
        path = f"files.pythonhosted.org/packages/p-{i}-py3-none-any.whl"
        rows += [(path, "/p", 1, KIND_PKG, "c"), (f"{path}.metadata", "/p", 1, KIND_META, "c")]
    started = []
    ctx = SimpleNamespace(sink=Many(), progress=None, stop_event=None, prune=False,
                          mirror_start_callback=lambda *a, **kw: started.append(kw["count"]))
    publish_by_host(ctx, rows)
    assert started == [10]


def test_publish_result_counts_metadata_files_apart():
    """`linked`/`skipped` stay every file placed; `linked_meta`/`skipped_meta` say how many of them
    were metadata, so a summary can count packages as the bar does."""
    from types import SimpleNamespace

    from mmw.core.publisher.links import publish_by_host

    class Many:
        errors: list = []

        def link_many(self, items):
            return iter([("linked", None)] * len(items))

    rows = []
    for i in range(10):
        path = f"files.pythonhosted.org/packages/p-{i}-py3-none-any.whl"
        rows += [(path, "/p", 1, KIND_PKG, "c"), (f"{path}.metadata", "/p", 1, KIND_META, "c")]
    ctx = SimpleNamespace(sink=Many(), progress=None, stop_event=None, prune=False,
                          mirror_start_callback=None)
    results, _ = publish_by_host(ctx, rows)
    net = NetworkPublishResult(network_name="n", mirrors=results)
    assert (net.linked, net.linked_meta, net.skipped_meta) == (20, 10, 0)
