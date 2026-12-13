"""A far side is reached by one-way transfers, so each refusal ends with
something the person can do on site. The first clause is what tests elsewhere
match; these pin the ending."""
import io
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mmw import cli
from mmw.site import home as H
from mmw.site import ops
from mmw.site import local as site_local
from mmw.site.db import SiteDB

from site_points import nth  # noqa: F401
from test_dry_run_totals import two_mirrors  # noqa: F401
from test_site_apply import env  # noqa: F401 — the site fixture
from test_site_combine import BASE, two_slices, _points  # noqa: F401
from test_site_ops import _three
from test_bundle_snapshots import states  # noqa: F401
from test_site_adopt_apply import far  # noqa: F401
from test_snapshot_repo_versions import _key
from test_site_adopt_upgrade_safety import old_far  # noqa: F401
from test_site_provider_tree import _tree as _provider_tree
from test_site_set_apply import hosts  # noqa: F401


@pytest.fixture
def home(tmp_path):
    return H.init_root(tmp_path / "srv", name="main", set_id="s1", network="oak")


def test_no_instance_names_the_folder_to_give(home, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="no mmw instance at") as e:
        site_local.add(home, empty, "oak")
    assert str(e.value).endswith(" — give the folder an mmw instance lives in (where its mmw.toml is)")


def test_unknown_local_network_points_at_list(home):
    with pytest.raises(ValueError, match="no local instance for network 'nope'") as e:
        site_local.remove(home, "nope")
    assert str(e.value).endswith(" — mmw site local list shows the ones this site serves")


def test_switching_to_a_version_not_here_points_at_history(tmp_path):
    from mmw.site.store import Store
    from mmw.site.switch import switch_repo
    with SiteDB(tmp_path) as db:
        with pytest.raises(ValueError, match="version 99 of R is not here") as e:
            switch_repo(db, Store(tmp_path / "root"), tmp_path / "root", "R", 99)
    assert str(e.value).endswith(" — mmw site history R lists what is kept here")


def test_unknown_point_points_at_history(env, tmp_path):  # noqa: F811
    cfg, home, _root, _ = _three(env, tmp_path)
    repo = _key(cfg, "a")
    with SiteDB(home) as db:
        label = db.repo_state(repo).label
    with pytest.raises(LookupError, match="no point '2001-01-01' here") as e:
        ops.serve(home, "a", "2001-01-01")
    assert str(e.value).endswith(f" — mmw site history {label} lists the points kept here")


def test_a_date_before_the_first_point_says_nothing_that_old_and_the_fix(env, tmp_path):  # noqa: F811
    cfg, home, _root, _ = _three(env, tmp_path)
    repo = _key(cfg, "a")
    with SiteDB(home) as db:
        label = db.repo_state(repo).label
        with pytest.raises(LookupError, match="nothing that old") as e:
            ops._targets(db, repo, "2001-01-01", None, as_of=True)
    assert str(e.value).endswith(f" — nothing that old — mmw site history {label} lists the points kept here")


def test_a_package_in_no_point_says_how_to_search(env, tmp_path):  # noqa: F811
    cfg, home, _root, _ = _three(env, tmp_path)
    with SiteDB(home) as db:
        label = db.repo_state(_key(cfg, "a")).label
    with pytest.raises(LookupError, match="zeta isn't in any kept point") as e:
        ops.package_history(home, "a", "zeta")
    assert str(e.value).endswith(
        f" — check the name (as apt shows it); mmw site history {label} lists the points kept here")


def test_missing_blob_names_verify_repair():
    from mmw.site import remote

    class Root:
        info = SimpleNamespace(name="main")

        def has(self, _cs):
            return set()
    with pytest.raises(FileNotFoundError, match="no blob abababababab… in main") as e:
        remote._export(Root(), ["ab" * 32], io.BytesIO(), io.BytesIO())
    assert str(e.value).endswith(" — that root's store lacks it: mmw site verify --repair there")


def test_a_suite_the_site_does_not_serve_says_which_to_pick(two_slices, monkeypatch):  # noqa: F811
    from mmw.site.combine import combine
    home, _root, repo, _k = two_slices
    t, pts = _points(home, repo)
    real = SiteDB.repo_state

    def no_bases(self, r):
        st = real(self, r)
        return replace(st, bases=[]) if st is not None else st
    monkeypatch.setattr(SiteDB, "repo_state", no_bases)
    with pytest.raises(ValueError, match="isn't under any base of Debian") as e:
        combine(home, repo, t.name, [pts[0].date[:8], pts[1].date[:8]], "site")
    assert str(e.value).endswith(" — pick a suite it serves (mmw site history Debian)")


def test_a_refused_combination_says_nothing_changed(two_slices, monkeypatch):  # noqa: F811
    from mmw.site import timeline
    from mmw.site.combine import combine
    home, _root, repo, _k = two_slices
    t, pts = _points(home, repo)
    monkeypatch.setattr(timeline, "import_points", lambda *a, **k: [SimpleNamespace(
        point=None, status="conflict", note="a test")])
    with pytest.raises(ValueError, match="the combined point was refused: a test") as e:
        combine(home, repo, t.name, [pts[0].date[:8], pts[1].date[:8]], "site")
    assert str(e.value).endswith(" — nothing was changed; mmw site verify --points shows which slice differs")


FREE_IT = " — free that much there, or put the tree on the root's filesystem first (then it is linked, not copied)"


def _other_fs(monkeypatch, under):
    """Files under `under` report another device than everything else."""
    from mmw.core import disk_io
    real, real_os = disk_io.ops.stat, os.stat
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: _Dev(real_os(p, *a, **k), str(p).startswith(str(under))))
    monkeypatch.setattr(disk_io.ops, "stat", lambda p, *a, **k: _Dev(real(p, *a, **k), str(p).startswith(str(under))))


class _Dev:
    def __init__(self, st, other):
        self._st, self._other = st, other

    def __getattr__(self, name):
        if name == "st_dev" and self._other:
            return self._st.st_dev + 1
        return getattr(self._st, name)


def test_other_filesystem_says_how_to_avoid_the_copy(home, tmp_path, monkeypatch):
    import hashlib

    from mmw.site import adopt, space
    from mmw.site.store import Store
    src = tmp_path / "src"
    src.mkdir()
    (src / "f").write_bytes(b"x" * 50)
    root = tmp_path / "srv"
    cs = hashlib.sha256(b"x" * 50).hexdigest()
    monkeypatch.setattr(space, "real_free", lambda p: 0)
    _other_fs(monkeypatch, src)
    with pytest.raises(ValueError, match="is on another filesystem: adopting it copies") as e:
        adopt._ingest(src, {"f": cs}, {}, {"f": 50}, Store(root), root, None)
    assert str(e.value).endswith(FREE_IT)


def test_provider_tree_on_another_filesystem_says_how_to_avoid_the_copy(home, tmp_path, monkeypatch):
    from mmw.site import space
    from mmw.site.provider_tree import adopt_provider_tree
    tree, _recs = _provider_tree(tmp_path)
    monkeypatch.setattr(space, "real_free", lambda p: 0)
    _other_fs(monkeypatch, tree.path)
    with pytest.raises(ValueError, match="is on another filesystem: adopting it copies") as e:
        adopt_provider_tree(home, tree)
    assert str(e.value).endswith(FREE_IT)


def _half_converted(dest, monkeypatch):
    """A real adoption that stopped after its points were imported."""
    from mmw.site import adopt as A
    real = ops._render

    def stopped(*args, **kwargs):
        real(*args, **kwargs)
        raise OSError("stopped after importing points")
    with monkeypatch.context() as patch:
        patch.setattr(ops, "_render", stopped)
        with pytest.raises(OSError, match="stopped after importing points"):
            A.adopt_apply_tree(A.find_apply_tree(dest))
    assert (H.root_home(dest) / "adoption.json").exists()


def test_unfinished_adoption_says_how_to_start_over_and_following_it_works(old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").write_text('{"other": 1}')          # another manifest's journal
    with pytest.raises(ValueError, match="unfinished adoption belongs to another manifest") as e:
        A.adopt_apply_tree(A.find_apply_tree(dest))
    assert str(e.value).endswith(" — finish that one (adopt the folder it came from again), "
                                 f"or delete {home / 'adoption.json'} to start this one over")
    (home / "adoption.json").unlink()                              # the advice
    result = A.adopt_apply_tree(A.find_apply_tree(dest))
    assert result.converted and not (home / "adoption.json").exists()
    with SiteDB(home) as db:
        assert len(db.applied()) == 1 and db.repo_states()[0].serving


def test_a_root_of_another_network_says_where_to_adopt_instead(old_far):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    tree = A.find_apply_tree(dest)
    H.init_root(dest, name="main", set_id="s1", network="not-" + tree.network)
    with pytest.raises(ValueError, match="this root belongs to another network") as e:
        A.adopt_apply_tree(tree)
    assert str(e.value).endswith("refusing to overwrite it; to keep this tree's points, adopt it into a mirror "
                                 f"elsewhere: mmw site adopt {dest} --root PATH (PATH: a root of that mirror)")


def test_a_move_onto_a_different_version_says_what_happened_and_what_to_check(hosts, tmp_path):  # noqa: F811
    from test_site_set_ops import _split
    from mmw.site.mset import open_set
    _split(hosts, tmp_path)
    src, key = ops.on_repo(open_set(), "b")
    with SiteDB(src.home) as db:
        (v, *_) = db.versions(key)
    dst = next(r for r in open_set().roots if r.info.name == "r1")
    with SiteDB(dst.home) as db:                     # r1 already holds another version under that number
        db.add_version(key, v.label, v.number, "another-digest", v.stamp, None, ["h/b"], [])
    with pytest.raises(ValueError, match="differs from the one being moved in") as e:
        ops.move_repo(open_set(), "b", "r1")
    msg = str(e.value)
    assert "bundle" not in msg and "mmw site delete" not in msg and "apply again" not in msg
    assert "nothing was switched" in msg and "mmw site verify --points" in msg
    assert ("r2", "b") in [(r, st.label) for r, st in ops.set_status(open_set())]      # still served where it was


def test_no_mirror_says_init_or_open(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    empty = tmp_path / "empty"
    empty.mkdir()
    r = CliRunner().invoke(cli.app, ["site", "status", "--root", str(empty)])
    assert r.exit_code == 1 and f"no mirror at {empty}" in r.output
    assert f" — to make one there: mmw site apply BUNDLE --root '*'={empty}; to use a mirror elsewhere: mmw site open PATH" in " ".join(
        r.output.split())


def test_no_mirror_for_a_repo_adopt_says_init_or_open(tmp_path):
    from mmw.commands.site import _new_mirror_at
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="no mirror at") as e:
        _new_mirror_at(tmp_path, empty, "debian")
    assert str(e.value).endswith(f" — to make one there: mmw site apply BUNDLE --root '*'={empty}; to use a mirror elsewhere: mmw site open PATH")
