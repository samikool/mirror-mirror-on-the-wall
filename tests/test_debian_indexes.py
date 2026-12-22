"""Debian's real index layout: `debian-installer/` and `binary-all/` indexes
beside `binary-{arch}/`. A suite is whole when it holds what apt reads."""
import asyncio
import concurrent.futures
import hashlib

import pytest

import apt_upstream
from apt_upstream import UpstreamRepo
from debs import make_deb
from mmw.core import config, points
from mmw.core.apt_index import apt_reads_arch_all
from mmw.core.point_check import check_suite
from mmw.core.pool import Pool
from mmw.core.repository_points import current_repository_points
from mmw.core.sync_engine import sync_mirror
from mmw.core.verify import verify_mirror


def _stanza(name, path, data):
    return (f"Package: {name}\nVersion: 1\nArchitecture: all\nFilename: {path}\nSize: {len(data)}\n"
            f"SHA256: {hashlib.sha256(data).hexdigest()}\n\n").encode()


@pytest.fixture
def debian(tmp_path, monkeypatch):
    """`up(architectures, no_support)`: a suite whose Release also lists an
    installer index (a udeb) and a binary-all index (a deb amd64's lacks)."""
    ups = []

    def up(architectures, no_support, *, serve_all=True):
        real = apt_upstream.release_text
        root = tmp_path / "upstream-www" / "ubuntu"

        def release_text(fields, files):
            extra = {"main/debian-installer/binary-amd64/Packages": _stanza("x-udeb", "pool/x_1_amd64.udeb", b"udeb"),
                     "main/binary-all/Packages": _stanza("only-all", "pool/only-all_1_all.deb", b"all")}
            for rel, body in extra.items():
                path = root / "dists" / fields["Suite"] / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
            if serve_all:
                (root / "pool/only-all_1_all.deb").write_bytes(b"all")
            fields = {**fields, "Architectures": architectures}
            if no_support:
                fields["No-Support-for-Architecture-all"] = "Packages"
            return real(fields, {**files, **extra})

        monkeypatch.setattr(apt_upstream, "release_text", release_text)
        ups.append(UpstreamRepo(tmp_path, {("bookworm", "main"): [make_deb(tmp_path / "d", "alpha", "1")]}))
        return ups[-1]

    yield up
    for u in ups:
        u.close()


def _sync(up, md):
    src = up.source(["bookworm"])
    cfg = config.Config(settings=config.Settings(mirror_dir=md), sources=[src])
    [unit] = src.to_mirrors()
    with Pool(md) as pool, concurrent.futures.ThreadPoolExecutor(2) as ex:
        result = asyncio.run(sync_mirror(unit, pool=pool, mirror_dir=md, max_connections=2, executor=ex))
    said = []
    points.record_points_after_sync(cfg, md, {unit.source}, say=said.append)
    with Pool(md, read_only=True) as pool:
        ids = current_repository_points(pool, unit.source)
        files = {p for pid in ids for p in pool.point_files(pid)}
        return result, said, files, verify_mirror(unit, md, pool)


@pytest.mark.parametrize("architectures,no_support", [
    ("all amd64", True),            # bookworm, trixie
    ("amd64", False),               # bookworm-security: binary-all listed, `all` isn't
])
def test_a_debian_suite_is_recorded_without_what_apt_never_reads(debian, tmp_path, architectures, no_support):
    result, said, files, _ = _sync(debian(architectures, no_support), tmp_path / "m")
    assert result.ok and not any("not recorded" in s for s in said), said
    assert any(p.endswith("alpha_1_amd64.deb") for p in files)
    assert not any(p.endswith(".udeb") or "only-all" in p for p in files)


def test_a_binary_all_index_apt_reads_is_mirrored_whole(debian, tmp_path):
    result, said, files, checked = _sync(debian("all amd64", False), tmp_path / "m")
    assert result.ok and not any("not recorded" in s for s in said), said
    assert any(p.endswith("only-all_1_all.deb") for p in files)
    assert checked.complete


def test_a_binary_all_package_that_never_came_is_a_failure(debian, tmp_path):
    result, _, _, checked = _sync(debian("all amd64", False, serve_all=False), tmp_path / "m")
    assert not result.ok and not checked.complete


@pytest.mark.parametrize("release,reads", [
    ("Architectures: all amd64\n", True), ("Architectures: amd64 all\nSHA256:\n x 1 y\n", True),
    ("Architectures: all amd64\nNo-Support-for-Architecture-all: Packages\n", False),
    ("Architectures: amd64\n", False), ("", False)])
def test_when_apt_reads_binary_all(release, reads):
    assert apt_reads_arch_all(release) is reads


def test_check_suite_still_names_a_missing_deb_of_an_index_apt_reads():
    t = "h/dists/s"
    blobs = {f"{t}/Release": b"Architectures: all amd64\n",
             f"{t}/main/binary-all/Packages": _stanza("a", "pool/a.deb", b"a"),
             f"{t}/main/debian-installer/binary-amd64/Packages": _stanza("u", "pool/u.udeb", b"u")}
    assert check_suite(dict.fromkeys(blobs, "x"), t, blobs.get) == ["pool/a.deb is missing"]


def test_adopting_a_debian_mirror_finds_nothing_missing(debian, tmp_path):
    """A mirror another tool made: the indexes, not the udebs only they name."""
    from mmw.site.adopt import check_tree, find_trees
    up = debian("all amd64", True)
    (up.root / "ubuntu/pool/only-all_1_all.deb").unlink()
    [tree] = find_trees(up.root)
    check = check_tree(tree, None)
    assert check.missing == {}
    next((up.root / "ubuntu/pool/main").glob("alpha*.deb")).unlink()
    assert [rel for rel in check_tree(tree, None).missing if rel.endswith(".deb")]


@pytest.mark.parametrize("suites_synced", ["all", "one"])
def test_a_whole_sync_retires_the_nameless_point_of_an_older_mmw(tmp_path, suites_synced):
    """An older mmw left packages no index claimed in a nameless point. Once
    every suite has its own point it is history, not what is published."""
    from mmw.core.repository_points import set_current_repository_points
    from mmw.site.tracks import PointDraft, content_ident
    debs = {(s, "main"): [make_deb(tmp_path / s, f"pkg-{s}", "1")] for s in ("bookworm", "trixie")}
    up = UpstreamRepo(tmp_path, debs)
    try:
        src = up.source(["bookworm", "trixie"])
        md = tmp_path / "m"
        cfg = config.Config(settings=config.Settings(mirror_dir=md), sources=[src])
        units = src.to_mirrors()

        def sync(chosen):
            with Pool(md) as pool, concurrent.futures.ThreadPoolExecutor(2) as ex:
                done = [asyncio.run(sync_mirror(u, pool=pool, mirror_dir=md, max_connections=2, executor=ex))
                        for u in chosen]
            points.record_points_after_sync(cfg, md, {units[0].source}, outcomes=done, attempted=chosen)

        def nameless():
            with Pool(md, read_only=True) as pool:
                return [p for p in current_repository_points(pool, units[0].source)
                        if pool.track_of_point(p).name == ""]

        sync(units[:1])
        with Pool(md) as pool:
            repo = units[0].source
            files = {f"{units[0].mirror_base}/pool/old.deb": next(iter(pool.point_files(
                current_repository_points(pool, repo)[0]).values()))}
            pid, _ = pool.record_point(repo, PointDraft("", content_ident(files), "20261118T000000Z", {}, files),
                                       "20261118T000000Z")
            set_current_repository_points(pool, repo, [(pid, True, None)], replace=False)
        assert nameless() == [pid]
        up.republish(debs, date="Fri, 22 Apr 2022 10:00:00 UTC")
        sync(units if suites_synced == "all" else units[1:])
        with Pool(md, read_only=True) as pool:
            assert pool.points_of([pid])[pid].held               # still history
            suites = {pool.track_of_point(p).name.rsplit("/", 1)[-1]
                      for p in current_repository_points(pool, repo)} - {""}
        assert suites == {"bookworm", "trixie"}
        assert nameless() == []
    finally:
        up.close()
