"""The PyPI site layer: dists dropped into a far side's PyPI repository are
served on top of whatever point it serves, through every switch."""
import gzip
import hashlib
import json
import shutil

import pytest
from dists import make_sdist, make_wheel, wheel_bytes
from test_one_model_parity import second  # noqa: F401  (fixture)
from test_provider_points import vs  # noqa: F401  (fixture)
from test_vscode_publish import docker  # noqa: F401  (fixture)

from mmw.providers.pypi import simple
from mmw.providers.pypi.records import Record
from mmw.site import home as H
from mmw.site import ops
from mmw.site.db import SiteDB
from mmw.site.layers import site_layer_dir
from mmw.site.provider_tree import ProviderTree, adopt_provider_tree
from mmw.site.pypi_layer import collect_dists, pythonhosted_path

UPSTREAM = {"demo-1.0-py3-none-any.whl": ("demo", "1.0", wheel_bytes("demo", "1.0")),
            "foo_bar-1.0.tar.gz": ("foo-bar", "1.0", b"sdist-bytes" * 7)}


def _upstream_tree(tmp_path, stamp, files=UPSTREAM, folder="up"):
    src = tmp_path / folder / "web"
    tree_files, recs = {}, {}
    for filename, (project, version, data) in files.items():
        served = f"files.pythonhosted.org/packages/ab/cd/{filename}"
        f = src / "packages" / "ab" / "cd" / filename
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        tree_files[served] = f
        recs[served] = Record(project=project, version=version, filename=filename, url="https://" + served,
                              sha256=hashlib.sha256(data).hexdigest(), size=len(data), requires_python=None,
                              yanked=False, metadata_sha256=None, upload_time="2026-11-01T00:00:00Z")
    return ProviderTree(repo="pypi", source="bandersnatch", path=src, stamp=stamp, files=tree_files,
                        expected={p: r.sha256 for p, r in recs.items()},
                        generated=simple.point_pages(set(recs), recs), missing=[], warnings=[])


@pytest.fixture
def far(tmp_path):
    root = tmp_path / "srv"
    home = H.init_root(root, name="main", set_id="s1", network="oak")
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261102T120000Z"))
    return home, root.resolve()


def _drop(home, *paths):
    folder = site_layer_dir(home, "pypi")
    folder.mkdir(parents=True, exist_ok=True)
    for p in paths:
        shutil.copy2(p, folder / p.name)


def _page(root, project):
    return (root / f"pypi.org/simple/{project}/index.html").read_text()


def _shards(root):
    return {p.name: p.read_bytes() for p in (root / "pypi-data/shards").glob("*.json.gz")}


def _entry(root, project):
    data = json.loads(gzip.decompress((root / "pypi-data/shards" / f"{simple.shard_key(project)}.json.gz")
                                      .read_bytes()))
    return data["projects"][project]


def test_pythonhosted_path_is_blake2b_of_the_file():
    h = hashlib.blake2b(b"data", digest_size=32).hexdigest()
    assert pythonhosted_path(h, "x.whl") == f"files.pythonhosted.org/packages/{h[:2]}/{h[2:4]}/{h[4:]}/x.whl"


def test_dropped_wheel_is_on_its_page(far, tmp_path):
    home, root = far
    wheel = make_wheel(tmp_path / "in", "extra", "1.0", requires_python=">=3.9")
    _drop(home, wheel)
    result = ops.relayer(home, "pypi")
    assert not result.held
    data = wheel.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    served = pythonhosted_path(hashlib.blake2b(data, digest_size=32).hexdigest(), wheel.name)
    page = _page(root, "extra")
    assert f"https://{served}#sha256={sha}" in page
    assert "data-dist-info-metadata" in page
    assert "&gt;=3.9" in page
    assert (root / served).read_bytes() == data
    assert b"Requires-Python: >=3.9" in (root / (served + ".metadata")).read_bytes()
    assert "extra" in (root / "pypi.org/simple/index.html").read_text()


def test_only_touched_shards_change(far, tmp_path):
    home, root = far
    before = _shards(root)
    _drop(home, make_wheel(tmp_path / "in", "extra", "1.0"))
    ops.relayer(home, "pypi")
    after = _shards(root)
    touched = f"{simple.shard_key('extra')}.json.gz"
    assert {k: v for k, v in after.items() if k != touched} == {k: v for k, v in before.items() if k != touched}


def test_a_newer_point_keeps_the_drop(far, tmp_path):
    home, root = far
    _drop(home, make_wheel(tmp_path / "in", "extra", "1.0"))
    ops.relayer(home, "pypi")
    newer = dict(UPSTREAM, **{"demo-1.1-py3-none-any.whl": ("demo", "1.1", b"newer-wheel" * 3)})
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261109T120000Z", newer, folder="up2"))
    assert "demo-1.1-py3-none-any.whl" in _page(root, "demo")
    assert "extra-1.0-py3-none-any.whl" in _page(root, "extra")


def test_serving_an_earlier_date_keeps_the_drop(far, tmp_path):
    home, root = far
    newer = dict(UPSTREAM, **{"demo-1.1-py3-none-any.whl": ("demo", "1.1", b"newer-wheel" * 3)})
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261109T120000Z", newer, folder="up2"))
    _drop(home, make_wheel(tmp_path / "in", "extra", "1.0"))
    ops.relayer(home, "pypi")
    ops.serve(home, "pypi", "2026-11-02")
    assert "demo-1.1-py3-none-any.whl" not in _page(root, "demo")
    assert "extra-1.0-py3-none-any.whl" in _page(root, "extra")


def test_clash_keeps_upstream_in_the_index(far, tmp_path):
    home, root = far
    mine = make_wheel(tmp_path / "in", "demo", "1.0", extra=b"mine")
    assert mine.name == "demo-1.0-py3-none-any.whl"
    _drop(home, mine)
    result = ops.relayer(home, "pypi")
    assert any("demo-1.0-py3-none-any.whl" in w for w in result.warnings)
    upstream_sha = hashlib.sha256(UPSTREAM["demo-1.0-py3-none-any.whl"][2]).hexdigest()
    files = _entry(root, "demo")["files"]
    assert [f["sha256"] for f in files] == [upstream_sha]
    data = mine.read_bytes()
    served = pythonhosted_path(hashlib.blake2b(data, digest_size=32).hexdigest(), mine.name)
    assert (root / served).read_bytes() == data                      # stored and served, not indexed


def test_same_file_twice_is_one_entry(far, tmp_path):
    home, root = far
    wheel = make_wheel(tmp_path / "in", "extra", "1.0")
    folder = site_layer_dir(home, "pypi")
    for sub in ("a", "b"):
        (folder / sub).mkdir(parents=True)
        shutil.copy2(wheel, folder / sub / wheel.name)
    same = tmp_path / "copy" / "demo-1.0-py3-none-any.whl"         # upstream's own bytes
    same.parent.mkdir()
    same.write_bytes(UPSTREAM["demo-1.0-py3-none-any.whl"][2])
    _drop(home, same)
    result = ops.relayer(home, "pypi")
    assert [f["filename"] for f in _entry(root, "extra")["files"]] == [wheel.name]
    assert len(_entry(root, "demo")["files"]) == 1
    assert _page(root, "extra").count(wheel.name + "#") == 1
    assert any("already served" in w and "demo-1.0" in w for w in result.warnings)


def test_names_are_normalized_into_the_existing_project(far, tmp_path):
    home, root = far
    _drop(home, make_wheel(tmp_path / "in", "Foo_Bar", "1.1"))
    ops.relayer(home, "pypi")
    names = sorted(f["filename"] for f in _entry(root, "foo-bar")["files"])
    assert names == ["Foo_Bar-1.1-py3-none-any.whl", "foo_bar-1.0.tar.gz"]
    assert not (root / "pypi.org/simple/foo-bar-1.1").exists()
    assert _entry(root, "foo-bar")["latest"] == "1.1"


def test_wheelhouse_junk_is_skipped_with_warnings(tmp_path):
    house = tmp_path / "house"
    good = make_wheel(house / "nested" / "deeper", "extra", "1.0")
    sdist = make_sdist(house, "plain", "2.0")
    (house / "README").write_text("hi")
    (house / "notes.txt").write_text("hi")
    (house / "broken-1.0-py3-none-any.whl").write_bytes(b"PK\x03\x04truncated")
    dists, warnings = collect_dists([house])
    assert sorted(dists) == sorted([good, sdist])
    assert len(warnings) == 3
    assert any("README" in w for w in warnings) and any("broken-1.0" in w for w in warnings)


def test_sdist_gets_requires_python_from_pkg_info_and_no_metadata_file(far, tmp_path):
    home, root = far
    sdist = make_sdist(tmp_path / "in", "plain", "2.0", requires_python=">=3.10")
    _drop(home, sdist)
    ops.relayer(home, "pypi")
    (f,) = _entry(root, "plain")["files"]
    assert f["requires_python"] == ">=3.10" and f["metadata"] is None
    served = pythonhosted_path(hashlib.blake2b(sdist.read_bytes(), digest_size=32).hexdigest(), sdist.name)
    assert (root / served).exists() and not (root / (served + ".metadata")).exists()


def test_layer_list_and_remove_take_dists(far, tmp_path):
    from mmw.site.layers import list_site_packages, remove_site_package
    home, root = far
    wheel = make_wheel(tmp_path / "in", "extra", "1.0")
    _drop(home, wheel)
    with SiteDB(home) as db:
        assert [(r[2], r[3]) for r in list_site_packages(home, db)] == [(wheel.name, "pypi")]
    remove_site_package(home, "pypi", wheel.name)
    ops.relayer(home, "pypi")
    assert not (root / "pypi.org/simple/extra").exists()


# ── a wheelhouse makes the PyPI mirror when there is none (Task 7) ───────────

def _house(tmp_path, *specs, name="house"):
    for project, version in specs:
        make_wheel(tmp_path / name, project, version)
    return tmp_path / name


def test_wheelhouse_on_an_empty_site_makes_a_pypi_mirror(tmp_path):
    from mmw.site.pypi_layer import add_pypi_packages
    root = tmp_path / "srv"
    home = H.init_root(root, name="main", set_id="s1", network="oak")
    lines = add_pypi_packages(home, [_house(tmp_path, ("extra", "1.0"), ("other", "2.0"))])
    root = root.resolve()
    with SiteDB(home) as db:
        assert db.repo_state("pypi") is not None and db.repo_state("pypi").serving is not None
    index = (root / "pypi.org/simple/index.html").read_text()
    assert "extra" in index and "other" in index
    nginx = "".join(p.read_text() for p in (root / "nginx").rglob("*.conf"))
    assert "pypi.org" in nginx and "files.pythonhosted.org" in nginx
    assert any("created the PyPI mirror" in line for line in lines)
    assert any("added extra-1.0-py3-none-any.whl" in line for line in lines)


def test_adding_again_adds_to_the_layer(tmp_path):
    from mmw.site.pypi_layer import add_pypi_packages
    root = tmp_path / "srv"
    home = H.init_root(root, name="main", set_id="s1", network="oak")
    add_pypi_packages(home, [_house(tmp_path, ("extra", "1.0"))])
    lines = add_pypi_packages(home, [_house(tmp_path, ("more", "3.0"), ("extra", "1.0"), name="second")])
    index = (root.resolve() / "pypi.org/simple/index.html").read_text()
    assert "extra" in index and "more" in index
    assert not any("created" in line for line in lines)
    assert any("already there: extra-1.0-py3-none-any.whl" in line for line in lines)


def test_a_different_file_of_the_same_name_is_not_overwritten(tmp_path):
    from mmw.site.pypi_layer import add_pypi_packages
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    first = make_wheel(tmp_path / "a", "extra", "1.0")
    add_pypi_packages(home, [first])
    lines = add_pypi_packages(home, [make_wheel(tmp_path / "b", "extra", "1.0", extra=b"changed")])
    assert (site_layer_dir(home, "pypi") / first.name).read_bytes() == first.read_bytes()
    assert any("extra-1.0-py3-none-any.whl" in line and "remove" in line for line in lines)


def test_a_later_bundle_joins_the_created_repository(second, tmp_path):  # noqa: F811
    from test_one_model_parity import bundle_network

    from mmw.site.apply import apply_bundle
    from mmw.site.pypi_layer import add_pypi_packages
    lab = second
    root = tmp_path / "srv"
    home = H.init_root(root, name="main", set_id="s1", network=lab.net.name)
    add_pypi_packages(home, [_house(tmp_path, ("extra", "1.0"))])
    b = bundle_network(lab.net, lab.cfg, lab.md, out_path=tmp_path / "b.tar", full=True)
    assert not b.errors, b.errors
    apply_bundle(home, str(b.out_path), say=lambda *a: None)
    with SiteDB(home) as db:
        (track,) = db.tracks("pypi")
        assert len(db.points(track.id)) == 2
    root = root.resolve()
    assert (root / "pypi.org/simple/pysocks/index.html").exists()      # the bundle's point is served
    assert "extra-1.0-py3-none-any.whl" in _page(root, "extra")        # and the drop still on top


# ── no needless work, no repeated warnings ───────────────────────────────────

def _count_hashing(monkeypatch):
    from mmw.site import pypi_layer
    calls = []
    real = pypi_layer.hashlib.blake2b

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(pypi_layer.hashlib, "blake2b", counting)
    return calls


def test_a_switch_does_not_rehash_unchanged_drops(far, tmp_path, monkeypatch):
    home, root = far
    _drop(home, make_wheel(tmp_path / "in", "extra", "1.0"), make_wheel(tmp_path / "in", "more", "2.0"))
    ops.relayer(home, "pypi")
    calls = _count_hashing(monkeypatch)
    ops.relayer(home, "pypi")
    newer = dict(UPSTREAM, **{"demo-1.1-py3-none-any.whl": ("demo", "1.1", b"newer-wheel" * 3)})
    adopt_provider_tree(home, _upstream_tree(tmp_path, "20261109T120000Z", newer, folder="up2"))
    assert calls == []
    assert "extra-1.0-py3-none-any.whl" in _page(root, "extra")


def test_a_changed_drop_is_hashed_again(far, tmp_path, monkeypatch):
    import os
    home, root = far
    wheel = make_wheel(tmp_path / "in", "extra", "1.0")
    _drop(home, wheel)
    ops.relayer(home, "pypi")
    dropped = site_layer_dir(home, "pypi") / wheel.name
    dropped.write_bytes(make_wheel(tmp_path / "in2", "extra", "1.0", extra=b"changed").read_bytes())
    st = dropped.stat()
    os.utime(dropped, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    ops.relayer(home, "pypi")
    sha = hashlib.sha256(dropped.read_bytes()).hexdigest()
    assert f"#sha256={sha}" in _page(root, "extra")


def test_adding_hashes_each_file_once(far, tmp_path, monkeypatch):
    from mmw.site.pypi_layer import add_pypi_packages
    home, root = far
    house = _house(tmp_path, ("extra", "1.0"), ("more", "2.0"))
    calls = _count_hashing(monkeypatch)
    add_pypi_packages(home, [house])
    assert len(calls) == 2
    assert "more-2.0-py3-none-any.whl" in _page(root, "more")


def test_already_served_is_said_once(far, tmp_path):
    home, root = far
    same = tmp_path / "copy" / "demo-1.0-py3-none-any.whl"
    same.parent.mkdir()
    same.write_bytes(UPSTREAM["demo-1.0-py3-none-any.whl"][2])
    _drop(home, same)
    first = ops.relayer(home, "pypi")
    again = ops.relayer(home, "pypi")
    assert any("already served" in w for w in first.warnings)
    assert not any("already served" in w for w in again.warnings)
