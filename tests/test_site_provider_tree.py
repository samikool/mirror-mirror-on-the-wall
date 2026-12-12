"""A provider tree (PyPI or VS Code, read from another tool's layout) adopted
as a repository point: served, marked where it differs, kept when incomplete."""
import hashlib
import json
from pathlib import Path

import pytest
from test_one_model_parity import second  # noqa: F401  (fixture)
from test_one_model_parity import bundle_network
from test_provider_points import vs  # noqa: F401  (fixture)
from test_vscode_publish import docker  # noqa: F401  (fixture)

from mmw.providers.pypi import simple
from mmw.providers.pypi.records import Record
from mmw.site import adopt
from mmw.site import home as H
from mmw.site.db import SiteDB
from mmw.site.provider_tree import PROVIDER_BASES, ProviderTree, adopt_provider_tree, provider_bases

STAMP = "20261105T120000Z"
WHEEL = b"wheel-bytes" * 5
SDIST = b"sdist-bytes" * 7


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "srv"
    return H.init_root(root, name="main", set_id="s1", network="oak"), root.resolve()


def _record(project, version, filename, data):
    return Record(project=project, version=version, filename=filename,
                  url=f"https://files.pythonhosted.org/packages/ab/cd/{filename}",
                  sha256=hashlib.sha256(data).hexdigest(), size=len(data), requires_python=None,
                  yanked=False, metadata_sha256=None, upload_time="2026-11-01T00:00:00Z")


def _tree(tmp_path, **changes):
    src = tmp_path / "bandersnatch" / "web"
    files, recs = {}, {}
    for project, filename, data in (("demo", "demo-1.0-py3-none-any.whl", WHEEL), ("other", "other-2.0.tar.gz", SDIST)):
        rec = _record(project, filename.split("-")[1].removesuffix(".tar.gz"), filename, data)
        served = rec.url.removeprefix("https://")
        f = src / "packages" / "ab" / "cd" / filename
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        files[served], recs[served] = f, rec
    generated = simple.point_pages(set(recs), recs)
    fields = dict(repo="pypi", source="bandersnatch", path=src, stamp=STAMP, files=files,
                  expected={p: r.sha256 for p, r in recs.items()}, generated=generated, missing=[], warnings=[])
    fields.update(changes)
    return ProviderTree(**fields), recs


def _point(db, repo="pypi"):
    (track,) = db.tracks(repo)
    (point,) = db.points(track.id)
    return track, point


def test_provider_tree_becomes_a_point_and_is_served(site, tmp_path):
    home, root = site
    tree, recs = _tree(tmp_path)
    result = adopt_provider_tree(home, tree)
    assert not result.refused and not result.differs and not result.incomplete
    with SiteDB(home) as db:
        track, point = _point(db)
        assert track.name == "" and point.date[:8] == "20261105"
        known = json.loads(db.get_meta("foreign_mirrors"))
    for served in tree.files:
        assert (root / served).read_bytes() == tree.files[served].read_bytes()
    assert sorted(p.name for p in (root / "pypi-data/shards").glob("*.json.gz")) == \
        sorted(Path(k).name for k in tree.generated if k.startswith("pypi-data/shards/"))
    assert (root / "pypi.org/simple/demo/index.html").exists()
    assert known["pypi"][0]["provider"] == "pypi"


def test_mismatch_is_marked_not_refused(site, tmp_path):
    home, _root = site
    tree, recs = _tree(tmp_path)
    bad = next(p for p in tree.files if p.endswith(".whl"))
    tree.expected[bad] = hashlib.sha256(b"something else").hexdigest()
    result = adopt_provider_tree(home, tree)
    assert result.differs == {"pypi": 1}
    with SiteDB(home) as db:
        _track, point = _point(db)
        assert list(db.unmatched(point)) == [bad]


def test_missing_files_store_it_incomplete(site, tmp_path):
    home, _root = site
    tree, recs = _tree(tmp_path)
    gone = "files.pythonhosted.org/packages/ab/cd/gone-1.0.tar.gz"
    tree.missing.append(gone)
    tree.expected[gone] = hashlib.sha256(b"gone").hexdigest()
    assert adopt_provider_tree(home, tree).incomplete == {"pypi": 1}


def test_original_is_recorded(site, tmp_path):
    home, _root = site
    tree, _recs = _tree(tmp_path)
    adopt_provider_tree(home, tree)
    assert [o.path for o in adopt.originals(home)] == [tree.path]


def test_an_empty_tree_is_a_point_with_no_original(site, tmp_path):
    home, root = site
    tree, _recs = _tree(tmp_path, files={}, expected={}, generated={}, path=tmp_path / "none")
    adopt_provider_tree(home, tree)
    with SiteDB(home) as db:
        _point(db)
    assert adopt.originals(home) == []


def test_warnings_are_kept(site, tmp_path):
    home, _root = site
    tree, _recs = _tree(tmp_path, warnings=["a note"])
    assert any("a note" in line for line in adopt_provider_tree(home, tree).lines)


def test_bases_match_a_bundle_header(second, tmp_path):  # noqa: F811
    from mmw.core.publisher.manifest import iter_manifest_sized
    from mmw.site.apply import _read_manifest_member, members_of
    lab = second
    bundle = bundle_network(lab.net, lab.cfg, lab.md, out_path=tmp_path / "b.tar", full=True)
    assert not bundle.errors, bundle.errors
    gen = members_of(str(bundle.out_path))
    try:
        _read_manifest_member(gen, tmp_path / "manifest.jsonl")
    finally:
        gen.close()
    header, rows = iter_manifest_sized(tmp_path / "manifest.jsonl")
    paths = [row[0] for row in rows]
    for repo in ("pypi", "vscode"):
        assert provider_bases(repo, paths) == header.points[repo]["bases"]
    assert len(header.points["vscode"]["bases"]) > len(PROVIDER_BASES["vscode"])   # a gallery host came too
