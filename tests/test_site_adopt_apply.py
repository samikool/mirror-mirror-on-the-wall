"""A far side apply.py manages, converted to mmw from the tree it has: its
manifest says every file; APT bases become repositories, the rest the
network's files; the network's first mmw bundle claims what was adopted."""
import pytest

from mmw.core.publisher.bundle import bundle_network
from mmw.site.adopt import adopt_apply_tree, apt_bases, find_apply_tree
from mmw.site.db import SiteDB

from test_bundle_snapshots import _tree, states  # noqa: F401
from test_one_model_parity import second  # noqa: F401  (fixture)
from test_provider_points import vs  # noqa: F401  (fixture)
from test_vscode_publish import docker  # noqa: F401  (fixture)

BASE = "archive.ubuntu.com/ubuntu"


@pytest.fixture
def far(states, tmp_path):  # noqa: F811
    """A far side as apply.py left it at snapshot s3 — the tree and its
    `.mmw/manifest.jsonl` record, which a publish keeps the same way."""
    from mmw.core.publisher import publish_snapshot
    cfg, net, md, snaps, published = states
    dest = tmp_path / "far"
    assert not publish_snapshot(net, cfg, md, "s3", root=dest).errors
    return cfg, net, md, snaps, published, dest


def test_finds_the_manifest(far):
    *_x, dest = far
    tree = find_apply_tree(dest)
    assert tree.network == "lab" and tree.rows and all(not p.startswith(".mmw/") for p in tree.rows)
    assert find_apply_tree(dest / "archive.ubuntu.com") is None


def test_apt_bases_from_rows():
    rows = {"a.example/debian/dists/bookworm/Release": "x", "a.example/debian/pool/x.deb": "y",
            "b.example/flat/Release": "z", "b.example/flat/Packages": "w",
            "vscode-gallery/x.json": "v", "keys/a/k.gpg": "k"}
    assert apt_bases(rows) == ["a.example/debian", "b.example/flat"]


def test_in_place_keeps_every_served_file(far):
    *_x, published, dest = far
    before = {p: (dest / p).stat().st_ino for p in _tree(dest)}
    r = adopt_apply_tree(find_apply_tree(dest))
    assert not r.refused
    assert _tree(dest) == published[3]
    assert {p: (dest / p).stat().st_ino for p in _tree(dest)} == before        # the same files, linked
    from mmw.site.home import root_home
    with SiteDB(root_home(dest)) as db:
        (st,) = db.repo_states()
        assert st.repo == f"adopted:{BASE}" and st.bases == [BASE] and st.serving is not None
        assert db.network_files()


def test_a_damaged_file_is_adopted_and_marked(far):
    import hashlib
    *_x, dest = far
    tree = find_apply_tree(dest)
    deb = next(p for p in _tree(dest) if p.endswith(".deb"))
    promised = tree.rows[deb]
    (dest / deb).write_bytes(b"damaged")
    r = adopt_apply_tree(tree)
    assert not r.refused and r.differs == {BASE: 1}
    from mmw.site.home import root_home
    with SiteDB(root_home(dest)) as db:
        (st,) = db.repo_states()
        marks = {}
        for t in db.tracks(st.repo):
            for p in db.points(t.id):
                marks.update(db.unmatched(p))
        assert marks == {deb: promised}
    assert (dest / deb).read_bytes() == b"damaged"
    assert hashlib.sha256(b"damaged").hexdigest() != promised


def test_into_another_root(far, tmp_path):
    from mmw.site import home as H
    *_x, published, dest = far
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="lab")
    r = adopt_apply_tree(find_apply_tree(dest), home=home)
    assert not r.refused
    assert _tree((tmp_path / "srv").resolve()) == published[3]


def test_cli_converts_an_apply_tree_in_place(far, tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from mmw import cli
    *_x, dest = far
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(dest), "--yes"])
    assert r.exit_code == 0, r.output
    assert "apply.py tree of lab" in r.output and BASE in r.output
    st = CliRunner().invoke(cli.app, ["site", "status", "--root", str(dest)])
    assert BASE in st.output, st.output


def _mmw_bundle(cfg, net, md, out):
    return bundle_network(net, cfg.model_copy(update={"networks": [net]}), md, out_path=out)


def test_an_apply_far_side_converts_in_place(far, tmp_path, monkeypatch):
    import tarfile

    from mmw.core.config import normalize_url
    from mmw.site.apply import apply_bundle
    from mmw.site.home import root_home
    from test_bundle_snapshots import SRC, _state
    cfg, net, md, snaps, published, dest = far
    adopt_apply_tree(find_apply_tree(dest))
    _state(md, 4)                                             # upstream moves on; the network becomes mmw
    from mmw.core import snapshots
    monkeypatch.setattr(snapshots, "now_stamp", lambda: "20991231T000000Z")   # later than s3's stamp
    r = _mmw_bundle(cfg, net, md, tmp_path / "m.tar")
    import hashlib

    from mmw.core.publisher.manifest import blob_member
    with tarfile.open(r.out_path) as tar:
        carried = set(tar.getnames())
    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    assert blob_member(sha(b"hello 4")) in carried
    assert blob_member(sha(b"hello 3")) not in carried         # the far side has it: not sent again
    apply_bundle(root_home(dest), str(r.out_path), say=lambda *a: None)
    with SiteDB(root_home(dest)) as db:
        assert [s.repo for s in db.repo_states()] == [normalize_url(SRC)]
        (st,) = db.repo_states()
        assert st.bases == [BASE] and st.serving is not None
    assert (dest / BASE / "pool/main/h/hello/hello_4.0_amd64.deb").exists()


def test_a_bundle_claims_only_matching_bases(far, tmp_path):
    from mmw.site.home import root_home
    *_x, dest = far
    adopt_apply_tree(find_apply_tree(dest))
    with SiteDB(root_home(dest)) as db:
        db.rename_repo(f"adopted:{BASE}", "https://archive.ubuntu.com/ubuntu", "Ubuntu", [BASE])
        assert [s.repo for s in db.repo_states()] == ["https://archive.ubuntu.com/ubuntu"]
        (track,) = [t for t in db.tracks("https://archive.ubuntu.com/ubuntu") if t.name]
        assert db.points(track.id)


def test_the_first_bundle_never_unserves_adopted_files_its_repositories_hold(far, tmp_path, monkeypatch):
    """Adopted as the network's (nothing claimed it yet), now a repository's:
    the network-file step leaves it for that repository's switch — which
    here doesn't happen (held) — so it is still served."""
    import hashlib
    import json
    import tarfile

    from mmw.site import apply as A
    from mmw.site.home import root_home
    from mmw.site.switch import SwitchResult
    from test_bundle_snapshots import _state
    cfg, net, md, snaps, published, dest = far
    adopt_apply_tree(find_apply_tree(dest))
    _state(md, 4)
    from mmw.core import snapshots
    monkeypatch.setattr(snapshots, "now_stamp", lambda: "20991231T000000Z")
    r = _mmw_bundle(cfg, net, md, tmp_path / "m.tar")
    with tarfile.open(r.out_path) as tar:
        rows = [json.loads(ln) for ln in tar.extractfile(".mmw/manifest.jsonl").read().decode().splitlines()[1:]]
    kept = next(row["p"] for row in rows if row.get("r") and (dest / row["p"]).is_file())   # here, and still upstream's
    with SiteDB(root_home(dest)) as db:                       # as if adoption couldn't place it
        files = db.network_files()
        files[kept] = hashlib.sha256((dest / kept).read_bytes()).hexdigest()
        db.set_network_files(files, {})
    monkeypatch.setattr(A, "switch_in", lambda *a, **k: SwitchResult(0, 0, held="its layer can't be built"))
    A.apply_bundle(root_home(dest), str(r.out_path), say=lambda *a: None)
    assert (dest / kept).exists()
    from mmw.site.apply import _served_by_repos
    with SiteDB(root_home(dest)) as db:                       # someone's: a later bundle can remove it
        assert kept in db.network_files() or _served_by_repos(db, {kept})


def test_a_flat_repository_in_a_subdirectory_is_claimed_by_its_repository():
    """apply.py's tree has `b.example/flat/amd64/Release`: adopted with base
    `b.example/flat/amd64`; the connected side's base is `b.example/flat`.
    Its first bundle claims it — and never one under another base."""
    from types import SimpleNamespace

    from mmw.site.apply import _claim_adopted
    renamed = []
    db = SimpleNamespace(
        repo_state=lambda repo: None,
        repo_states=lambda: [SimpleNamespace(repo="adopted:b.example/flat/amd64", bases=["b.example/flat/amd64"]),
                             SimpleNamespace(repo="adopted:b.example/flatter", bases=["b.example/flatter"])],
        rename_repo=lambda *a: renamed.append(a))
    result = SimpleNamespace(lines=[])
    _claim_adopted(db, "https://b.example/flat", {"label": "flat", "bases": ["b.example/flat"]}, result)
    assert [r[0] for r in renamed] == ["adopted:b.example/flat/amd64"]


def test_a_dists_at_the_trees_top_is_said(far):
    from mmw.site.adopt import ApplyTree
    *_x, dest = far
    tree = find_apply_tree(dest)
    rel = "dists/stable/Release"
    (dest / rel).parent.mkdir(parents=True)
    (dest / rel).write_bytes(b"Suite: stable\n")
    import hashlib
    tree = ApplyTree(**{**tree.__dict__, "rows": {**tree.rows, rel: hashlib.sha256(b"Suite: stable\n").hexdigest()}})
    r = adopt_apply_tree(tree)
    assert any("dists/ at the tree's top" in ln for ln in r.lines)


def test_adopting_an_apply_tree_says_its_signatures_were_not_checked_here(far):
    *_x, dest = far
    r = adopt_apply_tree(find_apply_tree(dest))
    assert any("signatures not checked here" in ln and "check-signatures" in ln for ln in r.lines)


def test_claiming_goes_to_the_longest_base_and_says_another_tree_under_it():
    from types import SimpleNamespace

    from mmw.site.apply import _claim_adopted
    renamed = []
    adopted = [SimpleNamespace(repo="adopted:h/debian", bases=["h/debian"]),
              SimpleNamespace(repo="adopted:h/a", bases=["h/a"]), SimpleNamespace(repo="adopted:h/b", bases=["h/b"])]
    db = SimpleNamespace(repo_state=lambda repo: None, repo_states=lambda: adopted,
                         rename_repo=lambda *a: renamed.append(a[0]))
    every = ["h", "h/debian"]
    host = SimpleNamespace(lines=[])
    _claim_adopted(db, "https://h", {"label": "host", "bases": ["h"]}, host, every)
    assert renamed == ["adopted:h/a"]                                 # never h/debian: its own repository's
    assert any("adopted at h/b lies under it" in ln for ln in host.lines)
    deb = SimpleNamespace(lines=[])
    _claim_adopted(db, "https://h/debian", {"label": "Debian", "bases": ["h/debian"]}, deb, every)
    assert renamed[-1] == "adopted:h/debian"


def test_a_network_file_a_repository_will_hold_stays_recorded_until_it_does(far, tmp_path, monkeypatch):
    """No repository serves it yet and this one's switch doesn't happen: it is
    still the network's — served and recorded, so a later bundle can remove it."""
    import hashlib
    import json
    import tarfile

    from mmw.site import apply as A
    from mmw.site.home import root_home
    from mmw.site.switch import SwitchResult
    from test_bundle_snapshots import _state
    cfg, net, md, snaps, published, dest = far
    adopt_apply_tree(find_apply_tree(dest))
    with SiteDB(root_home(dest)) as db:
        db.drop_repo(f"adopted:{BASE}")                       # nothing serves the tree's files any more
    _state(md, 4)
    from mmw.core import snapshots
    monkeypatch.setattr(snapshots, "now_stamp", lambda: "20991231T000000Z")
    r = _mmw_bundle(cfg, net, md, tmp_path / "m.tar")
    with tarfile.open(r.out_path) as tar:
        rows = [json.loads(ln) for ln in tar.extractfile(".mmw/manifest.jsonl").read().decode().splitlines()[1:]]
    kept = next(row["p"] for row in rows if row.get("r") and (dest / row["p"]).is_file())
    with SiteDB(root_home(dest)) as db:
        files = db.network_files()
        files[kept] = hashlib.sha256((dest / kept).read_bytes()).hexdigest()
        db.set_network_files(files, {})
    monkeypatch.setattr(A, "switch_in", lambda *a, **k: SwitchResult(0, 0, held="its layer can't be built"))
    A.apply_bundle(root_home(dest), str(r.out_path), say=lambda *a: None)
    assert (dest / kept).exists()
    with SiteDB(root_home(dest)) as db:
        assert kept in db.network_files()


def test_apply_tree_then_foreign_bundle_claims_it(far, tmp_path):
    """A tree apply.py kept for network 'lab', then the same repository from network 'other'."""
    from mmw.site.apply import apply_to_set
    from mmw.site.home import root_home
    from mmw.site.mset import open_set
    cfg, net, md, snaps, published, dest = far
    adopt_apply_tree(find_apply_tree(dest))
    other = net.model_copy(update={"name": "other"})
    cfg.networks.append(other)
    b = str(bundle_network(other, cfg, md, out_path=tmp_path / "o").out_path)
    r = apply_to_set(open_set([str(dest)]), b, say=lambda *_: None)
    lines = [line.strip() for line in r.merged().lines]
    assert not any("not mirrored here" in line for line in lines), lines
    with SiteDB(root_home(dest)) as db:
        (st,) = db.repo_states()
        assert not st.repo.startswith("adopted:") and st.bases == [BASE]
    r = apply_to_set(open_set([str(dest)]), b, say=lambda *_: None, deploy={"ubuntu-archive"})
    with SiteDB(root_home(dest)) as db:
        assert len(db.repo_states()) == 1


# ── a published tree's PyPI and VS Code ──────────────────────────────────────

def test_provider_of():
    from mmw.site.adopt import provider_of
    assert provider_of("pypi-data/shards/a.json.gz") == "pypi"
    assert provider_of("files.pythonhosted.org/packages/x.whl") == "pypi"
    assert provider_of("vscode-gallery/catalog.json") == "vscode"
    assert provider_of("main.vscode-cdn.net/x") == "vscode"
    assert provider_of("ms-python.gallerycdn.vsassets.io/x.vsix") == "vscode"
    assert provider_of("vscode-gallery/python-3.13-slim-linux-amd64.tar") is None    # the network's image
    assert provider_of("PYPI.md") is None and provider_of("keys/a.gpg") is None
    assert provider_of("pypi.org/simple/index.html") is None
    assert provider_of("archive.ubuntu.com/ubuntu/dists/jammy/Release") is None


def _published(lab, root, monkeypatch):
    """`lab` published to `root` on 2 Nov, after that day's syncs."""
    from mmw.core.publisher import manifest, publish_network
    monkeypatch.setattr(manifest, "now_stamp", lambda: "20261102T140000Z")
    r = publish_network(lab.net.model_copy(update={"root": root}), lab.cfg, lab.md)
    assert not r.errors, r.errors
    return root


def test_published_pypi_and_vscode_become_points(second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.home import root_home
    from test_deployment_parity import _files
    from test_one_model_parity import _diff
    lab = second
    dest = _published(lab, tmp_path / "far", monkeypatch)
    tree = find_apply_tree(dest)
    r = adopt_apply_tree(tree)
    assert not r.refused and not r.incomplete, (r.refused, r.incomplete)
    with SiteDB(root_home(dest)) as db:
        for repo in ("pypi", "vscode"):
            (track,) = db.tracks(repo)
            (point,) = db.points(track.id)
            assert point.date == tree.created
        assert not [p for p in db.network_files()
                    if p.startswith(("pypi-data/", "files.pythonhosted.org/", "vscode-gallery/"))
                    and not p.endswith(".tar")]
    here = _published(lab, tmp_path / "fresh", monkeypatch)
    assert _files(dest) == _files(here), _diff(_files(dest), _files(here))


def test_a_later_bundle_joins_those_repositories(second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.core.publisher import publish_as_of
    from mmw.site.apply import apply_bundle
    from mmw.site.home import root_home
    from test_deployment_parity import _files
    from test_one_model_parity import _diff, _third
    lab = second
    dest = _published(lab, tmp_path / "far", monkeypatch)
    adopt_apply_tree(find_apply_tree(dest))
    _third(lab, monkeypatch)
    b = bundle_network(lab.net, lab.cfg, lab.md, out_path=tmp_path / "next.tar")
    assert not b.errors, b.errors
    apply_bundle(root_home(dest), str(b.out_path), say=lambda *a: None)
    with SiteDB(root_home(dest)) as db:
        for repo in ("pypi", "vscode"):
            assert [len(db.points(t.id)) for t in db.tracks(repo)] == [2], repo
    here = tmp_path / "3"
    assert not publish_as_of(lab.net, lab.cfg, lab.md, "2026-11-03", root=here).errors
    assert _files(dest) == _files(here), _diff(_files(dest), _files(here))


def test_a_damaged_published_wheel_is_adopted_and_marked(second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.home import root_home
    dest = _published(second, tmp_path / "far", monkeypatch)
    tree = find_apply_tree(dest)
    whl = next(p for p in tree.rows if p.endswith(".whl"))
    (dest / whl).unlink()                                     # a publish links: break the link, then damage
    (dest / whl).write_bytes(b"damaged")
    r = adopt_apply_tree(tree)
    assert not r.refused and r.differs == {"pypi": 1}
    with SiteDB(root_home(dest)) as db:
        (track,) = db.tracks("pypi")
        (point,) = db.points(track.id)
        assert db.unmatched(point) == {whl: tree.rows[whl]}
    assert (dest / whl).read_bytes() == b"damaged"


def _missing_a_wheel(second, tmp_path, monkeypatch):  # noqa: F811
    dest = _published(second, tmp_path / "far", monkeypatch)
    whl = next(p for p in find_apply_tree(dest).rows if p.endswith(".whl"))
    (dest / whl).unlink()
    return dest, whl


def test_in_place_a_published_tree_missing_a_pypi_file_converts_and_keeps_it_the_networks(
        second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site.home import root_home
    from test_deployment_parity import _files
    dest, whl = _missing_a_wheel(second, tmp_path, monkeypatch)
    before = _files(dest)
    r = adopt_apply_tree(find_apply_tree(dest))
    assert r.converted and not r.refused
    assert any("PyPI: 1 file(s) missing — kept as this network's files" in ln for ln in r.lines), r.lines
    assert _files(dest) == before                             # every file still here, byte for byte
    with SiteDB(root_home(dest)) as db:
        assert db.repo_state("pypi") is None and db.repo_state("vscode") is not None
        files = db.network_files()
        assert any(p.startswith("pypi-data/") for p in files)
        assert any(p.startswith("files.pythonhosted.org/") for p in files) and whl not in files


def test_dry_run_is_ready_with_a_pypi_file_missing(second, tmp_path, monkeypatch):  # noqa: F811
    from typer.testing import CliRunner

    from mmw import cli
    dest, whl = _missing_a_wheel(second, tmp_path, monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(dest), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "Not ready to upgrade" not in r.output and "pypi: 1 file(s) missing" in r.output


def test_into_another_root_a_published_tree_missing_a_pypi_file_stores_it_incomplete(
        second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import home as H
    dest, whl = _missing_a_wheel(second, tmp_path, monkeypatch)
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="lab")
    r = adopt_apply_tree(find_apply_tree(dest), home=home)
    assert r.incomplete.get("pypi") == 1 and not r.refused
    with SiteDB(home) as db:
        (track,) = db.tracks("pypi")
        assert len(db.points(track.id)) == 1


def test_provider_of_agrees_with_provider_bases():
    from mmw.site.adopt import provider_of
    from mmw.site.provider_tree import provider_bases
    for host in ("ms-python.gallerycdn.vsassets.io", "a.b.gallerycdn.vsassets.io", "x.gallery.vsassets.io",
                 "UPPER.gallerycdn.vsassets.io", "main.vscode-cdn.net"):
        bases = provider_bases("vscode", [f"{host}/x"])
        assert (provider_of(f"{host}/x") == "vscode") == (host in bases), host


def test_in_place_a_held_back_provider_is_not_also_stored_incomplete(second, tmp_path, monkeypatch):  # noqa: F811
    from typer.testing import CliRunner

    from mmw import cli
    from mmw.site.adopt import provider_of
    dest, whl = _missing_a_wheel(second, tmp_path, monkeypatch)
    other = next(p for p in find_apply_tree(dest).rows
                 if provider_of(p) == "pypi" and p.startswith("files.pythonhosted.org/") and p != whl)
    (dest / other).unlink()
    (dest / other).write_bytes(b"damaged")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    look = CliRunner().invoke(cli.app, ["site", "adopt", str(dest), "--dry-run"])
    assert look.exit_code == 0, look.output
    assert not any(ln.lstrip().startswith("pypi:") and "adopted as they are, marked" in ln
                   for ln in look.output.splitlines()), look.output
    assert "kept as this network's files" in look.output
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(dest), "--yes"])
    assert r.exit_code == 0, r.output
    assert "kept as this network's files" in r.output and "stored incomplete" not in r.output, r.output


def test_a_held_back_provider_is_not_in_the_result_incomplete(second, tmp_path, monkeypatch):  # noqa: F811
    dest, _whl = _missing_a_wheel(second, tmp_path, monkeypatch)
    r = adopt_apply_tree(find_apply_tree(dest))
    assert r.converted and "pypi" not in r.incomplete


def test_rows_under_an_apt_base_are_never_a_providers(tmp_path):
    import hashlib

    from mmw.site import home as H
    from mmw.site.adopt import ApplyTree
    files = {"files.pythonhosted.org/apt/Release": b"Origin: odd\nSuite: flat\n",
             "files.pythonhosted.org/apt/Packages": b"",
             "files.pythonhosted.org/packages/ab/cd/demo-1.0.tar.gz": b"sdist"}
    src = tmp_path / "tree"
    for rel, data in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(data)
    rows = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()}
    home = H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")
    tree = ApplyTree(src, "lab", "20261102T140000Z", None, rows)
    assert apt_bases(rows) == ["files.pythonhosted.org/apt"]
    adopt_apply_tree(tree, home=home)
    with SiteDB(home) as db:
        (track,) = db.tracks("pypi")
        (point,) = db.points(track.id)
        assert not [p for p in db.point_files(point.id) if p.startswith("files.pythonhosted.org/apt/")]


def test_another_networks_published_pypi_and_vscode_are_served_here(second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import home as H
    dest = _published(second, tmp_path / "far", monkeypatch)
    srv = tmp_path / "srv"
    home = H.init_root(srv, name="main", set_id="s1", network="oak")
    r = adopt_apply_tree(find_apply_tree(dest), home=home)
    assert not r.refused and not r.incomplete, (r.refused, r.incomplete)
    assert (srv / "pypi.org/simple/index.html").exists()
    assert (srv / "vscode-gallery/catalog.json").exists()
    with SiteDB(home) as db:
        assert db.repo_state("pypi") is not None and db.repo_state("vscode") is not None
    conf = "\n".join(p.read_text() for p in (srv / "nginx").rglob("*.conf"))
    assert "files.pythonhosted.org" in conf and "pypi.org" in conf and "main.vscode-cdn.net" in conf


def test_a_published_tree_never_makes_a_second_copy_of_what_another_root_serves(second, tmp_path, monkeypatch):  # noqa: F811
    """PyPI and VS Code already in another root: the published tree's points
    join them there. An APT base served by another root is left out, said —
    two roots never serve one repository."""
    from typer.testing import CliRunner

    from mmw import cli
    from mmw.site import home as H
    from mmw.site import ops, recents
    from mmw.site.mset import open_set
    monkeypatch.setattr(recents, "_FILE", tmp_path / "recents.json", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    dest = _published(second, tmp_path / "far", monkeypatch)
    main = tmp_path / "srv"
    H.init_root(main, name="main", set_id="s1", network="oak")
    recents.remember(str(main.resolve()))
    other = tmp_path / "other"
    ops.add_root(open_set(), str(other))
    run = lambda *a: CliRunner().invoke(cli.app, ["site", "adopt", *a, "--yes"])   # noqa: E731
    first = run(str(dest), "--root", str(other))
    assert first.exit_code == 0, first.output
    again = run(str(dest), "--root", str(main))
    assert again.exit_code == 0, again.output
    with SiteDB(H.root_home(main.resolve())) as db:
        assert db.repo_state("pypi") is None and db.repo_state("vscode") is None, again.output
        assert not [st for st in db.repo_states()], again.output         # nothing served twice
    for base in apt_bases(find_apply_tree(dest).rows):
        assert f"{base}: served by root other" in again.output, again.output
    assert "PyPI" in again.output and "into root other" in again.output, again.output


def test_another_networks_published_tree_then_its_next_bundle(second, tmp_path, monkeypatch):  # noqa: F811
    from mmw.site import home as H
    from mmw.site.apply import apply_bundle
    from test_one_model_parity import _third
    lab = second
    dest = _published(lab, tmp_path / "far", monkeypatch)
    srv = tmp_path / "srv"
    home = H.init_root(srv, name="main", set_id="s1", network="oak")
    adopt_apply_tree(find_apply_tree(dest), home=home)
    _third(lab, monkeypatch)
    b = bundle_network(lab.net, lab.cfg, lab.md, out_path=tmp_path / "next.tar")
    assert not b.errors, b.errors
    apply_bundle(home, str(b.out_path), say=lambda *a: None)
    with SiteDB(home) as db:
        for repo in ("pypi", "vscode"):
            assert [len(db.points(t.id)) for t in db.tracks(repo)] == [2], repo
