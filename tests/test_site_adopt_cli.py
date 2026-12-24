"""`mmw site adopt PATH`: report what is found, grouped by suite; ask where
each group goes and how to check it; adopt; `site status` says what wasn't
checked."""
import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.site import home as H
from mmw.site import recents

from apt_tree import make_tree
from test_site_adopt import _ring, upstream  # noqa: F401


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "srv"
    H.init_root(root, name="main", set_id="s1", network="oak")
    return root.resolve()


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *args])


def test_cli_adopt_reports_and_adopts(site, tmp_path):
    make_tree(tmp_path / "www" / "debian", day=1)
    make_tree(tmp_path / "www" / "debian-new", day=2, packages={"hello_2.0_amd64.deb": b"two"})
    r = run("adopt", str(tmp_path / "www"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert "Found 2 trees of Debian bookworm" in r.output
    assert "2026-11-01" in r.output and "2026-11-02" in r.output and "signatures not checked" in r.output
    assert (site / "deb.debian.org/debian/pool/main/h/hello/hello_2.0_amd64.deb").exists()
    st = run("status", "--root", str(site))
    assert "signature not checked" in st.output


def test_cli_needs_as_for_a_new_repository(site, tmp_path):
    make_tree(tmp_path / "t")
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--unverified", "--yes")
    assert r.exit_code == 1 and "--as HOST/PATH" in r.output


def test_cli_no_key_adopts_and_says_signatures_are_not_checked(site, tmp_path, monkeypatch):
    make_tree(tmp_path / "t")
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian", "--yes")
    assert r.exit_code == 0, r.output
    assert "signatures not checked — mmw site check-signatures checks them later" in r.output
    assert (site / "deb.debian.org/debian/dists/bookworm/Release").exists()


def test_cli_a_differing_file_is_adopted_and_marked(site, tmp_path):
    root = make_tree(tmp_path / "t", packages={"hello_1.0_amd64.deb": b"h" * 40})
    (root / "pool/main/h/hello/hello_1.0_amd64.deb").write_bytes(b"damaged")
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian", "--yes")
    assert r.exit_code == 0, r.output
    assert "1 file differs from their Release — adopted as they are, marked" in r.output
    assert "differs from its Release" in r.output


def test_cli_release_and_inrelease_differ_is_a_warning(site, tmp_path, upstream):  # noqa: F811
    root = make_tree(tmp_path / "t", sign_with=(upstream, "up"))
    rel = root / "dists/bookworm/Release"
    rel.write_bytes(rel.read_bytes() + b"Edited: yes\n")
    key = tmp_path / "up.asc"
    key.write_text(upstream.public_armor("up"))
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--key", str(key), "--yes")
    assert r.exit_code == 0, r.output
    assert "Release and InRelease differ — adopted both; apt reads InRelease" in r.output


def test_cli_unverified_is_hidden_but_still_accepted(site, tmp_path):
    assert "--unverified" not in run("adopt", "--help").output
    make_tree(tmp_path / "t")
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--unverified", "--yes")
    assert r.exit_code == 0, r.output


def test_cli_with_a_key_verifies(site, tmp_path, upstream):  # noqa: F811
    make_tree(tmp_path / "t", sign_with=(upstream, "up"))
    key = tmp_path / "up.asc"
    key.write_text(upstream.public_armor("up"))
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--key", str(key), "--yes")
    assert r.exit_code == 0, r.output
    assert "verified" in r.output and "signature not checked" not in run("status", "--root", str(site)).output


def test_cli_dry_run_changes_nothing(site, tmp_path):
    make_tree(tmp_path / "t")
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--unverified", "--dry-run")
    assert r.exit_code == 0, r.output
    assert not (site / "deb.debian.org").exists()


def test_cli_strays_are_listed(site, tmp_path):
    make_tree(tmp_path / "t", extra={"pool/main/o/old/old_1_amd64.deb": b"o", "project/trace/x": b"t"})
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert "adopted as they are: 1 pool file(s) no index names, 1 other file(s)" in r.output


def test_cli_nothing_found(site, tmp_path):
    (tmp_path / "empty").mkdir()
    r = run("adopt", str(tmp_path / "empty"), "--root", str(site))
    assert r.exit_code == 1 and "nothing mmw can adopt under" in r.output


def test_cli_check_signatures(site, tmp_path, upstream):  # noqa: F811
    make_tree(tmp_path / "t", sign_with=(upstream, "up"))
    run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian", "--unverified", "--yes")
    key = tmp_path / "up.asc"
    key.write_text(upstream.public_armor("up"))
    r = run("check-signatures", "--root", str(site), "--key", str(key))
    assert r.exit_code == 0 and "verified" in r.output, r.output
    assert "signature not checked" not in run("status", "--root", str(site)).output


def test_repos_lists_the_marks_under_the_repository(site, tmp_path, upstream):  # noqa: F811
    make_tree(tmp_path / "a", day=1)                                     # no key: not checked
    r = run("adopt", str(tmp_path / "a"), "--root", str(site), "--as", "deb.debian.org/debian", "--yes")
    assert r.exit_code == 0, r.output
    b = make_tree(tmp_path / "b", day=2, sign_with=(upstream, "up"),
                  packages={"hello_1.0_amd64.deb": b"h" * 40})
    (b / "pool/main/h/hello/hello_1.0_amd64.deb").write_bytes(b"damaged")
    key = tmp_path / "other.asc"
    key.write_text(upstream.public_armor("other"))                       # not the signer: bad
    r = run("adopt", str(tmp_path / "b"), "--root", str(site), "--as", "deb.debian.org/debian",
            "--key", str(key), "--yes")
    assert r.exit_code == 0, r.output
    out = run("status", "--root", str(site)).output
    assert "signature not checked: bookworm 2026-11-01" in out
    assert "signature bad: bookworm 2026-11-02" in out
    assert "differs from its Release: bookworm 2026-11-02 (1 file) — a clean copy of the same Release replaces them" in out


def test_cli_md5_only_entries_are_adopted_as_they_are(site, tmp_path):
    import hashlib
    root = make_tree(tmp_path / "t", packages={"hello_1.0_amd64.deb": b"h" * 40, "old_1.0_amd64.deb": b"o" * 9})
    ix = root / "dists/bookworm/main/binary-amd64/Packages"
    text = ix.read_text()
    new = text.replace(f"SHA256: {hashlib.sha256(b'o' * 9).hexdigest()}", f"MD5sum: {hashlib.md5(b'o' * 9).hexdigest()}")
    ix.write_text(new)
    (ix.parent / "Packages.gz").unlink()
    rel = root / "dists/bookworm/Release"
    rel.write_text(rel.read_text().replace(
        f"{hashlib.sha256(text.encode()).hexdigest()} {len(text.encode())} main/binary-amd64/Packages",
        f"{hashlib.sha256(new.encode()).hexdigest()} {len(new.encode())} main/binary-amd64/Packages"))
    r = run("adopt", str(tmp_path / "t"), "--root", str(site), "--as", "deb.debian.org/debian", "--yes")
    assert r.exit_code == 0, r.output
    assert "adopted as they are: 1 index entry with no SHA256 (MD5 only)" in r.output
    assert "not adopted: 1 index" not in r.output


# ── PyPI and VS Code trees other tools laid out ──────────────────────────────

WHEEL = b"wheel-bytes" * 5
PROJECTS = {"Demo": [("demo-1.0-py3-none-any.whl", WHEEL)]}


def _vscodeoffline(at):
    from vscodeoffline_tree import extension, make_tree as make_vsco, version
    return make_vsco(at, [extension("acme", "tool", [version("acme", "tool", "1.0.0")])], [],
                     updated="2026-11-05T12:00:00")


def test_cli_adopts_a_bandersnatch_mirror(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    make_bs(tmp_path / "bs", PROJECTS)
    r = run("adopt", str(tmp_path / "bs"), "--root", str(site), "--yes")
    assert r.exit_code == 0, r.output
    assert "PyPI (bandersnatch)" in r.output and "2 files" in r.output     # the wheel and its .metadata
    assert "demo-1.0-py3-none-any.whl" in (site / "pypi.org/simple/demo/index.html").read_text()


def test_cli_dry_run_lists_provider_trees(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site.db import SiteDB
    both = tmp_path / "both"
    make_bs(both, PROJECTS)
    _vscodeoffline(both)
    r = run("adopt", str(both), "--root", str(site), "--dry-run")
    assert r.exit_code == 0, r.output
    assert "PyPI (bandersnatch)" in r.output and "VS Code (vscodeoffline)" in r.output
    assert not (site / "pypi.org").exists() and not (site / "vscode-gallery").exists()
    with SiteDB(H.root_home(site)) as db:
        assert not db.repo_states()


def test_cli_adopts_both_kinds_found_under_one_folder(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    make_bs(tmp_path / "www" / "pypi", PROJECTS)
    _vscodeoffline(tmp_path / "www" / "vscode")
    r = run("adopt", str(tmp_path / "www"), "--root", str(site), "--yes")
    assert r.exit_code == 0, r.output
    assert (site / "pypi.org/simple/demo/index.html").exists()
    assert (site / "vscode-gallery/catalog.json").exists()
    adopted = run("adopted", "--root", str(site)).output
    assert str((tmp_path / "www" / "pypi").resolve()) in adopted


def test_cli_on_an_empty_machine(tmp_path, monkeypatch):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site import adopt
    from mmw.site.mset import root_at
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    bs = make_bs(tmp_path / "bs", PROJECTS).resolve()
    r = run("adopt", str(bs), "--yes")
    assert r.exit_code == 0, r.output
    found = root_at(str(bs))
    assert found is not None and found.info.network is None
    assert (bs / "pypi.org/simple/demo/index.html").exists()
    assert (bs / "web/simple/Demo/index.html").exists()          # the tree itself is untouched
    assert not adopt.originals(found.home)                       # it is what's served: never offered for removal
    assert "removing it frees" not in run("adopted", "--root", str(bs)).output


def test_nothing_recognised_names_every_kind(site, tmp_path):
    (tmp_path / "empty").mkdir()
    r = run("adopt", str(tmp_path / "empty"), "--root", str(site))
    assert r.exit_code == 1
    for marker in ("dists/*/Release", ".mmw/manifest.jsonl", "web/simple", "web/packages",
                   "extensions/", "installers/"):
        assert marker in r.output, (marker, r.output)
    assert "the folder that holds them" in r.output


def test_a_hash_index_tree_says_why(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.providers.pypi.bandersnatch import HASH_INDEX_MESSAGE
    make_bs(tmp_path / "bs", PROJECTS, hash_index=True)
    r = run("adopt", str(tmp_path / "bs"), "--root", str(site), "--yes")
    assert r.exit_code == 1 and HASH_INDEX_MESSAGE in r.output.replace("\n", " "), r.output
    assert r.output.startswith("found, but not readable:"), r.output


def test_a_provider_tree_joins_its_repository_in_another_root(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site import ops
    from mmw.site.db import SiteDB
    from mmw.site.mset import open_set
    recents.remember(str(site))
    second = tmp_path / "second"
    ops.add_root(open_set(), str(second))
    make_bs(tmp_path / "bs1", PROJECTS, mtime=1_700_000_000)
    make_bs(tmp_path / "bs2", {"Demo": [("demo-2.0.tar.gz", b"two")]}, mtime=1_700_100_000)
    r = run("adopt", str(tmp_path / "bs1"), "--root", str(second), "--yes")
    assert r.exit_code == 0, r.output
    r = run("adopt", str(tmp_path / "bs2"), "--root", str(site), "--yes")      # names the other root
    assert r.exit_code == 0, r.output
    assert "already here" in r.output
    with SiteDB(H.root_home(site)) as db:
        assert db.repo_state("pypi") is None                                    # no second PyPI
    with SiteDB(H.root_home(second.resolve())) as db:
        (track,) = db.tracks("pypi")
        assert len(db.points(track.id)) == 2


def test_as_is_for_apt_trees_only(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    make_bs(tmp_path / "bs", PROJECTS)
    r = run("adopt", str(tmp_path / "bs"), "--root", str(site), "--as", "x.example/pypi", "--dry-run")
    assert r.exit_code == 0, r.output
    assert "--as applies to APT trees; PyPI and VS Code serve at their own hosts" in r.output


def test_trees_inside_the_new_mirror_are_not_recorded_for_removal(tmp_path, monkeypatch):
    """An empty machine, a folder holding pypi/ and vscode/: the folder
    becomes the mirror, so the trees are inside it — never recorded as
    removable (removing a tree inside a root is refused), and not called so."""
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site import adopt
    from mmw.site.mset import root_at
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    www = (tmp_path / "www").resolve()
    make_bs(www / "pypi", PROJECTS)
    _vscodeoffline(www / "vscode")
    r = run("adopt", str(www), "--yes")
    assert r.exit_code == 0, r.output
    found = root_at(str(www))
    assert (www / "pypi.org/simple/demo/index.html").exists() and (www / "vscode-gallery/catalog.json").exists()
    assert adopt.originals(found.home) == []
    assert "remove the adopted trees yourself" not in r.output
    for tree in (www / "pypi", www / "vscode" / "artifacts"):
        assert f"{tree} is inside the mirror at {www}: kept as it is, not offered for removal" in r.output, r.output


def test_an_apt_walk_does_not_enter_a_provider_tree(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    www = tmp_path / "www"
    make_tree(www / "debian", day=1)
    bs = make_bs(www / "pypi", PROJECTS)
    planted = make_tree(bs / "web" / "packages" / "aa", day=2)       # an APT-looking folder among the packages
    vsco = _vscodeoffline(www / "vscode")
    make_tree(vsco / "extensions" / "acme.tool" / "1.0.0" / "x", day=3)
    r = run("adopt", str(www), "--root", str(site), "--as", "deb.debian.org/debian", "--unverified", "--dry-run")
    assert r.exit_code == 0, r.output
    assert "Found 1 tree of Debian bookworm" in r.output, r.output
    assert str(www / "debian") in r.output and str(planted) not in r.output and "acme.tool/1.0.0/x" not in r.output


def test_dry_run_says_what_a_missing_extension_asset_comes_to(site, tmp_path):
    vsco = _vscodeoffline(tmp_path / "vsco")
    (vsco / "extensions/acme.tool/1.0.0/Microsoft.VisualStudio.Services.VSIXPackage").unlink()
    r = run("adopt", str(tmp_path / "vsco"), "--root", str(site), "--dry-run")
    assert r.exit_code == 0, r.output
    assert "acme.tool@1.0.0: missing Microsoft.VisualStudio.Services.VSIXPackage — this version not adopted" \
        in r.output, r.output
    assert "stored incomplete" not in r.output


def test_one_tree_failing_its_check_never_stops_the_others(site, tmp_path, monkeypatch):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site import provider_tree
    both = tmp_path / "both"
    make_bs(both, PROJECTS)
    _vscodeoffline(both)
    real = provider_tree.check_provider_tree

    def failing(tree, progress=None):
        if tree.repo == "pypi":
            raise OSError("web/packages/ab/cd/x.whl: Input/output error")
        return real(tree, progress)
    monkeypatch.setattr(provider_tree, "check_provider_tree", failing)
    r = run("adopt", str(both), "--root", str(site), "--yes")
    assert "Input/output error" in r.output and "not adopted" in r.output, r.output
    assert (site / "vscode-gallery/catalog.json").exists()            # the other tree still came in
    assert not (site / "pypi.org").exists()
    assert r.exit_code == 1                                            # something was left out: said in the code


def test_two_bandersnatch_mirrors_of_one_date_both_come_in(site, tmp_path):
    from bandersnatch_tree import make_tree as make_bs
    from mmw.site.db import SiteDB
    top = tmp_path / "mirrors"
    make_bs(top / "one", PROJECTS)
    make_bs(top / "two", {"Other": [("other-2.0.tar.gz", b"other-sdist" * 3)]})   # the same status time
    r = run("adopt", str(top), "--root", str(site), "--yes")
    assert r.exit_code == 0, r.output
    assert "refused" not in r.output, r.output
    assert (site / "pypi.org/simple/demo/index.html").exists()
    assert (site / "pypi.org/simple/other/index.html").exists()
    with SiteDB(H.root_home(site)) as db:
        assert [len(db.points(t.id)) for t in db.tracks("pypi")] == [1]   # one date: one point, both mirrors


def test_two_vscodeoffline_mirrors_make_one_gallery(site, tmp_path):
    import json
    from vscodeoffline_tree import extension, make_tree as make_vsco, version
    from mmw.site import adopt
    top = tmp_path / "mirrors"
    make_vsco(top / "a", [extension("acme", "tool", [version("acme", "tool", "1.0.0")])], [], updated=None)
    make_vsco(top / "b", [extension("beta", "lint", [version("beta", "lint", "2.0.0")])], [], updated=None)
    r = run("adopt", str(top), "--root", str(site), "--yes")
    assert r.exit_code == 0, r.output
    assert "2 mirrors: a/artifacts, b/artifacts" in r.output, r.output
    names = sorted(e["extensionName"] for e in json.loads((site / "vscode-gallery/catalog.json").read_text()))
    assert names == ["lint", "tool"]
    assert sorted(o.path for o in adopt.originals(H.root_home(site))) == [top / "a/artifacts", top / "b/artifacts"]


def test_warnings_of_several_mirrors_say_which(tmp_path):
    from vscodeoffline_tree import extension, make_tree as make_vsco, version
    from mmw.site.provider_tree import find_provider_trees
    top = tmp_path / "mirrors"
    make_vsco(top / "a", [extension("acme", "tool", [version("acme", "tool", "1.0.0")])], [], updated=None)
    make_vsco(top / "b", [extension("beta", "lint", [version("beta", "lint", "2.0.0")])], [], updated=None)
    (top / "b/artifacts/extensions/beta.lint/9.9.9").mkdir()               # a version folder nothing names
    (tree,), _why = find_provider_trees(top)
    assert any(w.startswith("b/artifacts: ") and "9.9.9" in w for w in tree.warnings), tree.warnings


def _damaged_manifest(tmp_path):
    import json
    www = tmp_path / "www"
    make_tree(www / "debian")
    (www / ".mmw").mkdir()
    header = {"network": "oak", "created": "20261101T000000Z", "previous": None, "full": True}
    (www / ".mmw/manifest.jsonl").write_text(
        json.dumps(header) + "\n" + json.dumps({"p": "../escape", "c": "0" * 64}) + "\n")
    return www


def test_bad_manifest_adopts_by_contents(site, tmp_path):
    www = _damaged_manifest(tmp_path)
    r = run("adopt", str(www), "--root", str(site), "--as", "deb.debian.org/debian", "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert "can't be read" in r.output
    assert "adopting the folder by what is in it instead" in r.output
    assert (site / "deb.debian.org/debian/dists/bookworm/Release").exists()


def test_bad_manifest_dry_run_says_so_too(site, tmp_path):
    www = _damaged_manifest(tmp_path)
    r = run("adopt", str(www), "--root", str(site), "--as", "deb.debian.org/debian", "--unverified",
            "--dry-run")
    assert r.exit_code == 0, r.output
    assert "can't be read" in r.output
    assert "adopting the folder by what is in it instead" in r.output
    assert not (site / "deb.debian.org").exists()


def _http_get(directory, url_path):
    """The body a static file server rooted at `directory` answers for `url_path`."""
    import functools
    import http.server
    import threading
    import urllib.request

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(directory)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}{url_path}", timeout=10) as r:
            return r.read()
    finally:
        server.shutdown()
        server.server_close()


def test_bad_manifest_tree_adopted_in_place_keeps_its_manifest_and_stays_in_its_folder(tmp_path, monkeypatch):
    state = tmp_path / "state-dir"
    state.mkdir()
    monkeypatch.setattr(recents, "_FILE", state / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(state / "xdg"))
    parent = tmp_path / "parent"
    parent.mkdir()
    www = _damaged_manifest(parent)
    record = www / ".mmw/manifest.jsonl"
    before = record.read_bytes()
    listing = sorted(p.name for p in parent.iterdir())
    r = run("adopt", str(www), "--as", "deb.debian.org/debian", "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert "can't be read" in r.output and "adopting the folder by what is in it instead" in r.output
    assert record.read_bytes() == before
    assert sorted(p.name for p in parent.iterdir()) == listing
    # served as nginx would: a real request for the file, through the root's served path
    root = H.load_site(H.root_home(www)).roots[0]
    release = "deb.debian.org/debian/dists/bookworm/Release"
    assert _http_get(root.path, f"/{release}") == (www / release).read_bytes() != b""
