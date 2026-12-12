"""A bandersnatch mirror read as a PyPI tree, then adopted and served."""
import gzip
import json

import pytest
from bandersnatch_tree import make_tree, package_path, sha
from test_site_provider_tree import site  # noqa: F401  (fixture)

from mmw.providers.pypi.bandersnatch import HASH_INDEX_MESSAGE, find_bandersnatch
from mmw.site.provider_tree import adopt_provider_tree

WHEEL = b"wheel-bytes" * 5
SDIST = b"sdist-bytes" * 7
PROJECTS = {"Demo": [("demo-1.0-py3-none-any.whl", WHEEL), ("demo-1.0.tar.gz", SDIST)]}
SERVED = "files.pythonhosted.org/packages/" + package_path("demo-1.0-py3-none-any.whl", WHEEL)


def _entries(tree):
    out = {}
    for key, raw in tree.generated.items():
        if key.startswith("pypi-data/shards/"):
            for project in json.loads(gzip.decompress(raw))["projects"].values():
                out.update({f["filename"]: f for f in project["files"]})
    return out


def test_detects_and_maps_paths(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS))
    assert tree.repo == "pypi" and tree.source == "bandersnatch"
    assert tree.files[SERVED].read_bytes() == WHEEL
    assert tree.stamp == "20231114T221320Z"
    assert tree.expected[SERVED] == sha(WHEEL) and not tree.missing


def test_records_from_json(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS, requires_python=">=3.9",
                                       yanked={"demo-1.0.tar.gz": "broken"}))
    e = _entries(tree)
    assert e["demo-1.0-py3-none-any.whl"]["requires_python"] == ">=3.9"
    assert e["demo-1.0.tar.gz"]["yanked"] == "broken" and e["demo-1.0-py3-none-any.whl"]["yanked"] is False
    assert e["demo-1.0.tar.gz"]["upload_time"] == "2026-10-01T08:00:00.000000Z"


def test_records_from_html_only(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS, json=False, requires_python=">=3.8,<4",
                                       yanked={"demo-1.0.tar.gz": ""}))
    e = _entries(tree)
    assert e["demo-1.0-py3-none-any.whl"]["sha256"] == sha(WHEEL)
    assert e["demo-1.0-py3-none-any.whl"]["requires_python"] == ">=3.8,<4"
    assert e["demo-1.0.tar.gz"]["yanked"] is True
    assert e["demo-1.0-py3-none-any.whl"]["metadata"] == sha(b"Metadata-Version: 2.1\nName: Demo\n")


def test_json_only_simple_adopts(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS, json=False, html=False, v1_json=True))
    assert tree.expected[SERVED] == sha(WHEEL)
    assert _entries(tree)["demo-1.0.tar.gz"]["sha256"] == sha(SDIST)


def test_hash_index_is_named_not_guessed(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, hash_index=True)
    with pytest.raises(ValueError) as err:
        find_bandersnatch(root)
    assert str(err.value) == ("bandersnatch hash-index trees aren't recognised — re-run bandersnatch "
                              "without hash-index, or serve web/simple through its rewrite rules")
    assert HASH_INDEX_MESSAGE == str(err.value)


def test_metadata_files_come_along(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS))
    assert SERVED + ".metadata" in tree.files
    assert _entries(tree)["demo-1.0-py3-none-any.whl"]["metadata"]
    assert _entries(tree)["demo-1.0.tar.gz"]["metadata"] is None


def test_missing_file_is_reported(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS)
    (root / "web/packages" / package_path("demo-1.0.tar.gz", SDIST)).unlink()
    tree = find_bandersnatch(root)
    assert tree.missing == ["files.pythonhosted.org/packages/" + package_path("demo-1.0.tar.gz", SDIST)]


def test_unparsable_name_is_skipped_with_a_warning(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", {"junk": [("notapackage.bin", b"x")]}, json=False))
    assert any("notapackage.bin" in w for w in tree.warnings) and not _entries(tree)


def test_not_a_bandersnatch_tree(tmp_path):
    from apt_tree import make_tree as apt
    assert find_bandersnatch(apt(tmp_path / "apt")) is None
    (tmp_path / "empty").mkdir()
    assert find_bandersnatch(tmp_path / "empty") is None


def test_adopt_serves_pip_pages(site, tmp_path):  # noqa: F811
    home, root = site
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS))
    result = adopt_provider_tree(home, tree)
    assert not result.refused and not result.differs and not result.incomplete
    page = (root / "pypi.org/simple/demo/index.html").read_text()
    assert f"https://{SERVED}#sha256={sha(WHEEL)}" in page
    assert (root / SERVED).read_bytes() == WHEEL


def test_unlisted_files_are_warned_about_once(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS)
    for n in ("a.whl", "b.whl"):
        (root / "web/packages/ab/cd" / n).parent.mkdir(parents=True, exist_ok=True)
        (root / "web/packages/ab/cd" / n).write_bytes(b"x")
    tree = find_bandersnatch(root)
    assert [w for w in tree.warnings if "named by no index" in w] == [
        "2 file(s) under web/packages are named by no index — served, but on no page"]
    assert not [w for w in find_bandersnatch(make_tree(tmp_path / "ok", PROJECTS)).warnings
                if "no index" in w]


def test_corrupt_json_falls_back_with_a_warning(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS)
    (root / "web/json/Demo").write_text("{not json")
    tree = find_bandersnatch(root)
    assert any("web/json/Demo" in w and "fell back" in w for w in tree.warnings)
    assert _entries(tree)["demo-1.0.tar.gz"]["sha256"] == sha(SDIST)


def test_href_leaving_packages_is_skipped(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, json=False)
    page = root / "web/simple/Demo/index.html"
    page.write_text('<a href="../../packages/../../x-1.0-py3-none-any.whl#sha256=' + "0" * 64 + '">x-1.0-py3-none-any.whl</a>')
    tree = find_bandersnatch(root)
    assert any("x-1.0-py3-none-any.whl" in w and "leaves packages/" in w for w in tree.warnings)
    assert all(k.startswith("files.pythonhosted.org/packages/") and ".." not in k.split("/")
               for k in [*tree.files, *tree.missing, *tree.expected])


def test_symlinks_are_not_adopted(site, tmp_path):  # noqa: F811
    home, srv = site
    root = make_tree(tmp_path / "bs", PROJECTS)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"top secret")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "other-1.0.tar.gz").write_bytes(b"outside")
    leak = root / "web/packages/zz/zz/leak.tar.gz"
    leak.parent.mkdir(parents=True)
    leak.symlink_to(secret)
    (root / "web/packages/yy").symlink_to(outside, target_is_directory=True)
    tree = find_bandersnatch(root)
    assert "web/packages/zz/zz/leak.tar.gz: a symlink — not adopted" in tree.warnings
    assert "web/packages/yy: a symlink — not adopted" in tree.warnings
    real = root.resolve()
    assert all(not p.is_symlink() and p.resolve().is_relative_to(real) for p in tree.files.values())
    adopt_provider_tree(home, tree)
    assert not (srv / "files.pythonhosted.org/packages/zz/zz/leak.tar.gz").exists()
    assert not (srv / "files.pythonhosted.org/packages/yy/other-1.0.tar.gz").exists()


def test_files_come_from_the_served_index_and_json_only_enriches_them(site, tmp_path):  # noqa: F811
    """bandersnatch's release-file filters can leave web/json naming files
    the served index leaves out (and never downloaded): those are not
    missing, and the point is complete."""
    home, srv = site
    root = make_tree(tmp_path / "bs", PROJECTS)
    sdist = "files.pythonhosted.org/packages/" + package_path("demo-1.0.tar.gz", SDIST)
    page = root / "web/simple/Demo/index.html"
    page.write_text("\n".join(line for line in page.read_text().splitlines() if "demo-1.0.tar.gz" not in line))
    (root / "web/packages" / package_path("demo-1.0.tar.gz", SDIST)).unlink()
    tree = find_bandersnatch(root)
    assert not tree.missing and sdist not in tree.expected
    e = _entries(tree)
    assert list(e) == ["demo-1.0-py3-none-any.whl"]
    assert e["demo-1.0-py3-none-any.whl"]["upload_time"] == "2026-10-01T08:00:00.000000Z"   # from web/json
    assert e["demo-1.0-py3-none-any.whl"]["size"] == len(WHEEL)
    result = adopt_provider_tree(home, tree)
    assert not result.incomplete and not result.refused
    assert "demo-1.0.tar.gz" not in (srv / "pypi.org/simple/demo/index.html").read_text()


def test_json_urls_are_never_read(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS)
    raw = json.loads((root / "web/json/Demo").read_text())
    raw["releases"] = {"1.0": [dict(u) for u in raw["urls"] if u["filename"] != "demo-1.0.tar.gz"]}
    for u in raw["urls"]:
        u["upload_time_iso_8601"] = "1999-01-01T00:00:00Z"
    (root / "web/json/Demo").write_text(json.dumps(raw))
    e = _entries(find_bandersnatch(root))
    assert e["demo-1.0-py3-none-any.whl"]["upload_time"] == "2026-10-01T08:00:00.000000Z"
    assert e["demo-1.0.tar.gz"]["upload_time"] is None


# ── the minors left after 1.5.11 ─────────────────────────────────────────────

def _page_of(root, project="Demo"):
    return root / "web/simple" / project / "index.html"


def test_non_file_anchors_are_ignored_quietly(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, json=False)
    page = _page_of(root)
    page.write_text(page.read_text().replace(
        "<body>", '<body><a href="../">Up</a><a href="/simple/">All projects</a><a href="#top">top</a>'))
    tree = find_bandersnatch(root)
    assert not [w for w in tree.warnings if "skipped" in w], tree.warnings
    assert set(_entries(tree)) == {"demo-1.0-py3-none-any.whl", "demo-1.0.tar.gz"}


def test_a_skipped_indexed_file_is_not_also_counted_unlisted(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, json=False)
    notes = root / "web/packages/ab/cd/notes.txt"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_bytes(b"hi")
    page = _page_of(root)
    page.write_text(page.read_text().replace(
        "<body>", f'<body><a href="../../packages/ab/cd/notes.txt#sha256={sha(b"hi")}">notes.txt</a>'))
    tree = find_bandersnatch(root)
    assert any("notes.txt" in w and "not a wheel or sdist" in w for w in tree.warnings)
    assert not [w for w in tree.warnings if "named by no index" in w], tree.warnings


def test_metadata_files_are_not_unlisted_nor_projects_files(tmp_path):
    tree = find_bandersnatch(make_tree(tmp_path / "bs", PROJECTS))
    assert SERVED + ".metadata" in tree.files
    assert not any(name.endswith(".metadata") for name in _entries(tree))
    assert not [w for w in tree.warnings if "no index" in w]


def test_v1_json_wins_over_html_when_both_are_there(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, json=False, v1_json=True, requires_python=">=3.11")
    page = _page_of(root)
    page.write_text(page.read_text().replace("&gt;=3.11", "&gt;=2.7"))
    assert _entries(find_bandersnatch(root))["demo-1.0.tar.gz"]["requires_python"] == ">=3.11"


def test_no_status_file_dates_by_the_newest_package(tmp_path):
    import os
    root = make_tree(tmp_path / "bs", PROJECTS)
    (root / "status").unlink()
    for f in (root / "web/packages").rglob("*"):
        if f.is_file():
            os.utime(f, (1_600_000_000, 1_600_000_000))
    newest = root / "web/packages" / package_path("demo-1.0.tar.gz", SDIST)
    os.utime(newest, (1_650_000_000, 1_650_000_000))
    assert find_bandersnatch(root).stamp == "20220415T052000Z"


def test_an_href_outside_packages_finds_its_file_by_name(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, json=False)
    page = _page_of(root)
    rel = package_path("demo-1.0.tar.gz", SDIST)
    page.write_text(page.read_text().replace(f"../../packages/{rel}", "https://mirror.example/files/demo-1.0.tar.gz"))
    tree = find_bandersnatch(root)
    served = "files.pythonhosted.org/packages/" + rel
    assert served in tree.files and served not in tree.missing
    assert _entries(tree)["demo-1.0.tar.gz"]["url"] == f"https://{served}"


def test_the_web_directory_itself_can_be_given(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS)
    tree = find_bandersnatch(root / "web")
    assert SERVED in tree.files and tree.stamp == "20231114T221320Z"


def test_json_enriches_what_the_served_index_leaves_out(tmp_path):
    root = make_tree(tmp_path / "bs", PROJECTS, requires_python=">=3.9", yanked={"demo-1.0.tar.gz": "broken"})
    page = _page_of(root)
    page.write_text(page.read_text().replace(' data-requires-python="&gt;=3.9"', "")
                    .replace('data-yanked="broken"', 'data-yanked=""'))
    e = _entries(find_bandersnatch(root))
    assert e["demo-1.0-py3-none-any.whl"]["requires_python"] == ">=3.9"   # from web/json
    assert e["demo-1.0.tar.gz"]["yanked"] == "broken"                      # the index yanks it; json says why


def test_a_top_level_folder_linked_elsewhere_is_followed_and_said(tmp_path):
    real = make_tree(tmp_path / "real", PROJECTS)
    mirror = tmp_path / "mirror"
    (mirror / "web").mkdir(parents=True)
    for name in ("simple", "json"):
        (mirror / "web" / name).symlink_to(real / "web" / name, target_is_directory=True)
    (mirror / "web" / "packages").symlink_to(real / "web" / "packages", target_is_directory=True)
    tree = find_bandersnatch(mirror)
    assert SERVED in tree.files
    links = [w for w in tree.warnings if "is a link to" in w]
    assert links == [f"web/{n} is a link to {real / 'web' / n} — followed, as part of this mirror"
                     for n in ("json", "packages", "simple")], tree.warnings
