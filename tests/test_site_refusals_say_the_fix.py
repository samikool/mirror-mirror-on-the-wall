"""A far side is reached by one-way transfers, so each refusal ends with
something the person can do on site. The first clause is what tests elsewhere
match; these pin the ending."""
import io
import os
from pathlib import Path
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


def test_a_date_before_the_first_point_says_nothing_that_old_and_the_fix(
        env, tmp_path):  # noqa: F811
    cfg, home, _root, _ = _three(env, tmp_path)
    repo = _key(cfg, "a")
    with SiteDB(home) as db:
        label = db.repo_state(repo).label
        with pytest.raises(LookupError, match="nothing that old") as e:
            ops._targets(db, repo, "2001-01-01", None, as_of=True)
    assert str(e.value).endswith(
        f" — nothing that old — mmw site history {label} lists the points kept here")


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


def test_a_combination_that_lacks_a_file_says_how_to_bring_it(two_slices):  # noqa: F811
    """A file of an older day went from the store since it was last looked at."""
    from mmw.site.combine import change
    from mmw.site.db import SiteDB
    home, root, repo, _k = two_slices
    t, pts = _points(home, repo)
    with SiteDB(home) as db:
        assert db.known_complete(pts[1].id)
        lost = next(cs for p, cs in db.point_files(pts[1].id).items() if p.endswith(".deb"))
        release = next(p for p in db.point_files(pts[0].id) if p.endswith("/Release"))
    before = (root / release).read_bytes()
    (root / ".mmw/store" / lost[:2] / lost).unlink()
    with pytest.raises(ValueError, match=r"\.deb is not in the store — bring it with a full bundle$"):
        change(home, repo, track=t.name, arches=["amd64", "arm64"], key="site")
    assert (root / release).read_bytes() == before
    with SiteDB(home) as db:
        assert db.track(t.id).recipe is None and len(db.points(t.id)) == 2


FREE_IT = " — free that much there, or put the tree on the root's filesystem first (then it is linked, not copied)"


def _on_other_device(real, probe):
    """`real` stat, except that exactly `probe` — the one path the code compares devices on —
    reports another device."""
    probe = Path(probe)
    return lambda p, *a, **k: _Dev(real(p, *a, **k), Path(p) == probe)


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
    monkeypatch.setattr(adopt.os, "stat", _on_other_device(os.stat, src))
    with pytest.raises(ValueError, match="is on another filesystem: adopting it copies") as e:
        adopt._ingest(src, {"f": cs}, {}, {"f": 50}, Store(root), root, None)
    assert str(e.value).endswith(FREE_IT)


def test_provider_tree_on_another_filesystem_says_how_to_avoid_the_copy(
        home, tmp_path, monkeypatch):
    from mmw.site import space
    from mmw.site.provider_tree import adopt_provider_tree
    tree, _recs = _provider_tree(tmp_path)
    monkeypatch.setattr(space, "real_free", lambda p: 0)
    from mmw.core import disk_io
    first = next(iter(tree.files.values()))
    monkeypatch.setattr(disk_io.ops, "stat", _on_other_device(disk_io.ops.stat, first))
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


def test_unfinished_adoption_says_how_to_start_over_and_following_it_works(
        old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").write_text('{"other": 1}')          # another manifest's journal
    with pytest.raises(ValueError, match="unfinished adoption belongs to another manifest") as e:
        A.adopt_apply_tree(A.find_apply_tree(dest))
    assert str(e.value).endswith(" — put back the manifest it was started from and adopt this folder again, "
                                 f"or delete {home / 'adoption.json'} to start this one over")
    assert "finish that one" not in str(e.value)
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


def test_a_move_onto_a_different_version_says_what_happened_and_what_to_check(
        hosts, tmp_path):  # noqa: F811
    from test_site_set_ops import _split
    from mmw.site.mset import open_set
    _split(hosts, tmp_path)
    src, key = ops.on_repo(open_set(), "b")
    with SiteDB(src.home) as db:
        (v, *_) = db.versions(key)
    dst = next(r for r in open_set().roots if r.info.name == "r1")
    with SiteDB(dst.home) as db:                     # r1 already holds another version under that number
        db.add_version(key, v.label, v.number, "another-digest", v.stamp, None, ["h/b"], [])
    root_path = str(dst.home.parent.parent)
    with pytest.raises(ValueError, match="differs from the one being moved in") as e:
        ops.move_repo(open_set(), "b", "r1")
    msg = str(e.value)
    assert "bundle" not in msg and "mmw site delete" not in msg and "apply again" not in msg
    assert "nothing was switched" in msg and "mmw site verify --points" in msg
    assert f"in the destination root ({root_path})" in msg and ".mmw/site" not in msg and "this root" not in msg
    assert ("r2", "b") in [(r, st.label) for r, st in ops.set_status(open_set())]      # still served where it was


def test_no_mirror_says_how_to_make_one_or_open_another(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    empty = tmp_path / "empty"
    empty.mkdir()
    r = CliRunner().invoke(cli.app, ["site", "status", "--root", str(empty)])
    assert r.exit_code == 1 and f"no mirror at {empty}" in r.output
    assert (f" — to make one there: mmw site apply BUNDLE --root '*'={empty}; "
            "to use a mirror elsewhere: mmw site open PATH") in " ".join(r.output.split())


def test_no_mirror_for_a_repo_adopt_says_how_to_make_one_or_open_another(tmp_path):
    from mmw.commands.site import _new_mirror_at
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="no mirror at") as e:
        _new_mirror_at(tmp_path, empty, "debian")
    assert str(e.value).endswith(f" — to make one there: mmw site apply BUNDLE --root '*'={empty}; "
                                 "to use a mirror elsewhere: mmw site open PATH")


def test_a_mirror_no_network_has_claimed_says_so_and_where_to_adopt_instead(old_far):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    tree = A.find_apply_tree(dest)
    H.init_root(dest, name="main", set_id="s1", network=None)
    with pytest.raises(ValueError, match="no network has claimed yet") as e:
        A.adopt_apply_tree(tree)
    assert "another network" not in str(e.value)
    assert str(e.value).endswith("refusing to overwrite it; to keep this tree's points, adopt it into a mirror "
                                 f"elsewhere: mmw site adopt {dest} --root PATH (PATH: a root of that mirror)")


def test_a_stopped_conversion_leaves_its_marker_and_completing_clears_it(old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    with SiteDB(home) as db:
        assert db.repo_states() and not db.applied() and db.get_meta(A.STARTED)
    (home / "adoption.json").unlink()                      # start over: the marker lets it restart
    assert A.adopt_apply_tree(A.find_apply_tree(dest)).converted
    with SiteDB(home) as db:
        assert db.get_meta(A.STARTED) is None


def test_a_stopped_conversion_whose_folder_became_a_mirror_is_not_converted(old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    from mmw.site.provider_tree import adopt_provider_tree
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").unlink()
    tree, _recs = _provider_tree(dest.parent / "elsewhere")
    adopt_provider_tree(home, tree)                    # used as a real mirror from here on
    with SiteDB(home) as db:
        assert db.get_meta(A.STARTED) is None
    with pytest.raises(ValueError, match="is already an mmw mirror — nothing to convert"):
        A.adopt_apply_tree(A.find_apply_tree(dest))
    with SiteDB(home) as db:
        db.record_applied("20260101T000000Z", None, "full")
        db.set_meta(A.STARTED, "1")
    with SiteDB(home) as db:
        db.record_applied("20260102T000000Z", None, "delta")        # a bundle apply ends it too
        assert db.get_meta(A.STARTED) is None


def test_a_conversion_an_older_mmw_stopped_can_finish_and_a_foreign_repository_blocks_it(old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").unlink()
    with SiteDB(home) as db:
        db.delete_meta(A.STARTED)                          # an older mmw wrote none
    result = A.adopt_apply_tree(A.find_apply_tree(dest))
    assert result.converted
    with SiteDB(home) as db:
        assert len(db.applied()) == 1 and db.get_meta(A.STARTED) is None


def test_a_repository_the_tree_would_not_make_blocks_an_older_stopped_conversion(old_far, monkeypatch):  # noqa: F811
    from mmw.site import adopt as A
    dest = old_far
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").unlink()
    with SiteDB(home) as db:
        db.delete_meta(A.STARTED)
        db.add_version("other-repo", "Other", 1, "d", "20260101T000000Z", None, ["o/x"], [])
    with pytest.raises(ValueError, match="is already an mmw mirror — nothing to convert"):
        A.adopt_apply_tree(A.find_apply_tree(dest))


def _stopped_and_walked_away(dest, monkeypatch):
    """A stopped conversion whose journal was deleted: the marker is all that is left of it."""
    from mmw.site import adopt as A
    home = H.root_home(dest)
    _half_converted(dest, monkeypatch)
    (home / "adoption.json").unlink()
    with SiteDB(home) as db:
        assert db.get_meta(A.STARTED)
    return home


def test_adopting_an_apt_tree_into_a_stopped_conversion_clears_its_marker(old_far, monkeypatch, tmp_path):  # noqa: F811
    from apt_tree import make_tree
    from mmw.site import adopt as A
    dest = old_far
    tree = A.find_apply_tree(dest)
    home = _stopped_and_walked_away(dest, monkeypatch)
    make_tree(tmp_path / "other" / "debian")
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(tmp_path / "other" / "debian"), "--root", str(dest),
                                     "--as", "other.example/debian", "--unverified", "--yes"])
    assert r.exit_code == 0, r.output
    with SiteDB(home) as db:
        assert db.get_meta(A.STARTED) is None
    with pytest.raises(ValueError, match="is already an mmw mirror — nothing to convert"):
        A.adopt_apply_tree(tree)


def test_adding_a_wheelhouse_that_creates_pypi_clears_a_stopped_conversions_marker(old_far, monkeypatch, tmp_path):  # noqa: F811
    from dists import make_wheel
    from mmw.site import adopt as A
    from mmw.site.pypi_layer import add_pypi_packages
    home = _stopped_and_walked_away(old_far, monkeypatch)
    add_pypi_packages(home, [make_wheel(tmp_path / "house", "extra", "1.0")])
    with SiteDB(home) as db:
        assert db.repo_state("pypi") is not None and db.get_meta(A.STARTED) is None


def test_a_repository_moved_into_a_stopped_conversion_clears_its_marker(old_far, monkeypatch):  # noqa: F811
    """A repository made here by a move is not the conversion's: its claim
    on this root ends, as when an adopt or an apply makes one."""
    from mmw.site import adopt as A
    dest = old_far
    tree = A.find_apply_tree(dest)
    home = _stopped_and_walked_away(dest, monkeypatch)
    info = {"label": "Other", "bases": ["other.example/x"], "held": False, "serving": None, "tracks": [],
            "versions": [{"number": 1, "label": "Other", "digest": "d", "stamp": "20260101T000000Z",
                          "snap_label": None, "files": []}]}
    ops.move_in(home, "other-repo", info)
    with SiteDB(home) as db:
        assert db.repo_state("other-repo") is not None and db.get_meta(A.STARTED) is None
    with pytest.raises(ValueError, match="is already an mmw mirror — nothing to convert"):
        A.adopt_apply_tree(tree)


def test_a_failed_adopt_into_a_stopped_conversion_keeps_its_marker(old_far, monkeypatch, tmp_path):  # noqa: F811
    """An adopt that fails before it makes its repository leaves the
    conversion's claim as it was: the conversion can still finish."""
    from apt_tree import make_tree
    from mmw.site import adopt as A
    dest = old_far
    tree = A.find_apply_tree(dest)
    home = _stopped_and_walked_away(dest, monkeypatch)
    make_tree(tmp_path / "other" / "debian")

    real = A._ingest

    def broken(*a, **k):
        raise OSError("disk went away")
    monkeypatch.setattr(A, "_ingest", broken)
    r = CliRunner().invoke(cli.app, ["site", "adopt", str(tmp_path / "other" / "debian"), "--root", str(dest),
                                     "--as", "other.example/debian", "--unverified", "--yes"])
    assert r.exit_code != 0 and "disk went away" in r.output, r.output
    with SiteDB(home) as db:
        assert db.get_meta(A.STARTED)
    monkeypatch.setattr(A, "_ingest", real)
    assert A.adopt_apply_tree(tree).converted


def test_only_a_repository_made_outside_a_conversion_ends_its_claim(home):
    from mmw.site.db import STARTED
    with SiteDB(home) as db:
        db.set_meta(STARTED, "1")
        db.converting = True
        db.ensure_repo("conv", "conv", ["c.example/x"])
        db.converting = False
        db.ensure_repo("conv", "conv", ["c.example/x", "c.example/y"])     # here already: not made
        assert db.get_meta(STARTED) == "1"
        db.add_version("other", "Other", 1, "d", "20260101T000000Z", None, ["o.example/x"], [])
        assert db.get_meta(STARTED) is None
