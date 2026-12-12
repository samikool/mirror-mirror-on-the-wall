"""A vscodeoffline artifacts directory read as a VS Code tree, then adopted
and served: assets at their gallery CDN paths, builds where mmw serves them,
and the gallery data the connected side would derive from the same objects."""
import json

import pytest
from test_provider_points import _sync_vscode, vs  # noqa: F401  (fixture)
from test_site_provider_tree import site  # noqa: F401  (fixture)
from test_vscode_review_fixes import _vs
from vscode_fakes import fake_asset_bytes
from vscodeoffline_tree import build, extension, make_tree, version

from mmw.core.pool import Pool
from mmw.providers.vscode import image as gallery_image
from mmw.providers.vscode import publish as vpub
from mmw.providers.vscode.provider import asset_repo_path
from mmw.site.provider_tree import adopt_provider_tree
from mmw.providers.vscode.vscodeoffline import find_vscodeoffline

SERVER_URL = ("https://vscode.download.prss.microsoft.com/dbazure/download/stable/"
              f"{'a' * 40}/vscode-server-linux-x64.tar.gz")
VSIX = "Microsoft.VisualStudio.Services.VSIXPackage"


def _tool(*versions):
    return extension("acme", "tool", list(versions))


def _catalog(tree):
    return json.loads(tree.generated["vscode-gallery/catalog.json"])


def _updates(tree):
    return json.loads(tree.generated["vscode-gallery/updates.json"])


def test_asset_paths_follow_the_original_asset_uri(tmp_path):
    v = version("acme", "tool", "1.0.0")
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(v)], [], updated=None))
    assert tree.repo == "vscode" and tree.source == "vscodeoffline"
    art = tmp_path / "artifacts" / "extensions" / "acme.tool" / "1.0.0"
    for f in v["files"]:
        served = asset_repo_path(v["assetUri"] + "/" + f["assetType"])
        assert served.startswith("acme.gallerycdn.vsassets.io/extensions/acme/tool/1.0.0/")
        assert tree.files[served] == art / f["assetType"]
    assert not tree.missing and not tree.warnings
    assert not any(k.startswith(".vscode-meta/") for k in [*tree.files, *tree.generated])
    assert set(tree.generated) == {f"vscode-gallery/{n}" for n in ("catalog.json", "updates.json", "gallery.py",
                                                                 "VSCODE.md")}


def test_target_platform_versions(tmp_path):
    linux = version("acme", "tool", "1.0.0", platform="linux-x64", stamp="222")
    win = version("acme", "tool", "1.0.0", platform="win32-x64", stamp="333")
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(linux, win)], [], updated=None))
    base = tmp_path / "artifacts" / "extensions" / "acme.tool" / "1.0.0"
    for v in (linux, win):
        served = asset_repo_path(f"{v['assetUri']}/{VSIX}")
        assert tree.files[served] == base / v["targetPlatform"] / VSIX
    assert "acme.gallerycdn.vsassets.io/extensions/acme/tool/1.0.0/222/" + VSIX in tree.files
    (entry,) = _catalog(tree)
    assert sorted(v["targetPlatform"] for v in entry["versions"]) == ["linux-x64", "win32-x64"]


def test_every_version_on_disk_comes_in(tmp_path):
    old, new = version("acme", "tool", "1.0.0"), version("acme", "tool", "2.0.0", stamp="2")
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(new), _tool(old)], [], updated=None))
    (entry,) = _catalog(tree)
    assert [v["version"] for v in entry["versions"]] == ["2.0.0", "1.0.0"]
    assert asset_repo_path(f"{old['assetUri']}/{VSIX}") in tree.files


def test_installers_map_to_served_builds(tmp_path):
    b = build("server-linux-x64", "stable", "a" * 40, SERVER_URL)
    tree = find_vscodeoffline(make_tree(tmp_path, [], [b], updated=None))
    served = asset_repo_path(SERVER_URL)
    assert served == f"vscode.download.prss.microsoft.com/dbazure/download/stable/{'a' * 40}/vscode-server-linux-x64.tar.gz"
    q = tmp_path / "artifacts" / "installers" / "server-linux-x64" / "stable"
    assert tree.files[served] == q / "vscode-1.100.0.tar.gz"
    assert tree.expected[served] == b["sha256hash"]
    entry = _updates(tree)["server-linux-x64"]["stable"]
    assert entry["latest"] == "a" * 40
    assert entry["builds"]["a" * 40]["url"] == SERVER_URL


def test_older_builds_on_disk_come_in(tmp_path):
    url_b = SERVER_URL.replace("a" * 40, "b" * 40)
    tree = find_vscodeoffline(make_tree(tmp_path, [], [
        build("server-linux-x64", "stable", "a" * 40, SERVER_URL, name="1.99.0", timestamp=1),
        build("server-linux-x64", "stable", "b" * 40, url_b, name="1.100.0", timestamp=2)], updated=None))
    entry = _updates(tree)["server-linux-x64"]["stable"]
    assert entry["latest"] == "b" * 40 and set(entry["builds"]) == {"a" * 40, "b" * 40}
    assert {asset_repo_path(SERVER_URL), asset_repo_path(url_b)} <= set(tree.files)


def test_builds_sharing_a_file_name_keep_only_the_newest(tmp_path):
    """Insider builds keep one name, so vscodeoffline overwrote the older
    build's file: only latest.json's build claims it."""
    url_b = SERVER_URL.replace("a" * 40, "b" * 40).replace("/stable/", "/insider/")
    url_a = SERVER_URL.replace("/stable/", "/insider/")
    art = make_tree(tmp_path, [], [
        build("server-linux-x64", "insider", "a" * 40, url_a, name="1.101.0-insider", timestamp=1),
        build("server-linux-x64", "insider", "b" * 40, url_b, name="1.101.0-insider", timestamp=2)], updated=None)
    q = art / "installers" / "server-linux-x64" / "insider"
    (q / "vscode-1.101.0-insider.tar.gz").write_bytes(fake_asset_bytes(url_b))     # the newer build's bytes
    tree = find_vscodeoffline(art)
    assert set(_updates(tree)["server-linux-x64"]["insider"]["builds"]) == {"b" * 40}
    assert asset_repo_path(url_b) in tree.files and asset_repo_path(url_a) not in tree.files
    assert asset_repo_path(url_a) not in tree.expected and not tree.missing
    assert any(f"{'a' * 40}.json" in w and "b" * 40 in w for w in tree.warnings), tree.warnings


def test_asset_path_follows_the_files_own_source(tmp_path):
    v = version("acme", "tool", "1.0.0")
    v["files"][1]["source"] = "https://acme.gallerycdn.vsassets.io/elsewhere/tool-1.0.0.vsix"
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(v)], [], updated=None))
    art = tmp_path / "artifacts" / "extensions" / "acme.tool" / "1.0.0"
    assert tree.files["acme.gallerycdn.vsassets.io/elsewhere/tool-1.0.0.vsix"] == art / VSIX
    assert asset_repo_path(f"{v['assetUri']}/{VSIX}") not in tree.files
    assert tree.files[asset_repo_path(v["files"][0]["source"])] == art / v["files"][0]["assetType"]


def test_missing_latest_build_is_missing(tmp_path):
    art = make_tree(tmp_path, [], [build("server-linux-x64", "stable", "a" * 40, SERVER_URL)], updated=None)
    (art / "installers/server-linux-x64/stable/vscode-1.100.0.tar.gz").unlink()
    tree = find_vscodeoffline(art)
    assert tree.missing == [asset_repo_path(SERVER_URL)]
    assert tree.expected[asset_repo_path(SERVER_URL)]


def test_malicious_list_is_served(tmp_path):
    art = make_tree(tmp_path, [_tool(version("acme", "tool", "1.0.0"))], [], updated=None)
    tree = find_vscodeoffline(art)
    assert tree.files["main.vscode-cdn.net/extensions/marketplace.json"] == art / "malicious.json"


def test_stamp_from_updated_json(tmp_path):
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(version("acme", "tool", "1.0.0"))], [],
                                        updated="2026-11-05T12:00:00.123456"))
    assert tree.stamp == "20261105T120000Z"


def test_the_parent_of_artifacts_is_found_too(tmp_path):
    make_tree(tmp_path, [_tool(version("acme", "tool", "1.0.0"))], [], updated=None)
    assert find_vscodeoffline(tmp_path).path == tmp_path / "artifacts"


def test_not_a_vscodeoffline_tree(tmp_path):
    assert find_vscodeoffline(tmp_path) is None
    (tmp_path / "dists" / "noble").mkdir(parents=True)
    (tmp_path / "dists" / "noble" / "Release").write_text("Suite: noble\n")
    assert find_vscodeoffline(tmp_path) is None


def test_malformed_json_skips_that_item_with_a_warning(tmp_path):
    art = make_tree(tmp_path, [_tool(version("acme", "tool", "1.0.0")),
                               extension("acme", "other", [version("acme", "other", "1.0.0")])],
                    [build("server-linux-x64", "stable", "a" * 40, SERVER_URL)], updated=None)
    for broken in ("extensions/acme.other/latest.json", "extensions/acme.other/1.0.0/extension.json",
                   "installers/server-linux-x64/stable/latest.json",
                   f"installers/server-linux-x64/stable/{'a' * 40}.json"):
        (art / broken).write_text("{not json")
    tree = find_vscodeoffline(art)
    assert [e["extensionName"] for e in _catalog(tree)] == ["tool"]
    assert _updates(tree) == {}
    for broken in ("extensions/acme.other/latest.json", "installers/server-linux-x64/stable/latest.json"):
        assert any(broken in w for w in tree.warnings), (broken, tree.warnings)


@pytest.mark.parametrize("bad", ["version", "platform", "assetType", "assetUri", "source"])
def test_escaping_names_are_skipped_with_a_warning(tmp_path, bad):
    good = version("acme", "tool", "1.0.0")
    v = version("acme", "tool", "2.0.0", platform="linux-x64")
    v.update({"version": "..", "targetPlatform": "linux-x64"} if bad == "version" else
             {"targetPlatform": "../../x"} if bad == "platform" else
             {"files": [{"assetType": "../../../escape", "source": "x"}]} if bad == "assetType" else
             {"assetUri": "https://acme.gallerycdn.vsassets.io/a/../../etc",      # no source: assetUri names it
              "files": [{"assetType": VSIX}]} if bad == "assetUri" else
             {"files": [{"assetType": VSIX, "source": "https://acme.gallerycdn.vsassets.io/a/../../etc"}]})
    art = make_tree(tmp_path / "ok", [_tool(good)], [], updated=None)
    obj = json.loads((art / "extensions/acme.tool/latest.json").read_text())
    obj["versions"].insert(0, v)
    (art / "extensions/acme.tool/latest.json").write_text(json.dumps(obj))
    tree = find_vscodeoffline(art)
    assert any("acme.tool" in w for w in tree.warnings), tree.warnings
    (entry,) = _catalog(tree)
    assert [x["version"] for x in entry["versions"]] == ["1.0.0"]
    root = art.resolve()
    assert all(p.resolve().is_relative_to(root) for p in tree.files.values())
    assert all(".." not in k.split("/") for k in tree.files)


def test_escaping_installer_names_are_skipped_with_a_warning(tmp_path):
    b = build("server-linux-x64", "stable", "a" * 40, SERVER_URL, name="../../x")
    art = make_tree(tmp_path, [], [], updated=None)
    q = art / "installers" / "server-linux-x64" / "stable"
    q.mkdir(parents=True)
    state = {**b, "updateurl": b.pop("url")}
    (q / "latest.json").write_text(json.dumps(state))
    tree = find_vscodeoffline(art)
    assert _updates(tree) == {} and not tree.missing
    assert any("server-linux-x64/stable/latest.json" in w for w in tree.warnings), tree.warnings


def test_gallery_matches_a_sync(tmp_path, vs, monkeypatch):  # noqa: F811
    """The same marketplace objects and builds, synced and read from a
    vscodeoffline tree, give the same catalog.json and updates.json."""
    vs.update_overrides["cli-alpine-x64"] = 204     # the update API has no CLI build: only the server syncs
    src = _vs(kinds=["extensions", "server"], platforms=["linux-x64"], qualities=["stable"])
    md = tmp_path / "m"
    units = _sync_vscode(md, src, vs, monkeypatch)
    with Pool(md, read_only=True) as pool:
        synced_catalog, _hosts = vpub.catalog_files(pool, units, tmp_path / "cache", recheck=True)
        synced_updates = vpub.updates(pool, units)
    catalog = json.loads(synced_catalog)
    assert catalog and synced_updates
    upstream = {**vs.catalog, **vs.all_versions}
    objects = []
    for entry in catalog:
        ident = f"{entry['publisher']['publisherName']}.{entry['extensionName']}".lower()
        objects.append({**upstream[ident], "versions": entry["versions"]})
    builds = [{**b, "identity": ident, "quality": quality}
              for ident, qualities in synced_updates.items() for quality, e in qualities.items()
              for b in e["builds"].values()]
    tree = find_vscodeoffline(make_tree(tmp_path / "vsco", objects, builds, updated=None))
    assert not tree.missing and not tree.warnings
    assert json.loads(tree.generated["vscode-gallery/catalog.json"]) == catalog
    # vscodeoffline keeps no `notes` from the update API's answer (its
    # VSCUpdateDefinition has no such attribute); no client reads it.
    for qualities in synced_updates.values():
        for e in qualities.values():
            for b in e["builds"].values():
                b.pop("notes", None)
    assert _updates(tree) == synced_updates


def test_standalone_without_gallery_image_warns_with_the_fix(site, tmp_path):  # noqa: F811
    home, root = site
    v = version("acme", "tool", "1.0.0")
    tree = find_vscodeoffline(make_tree(tmp_path / "vsco", [_tool(v)],
                                        [build("server-linux-x64", "stable", "a" * 40, SERVER_URL)],
                                        updated="2026-11-05T12:00:00"))
    result = adopt_provider_tree(home, tree)
    assert not result.refused and not result.incomplete
    assert (root / asset_repo_path(f"{v['assetUri']}/{VSIX}")).exists()
    assert (root / asset_repo_path(SERVER_URL)).exists()
    assert json.loads((root / "vscode-gallery/catalog.json").read_text())[0]["extensionName"] == "tool"
    text = "\n".join(result.lines)
    assert gallery_image.IMAGE in text and f"vscode-gallery/{gallery_image.TAR_NAME}" in text
    # nginx's own image does not stand in for the gallery's.
    (root / "nginx").mkdir(exist_ok=True)
    (root / "nginx" / "nginx-latest-linux-amd64.tar").write_bytes(b"nginx image")
    again = adopt_provider_tree(home, tree)
    assert f"vscode-gallery/{gallery_image.TAR_NAME}" in "\n".join(again.lines)
    (root / "vscode-gallery" / gallery_image.TAR_NAME).write_bytes(b"image")
    placed = adopt_provider_tree(home, tree)
    assert gallery_image.TAR_NAME not in "\n".join(placed.lines)


def test_stamp_accepts_a_trailing_z(tmp_path):
    tree = find_vscodeoffline(make_tree(tmp_path, [_tool(version("acme", "tool", "1.0.0"))], [],
                                        updated="2026-11-05T12:00:00Z"))
    assert tree.stamp == "20261105T120000Z" and not tree.warnings


def test_symlinks_are_not_adopted(site, tmp_path):  # noqa: F811
    home, srv = site
    v = version("acme", "tool", "1.0.0")
    art = make_tree(tmp_path / "vsco", [_tool(v), extension("acme", "other", [version("acme", "other", "1.0.0")])],
                    [build("server-linux-x64", "stable", "a" * 40, SERVER_URL)], updated=None)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"top secret")
    vsix = art / "extensions/acme.tool/1.0.0" / VSIX
    vsix.unlink()
    vsix.symlink_to(secret)
    installer = art / "installers/server-linux-x64/stable/vscode-1.100.0.tar.gz"
    installer.unlink()
    installer.symlink_to(secret)
    elsewhere = tmp_path / "elsewhere"
    (art / "extensions/acme.other").rename(elsewhere)
    (art / "extensions/acme.other").symlink_to(elsewhere, target_is_directory=True)
    tree = find_vscodeoffline(art)
    for rel in (f"extensions/acme.tool/1.0.0/{VSIX}", "installers/server-linux-x64/stable/vscode-1.100.0.tar.gz",
                "extensions/acme.other"):
        assert f"{rel}: a symlink — not adopted" in tree.warnings, tree.warnings
    real = art.resolve()
    assert all(not p.is_symlink() and p.resolve().is_relative_to(real) for p in tree.files.values())
    assert _catalog(tree) == []                     # acme.tool's only version lacks its VSIX; acme.other is a link
    adopt_provider_tree(home, tree)
    assert not (srv / asset_repo_path(f"{v['assetUri']}/{VSIX}")).exists()
    assert not (srv / asset_repo_path(SERVER_URL)).exists()


def test_a_version_missing_an_asset_is_left_out_of_the_catalog(site, tmp_path):  # noqa: F811
    home, srv = site
    old, new = version("acme", "tool", "1.0.0"), version("acme", "tool", "2.0.0", stamp="2")
    art = make_tree(tmp_path / "vsco", [_tool(new, old)], [], updated=None)
    (art / "extensions/acme.tool/1.0.0" / VSIX).unlink()
    tree = find_vscodeoffline(art)
    assert [v["version"] for v in _catalog(tree)[0]["versions"]] == ["2.0.0"]
    assert f"acme.tool@1.0.0: missing {VSIX} — this version not adopted" in tree.warnings, tree.warnings
    assert not tree.missing
    assert asset_repo_path(f"{new['assetUri']}/{VSIX}") in tree.files
    assert not any("/1.0.0/" in k for k in tree.files)
    result = adopt_provider_tree(home, tree)
    assert not result.incomplete and not result.refused
    served = json.loads((srv / "vscode-gallery/catalog.json").read_text())
    assert [v["version"] for v in served[0]["versions"]] == ["2.0.0"]
    assert (srv / asset_repo_path(f"{new['assetUri']}/{VSIX}")).exists()


def test_the_artifacts_dir_is_recorded_not_the_checkout(site, tmp_path):  # noqa: F811
    from mmw.site import adopt
    home, _srv = site
    checkout = tmp_path / "vscodeoffline"
    art = make_tree(checkout, [_tool(version("acme", "tool", "1.0.0"))], [], updated=None)
    (checkout / "docker-compose.yml").write_text("services: {}\n")
    tree = find_vscodeoffline(checkout)
    adopt_provider_tree(home, tree)
    assert [o.path for o in adopt.originals(home)] == [art.resolve()]


def test_adopting_into_a_bundle_repository_keeps_its_label_and_bases(site, tmp_path):  # noqa: F811
    from mmw.providers.vscode.publish import STATIC_HOSTS
    from mmw.site.db import SiteDB
    home, _srv = site
    bases = ["acme.gallerycdn.vsassets.io", "other.gallerycdn.vsassets.io", *STATIC_HOSTS]
    with SiteDB(home) as db:
        db.ensure_repo("vscode", "VS Code (oak)", bases)
    tree = find_vscodeoffline(make_tree(tmp_path / "vsco", [_tool(version("acme", "tool", "1.0.0"))], [],
                                        updated=None))
    adopt_provider_tree(home, tree)
    with SiteDB(home) as db:
        state = db.repo_state("vscode")
    assert state.label == "VS Code (oak)" and list(state.bases) == bases


def test_versions_listed_but_not_downloaded_are_counted_once(tmp_path):
    import shutil
    a = _tool(version("acme", "tool", "2.0.0", stamp="2"), version("acme", "tool", "1.0.0"))
    b = extension("acme", "other", [version("acme", "other", "3.0.0", stamp="3"), version("acme", "other", "2.0.0")])
    art = make_tree(tmp_path, [a, b], [], updated=None)
    shutil.rmtree(art / "extensions/acme.tool/1.0.0")
    shutil.rmtree(art / "extensions/acme.other/2.0.0")
    tree = find_vscodeoffline(art)
    lines = [w for w in tree.warnings if "not on disk" in w]
    assert lines == ["2 versions their descriptions list are not on disk (2 extensions) — "
                     "vscodeoffline downloads only some; those are not adopted"], tree.warnings


def test_a_top_level_folder_linked_elsewhere_is_followed_and_said(tmp_path):
    v = version("acme", "tool", "1.0.0")
    art = make_tree(tmp_path / "real", [_tool(v)], [], updated=None)
    mirror = tmp_path / "mirror" / "artifacts"
    mirror.mkdir(parents=True)
    (mirror / "extensions").symlink_to(art / "extensions")
    (mirror / "malicious.json").write_text('{"malicious": []}')
    tree = find_vscodeoffline(mirror)
    assert asset_repo_path(f"{v['assetUri']}/{VSIX}") in tree.files
    assert [w for w in tree.warnings if "link" in w] == [
        f"extensions is a link to {art / 'extensions'} — followed, as part of this mirror"]


def test_a_later_tree_with_a_new_gallery_host_is_served(site, tmp_path):  # noqa: F811
    from mmw.site.db import SiteDB
    home, root = site
    a = version("acme", "tool", "1.0.0")
    adopt_provider_tree(home, find_vscodeoffline(make_tree(tmp_path / "one", [_tool(a)], [], updated="2026-11-01T00:00:00Z")))
    b = version("beta", "lint", "2.0.0")
    later = make_tree(tmp_path / "two", [_tool(a), extension("beta", "lint", [b])], [], updated="2026-11-05T00:00:00Z")
    adopt_provider_tree(home, find_vscodeoffline(later))
    served = asset_repo_path(f"{b['assetUri']}/{VSIX}")
    assert (root / served).exists()
    with SiteDB(home) as db:
        assert served.split("/", 1)[0] in db.repo_state("vscode").bases
    conf = "\n".join(p.read_text() for p in (root / "nginx").rglob("*.conf"))
    assert "beta.gallerycdn.vsassets.io" in conf or "gallerycdn.vsassets.io" in conf
