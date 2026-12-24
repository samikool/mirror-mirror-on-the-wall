"""An APT suite kept combined: its recipe is applied again with every bundle."""
import random
import shutil
import sqlite3

import pytest
from two_networks import BASE, KEY, apply, apt, apt_bundle, apt_sees, at

from mmw.core.signing import Keyring
from mmw.site import home as H
from mmw.site import ops
from mmw.site.combine import change, combine, notes, recipes
from mmw.site.db import SiteDB
from mmw.site.recipe import Recipe, made


@pytest.fixture
def far(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = (tmp_path / "srv").resolve()
    home = H.init_root(root, name="main", set_id="s1", network="oak")
    keys = Keyring(home)
    keys.generate("site")
    keys.stop_agent()
    return root, home


@pytest.fixture
def both(far, tmp_path):
    """oak sends amd64, elm arm64; combined on the 2nd."""
    root, home = far
    apply(root, apt_bundle(tmp_path, "oak", 1, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "elm", 2, ["arm64"]))
    assert apt_sees(root) == {"main/arm64": "2"}
    combine(home, "U", "noble", ["2026-11-01", "2026-11-02"], "site")
    assert apt_sees(root) == {"main/amd64": "1", "main/arm64": "2"}
    return root, home


def _track(db):
    return next(t for t in db.tracks(KEY) if t.name)


def _said(home):
    return ops.narrowing(home, "U")


def _inrelease(root):
    return (root / BASE / "dists/noble/InRelease")


def test_every_bundle_is_combined_in(both, tmp_path):
    root, home = both
    lines = apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}
    assert any("combined: amd64 2026-11-03 · arm64 2026-11-02, 1 day behind" in x for x in lines)
    assert not any("also had" in x for x in lines)
    apply(root, apt_bundle(tmp_path, "elm", 4, ["arm64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "4"}
    assert _said(home) == ["noble: combined: amd64 2026-11-03, 1 day behind · arm64 2026-11-04 — signed by site"]


@pytest.mark.parametrize("order", ["oak first", "elm first"])
def test_ten_days_with_one_network_slow(far, tmp_path, order):
    """elm's bundles come three days late: each architecture is always the
    newest its own network has sent."""
    root, home = far
    sent = [(n, 0, "oak", "amd64", n) for n in range(1, 11)] + [(n + 3, 1, "elm", "arm64", n) for n in range(1, 11)]
    sent = [x for x in sorted(sent, reverse=False, key=lambda s: (s[0], s[1] if order == "oak first" else -s[1]))
            if x[4] not in (5, 6)]                                  # two days lost on the way
    have, started = {}, False
    for _when, _x, network, arch, n in sent:
        apply(root, apt_bundle(tmp_path, network, n, [arch]))
        have[f"main/{arch}"] = max(have.get(f"main/{arch}", "0"), str(n), key=int)
        if not started and len(have) == 2:
            change(home, "U", track="noble", key="site")            # each network's newest
            started = True
        if started:
            assert apt_sees(root) == have, (network, n)
    assert have == {"main/amd64": "10", "main/arm64": "10"}
    assert ops.verify(home) == [] and ops.verify_points(home) == []
    with SiteDB(home) as db:                                        # one combined point a day at most, two for the last
        days = [p.date[:8] for p in db.points(_track(db).id) if made(db, p)]
        assert len(days) - len(set(days)) <= 1


def test_applying_an_old_bundle_again_changes_nothing(both, tmp_path):
    root, _home = both
    old = apt_bundle(tmp_path, "oak", 1, ["amd64"])
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    before = _inrelease(root).read_bytes()
    apply(root, old)
    assert _inrelease(root).read_bytes() == before


def test_a_day_with_every_slice_keeps_upstreams_release(both, tmp_path):
    root, home = both
    bundle = apt_bundle(tmp_path, "oak", 3, ["amd64", "arm64"])
    lines = apply(root, bundle)
    release = apt(3, ["amd64", "arm64"])[1]
    assert (root / BASE / "dists/noble/Release").read_bytes() in release.values()
    assert not _inrelease(root).exists()                            # upstream's own files, no signature of ours
    assert any("2026-11-03 has every slice: served as it is, with upstream's signature" in x for x in lines)
    assert "upstream's own signature" in _said(home)[0]
    apply(root, apt_bundle(tmp_path, "elm", 4, ["arm64"]))          # and on from there
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "4"}


def test_one_release_in_two_parts_is_upstreams(both, tmp_path):
    root, _home = both
    apply(root, apt_bundle(tmp_path, "oak", 5, ["amd64"]))
    assert _inrelease(root).exists()
    apply(root, apt_bundle(tmp_path, "elm", 5, ["arm64"]))
    assert apt_sees(root) == {"main/amd64": "5", "main/arm64": "5"} and not _inrelease(root).exists()


def test_components_too(far, tmp_path):
    root, home = far
    apply(root, apt_bundle(tmp_path, "oak", 1, ["amd64"], ["main", "universe"]))
    apply(root, apt_bundle(tmp_path, "elm", 2, ["arm64", "amd64"], ["main"]))
    change(home, "U", days=["2026-11-01", "2026-11-02"], key="site")
    assert apt_sees(root) == {"main/amd64": "2", "main/arm64": "2", "universe/amd64": "1"}
    assert "amd64 main 2026-11-02 · amd64 universe 2026-11-01, 1 day behind · arm64 2026-11-02" in _said(home)[0]
    apply(root, apt_bundle(tmp_path, "elm", 3, ["arm64", "amd64"], ["main"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "3", "universe/amd64": "1"}


def test_the_pool_holds_only_what_the_slices_name(both, tmp_path):
    root, _home = both
    for n in (3, 4, 5):
        apply(root, apt_bundle(tmp_path, "oak", n, ["amd64"]))
    assert sorted(p.name for p in (root / BASE / "pool").rglob("*.deb")) == ["tool_2.0_arm64.deb", "tool_5.0_amd64.deb"]


def test_a_missing_key_keeps_the_last_and_says_so_until_it_is_back(both, tmp_path):
    root, home = both
    before = _inrelease(root).read_bytes()
    keys = Keyring(home)
    armor = keys.private_armor("site")
    keys.remove("site")
    lines = apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert _inrelease(root).read_bytes() == before
    assert any(x.startswith("U  ! noble: could not be combined again: no signing key 'site'") for x in lines), lines
    assert "not up to date: no signing key 'site'" in _said(home)[1]
    keys.import_carried("site", armor)
    keys.stop_agent()
    change(home, "U", again=True)
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"} and len(_said(home)) == 1


def test_a_full_disk_keeps_the_last(both, tmp_path, monkeypatch):
    from mmw.site.recipe import Maker
    root, home = both
    before = _inrelease(root).read_bytes()
    add = Maker.add

    def full(self, body):
        if len(self.sizes) == 2:
            raise OSError(28, "No space left on device")
        return add(self, body)
    monkeypatch.setattr(Maker, "add", full)
    stored = {p.name for p in (root / ".mmw/store").rglob("*") if p.is_file()}
    lines = apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert _inrelease(root).read_bytes() == before
    assert any("could not be combined again" in x for x in lines)
    draft, _b = apt(3, ["amd64"])
    new = {p.name for p in (root / ".mmw/store").rglob("*") if p.is_file()} - stored
    assert new <= set(draft.files.values())                         # nothing of the half-made point
    monkeypatch.setattr(Maker, "add", add)
    ops.forward(home, "U")                                          # whatever serves next brings it up to date
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}


def test_a_kill_between_the_point_and_the_switch(both, tmp_path, monkeypatch):
    """Old or new, never between — at each step the apply takes."""
    from mmw.site import apply as A
    from mmw.site import recipe as R
    from mmw.site import switch as S
    root, home = both
    seed = tmp_path / "seed"
    shutil.copytree(root, seed, symlinks=True)
    bundle = apt_bundle(tmp_path, "oak", 3, ["amd64"])

    class Killed(BaseException):
        pass

    def kill(*_a, **_k):
        raise Killed
    old, new = {"main/amd64": "1", "main/arm64": "2"}, {"main/amd64": "3", "main/arm64": "2"}
    for where, name in ((R, "plan"), (R.Maker, "add"), (SiteDB, "put_combined"), (SiteDB, "set_recipe"),
                        (R, "_drop_superseded"), (A, "choose"), (A, "ensure_state"), (SiteDB, "begin_switch"),
                        (S, "_run"), (SiteDB, "record_applied")):
        shutil.rmtree(root)
        shutil.copytree(seed, root, symlinks=True)
        with monkeypatch.context() as m:
            m.setattr(where, name, kill)
            with pytest.raises(Killed):
                apply(root, bundle)
        assert apt_sees(root) in (old, new), name
        apply(root, bundle)
        assert apt_sees(root) == new, name
        assert ops.verify(home) == [], name


def test_pinned_and_held_store_it(both, tmp_path):
    root, home = both
    ops.serve(home, "U", "2026-11-01", "noble")
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "1"}
    ops.forward(home, "U")
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}
    ops.hold(home, "U")
    lines = apply(root, apt_bundle(tmp_path, "elm", 4, ["arm64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"} and any("(held)" in x for x in lines)
    ops.forward(home, "U")
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "4"}


def test_a_lag_reaches_the_recipe(both, tmp_path, monkeypatch):
    from mmw.site import timeline
    root, home = both
    ops.set_track_lag(home, "U", "noble", "3d")
    monkeypatch.setattr(timeline, "_now", lambda: at(6))
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "oak", 5, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}
    monkeypatch.setattr(timeline, "_now", lambda: at(8))
    ops.catch_up(home)
    assert apt_sees(root) == {"main/amd64": "5", "main/arm64": "2"}


def test_clean_up_keeps_what_the_recipe_needs(both, tmp_path):
    root, home = both
    for n in range(3, 8):
        apply(root, apt_bundle(tmp_path, "oak", n, ["amd64"]))
    ops.keep_here(home, 1)
    ops.clean(home)
    assert apt_sees(root) == {"main/amd64": "7", "main/arm64": "2"}
    apply(root, apt_bundle(tmp_path, "oak", 8, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "8", "main/arm64": "2"} and ops.verify(home) == []


def test_clean_up_counts_a_day_once(both, tmp_path):
    root, home = both
    for n in range(3, 8):
        apply(root, apt_bundle(tmp_path, "oak", n, ["amd64"]))
    ops.keep_here(home, 3)
    gone = {i.date for i in ops.clean_plan_here(home)}
    assert gone and not gone & {"2026-11-05", "2026-11-06", "2026-11-07"}


def test_the_history_reads_day_by_day(both, tmp_path):
    root, home = both
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    with SiteDB(home) as db:
        said = notes(db, KEY)
        points = db.points(_track(db).id)
        combined = [p for p in points if made(db, p)]
    lines = {(p.date, said[p.id]) for p in points}
    assert len(lines) == len(points), said                          # no two lines alike
    assert [said[p.id] for p in points if p.date == at(3)][1] == "amd64 · main · in that day's combined point"
    rows = ops.point_rows(home, "U")
    newest = combined[0]
    assert rows[newest.id]["changes"] == [0, 0, 1, 0]               # one upgrade since the day before, no arm64 gone
    (d,) = ops.diff(home, "U", "2026-11-02", None, "noble")
    assert d.changes.counts == (0, 0, 1, 0)
    assert ops.diff(home, "U", "2026-11-02", "2026-11-03", "noble")[0].changes.counts == (0, 0, 1, 0)
    dated = root / BASE / "@2026-11-03/dists/noble"
    assert (dated / "main/binary-arm64/Packages.gz").exists() and (dated / "main/binary-amd64/Packages.gz").exists()


def test_stop_serves_the_newest_again(both, tmp_path):
    root, home = both
    said = change(home, "U", stop=True, dry_run=True).lines
    assert any("no longer served: amd64" in x for x in said), said
    change(home, "U", stop=True)
    assert apt_sees(root) == {"main/arm64": "2"}
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "3"}
    assert "also had arm64" in " ".join(_said(home))
    with pytest.raises(LookupError, match="isn't combined"):
        change(home, "U", again=True)


def test_edit_the_recipe(both, tmp_path):
    root, home = both
    keys = Keyring(home)
    keys.generate("other")
    keys.stop_agent()
    r = change(home, "U", key="other")
    assert r.key_url == f"{BASE}/mmw-keys/other.gpg" and (root / r.key_url).exists()
    change(home, "U", arches=["arm64"])
    assert apt_sees(root) == {"main/arm64": "2"}
    change(home, "U", arches=["amd64", "arm64"])                    # what is still here comes back
    assert apt_sees(root) == {"main/amd64": "1", "main/arm64": "2"}
    assert recipes(home)[0]["arches"] == ["amd64", "arm64"]
    with pytest.raises(ValueError, match="no signing key"):
        change(home, "U", key="gone")


def test_a_combined_point_of_an_older_mmw_is_no_recipe(both, tmp_path):
    """What 1.5 left: a point, and which days it is from. It is served until a
    newer one comes; what then goes is said."""
    import json
    root, home = both
    with SiteDB(home) as db:
        t = _track(db)
        p = next(p for p in db.points(t.id) if made(db, p))
        db.set_meta(f"combined:{t.id}:{p.ident}", json.dumps({"key": "site", "from": ["2026-11-01", "2026-11-02"]}))
        db._conn.execute("ALTER TABLE tracks DROP COLUMN recipe")
        db._conn.execute("PRAGMA user_version=3")
        db.commit()
    ops.forward(home, "U")
    assert apt_sees(root) == {"main/amd64": "1", "main/arm64": "2"}
    lines = apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(root) == {"main/amd64": "3"}
    assert any("also had arm64: mmw site combine 'U'" in x for x in lines)
    change(home, "U", days=["2026-11-02", "2026-11-03"], key="site")
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}


def test_a_database_an_older_mmw_used_meanwhile(both, tmp_path):
    """An older mmw serves the newest point (it knows no recipe): the next
    apply of this one goes on from there."""
    root, home = both
    with SiteDB(home) as db:
        t, recipe = _track(db), Recipe.of(_track(db))
        db.set_recipe(t.id, None)
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "elm", 4, ["arm64"]))
    with SiteDB(home) as db:
        db.set_recipe(t.id, recipe.text())
    assert "not up to date" in " ".join(_said(home))
    apply(root, apt_bundle(tmp_path, "elm", 5, ["arm64"]))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "5"}


@pytest.mark.parametrize("seed", range(6))
def test_any_order_ends_the_same(far, tmp_path, seed):
    root, home = far
    rng = random.Random(seed)
    apply(root, apt_bundle(tmp_path, "oak", 1, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "elm", 2, ["arm64"]))
    change(home, "U", days=["2026-11-01", "2026-11-02"], key="site")
    todo = [("oak", n, "amd64") for n in (3, 5, 7)] + [("elm", n, "arm64") for n in (4, 6)]
    rng.shuffle(todo)
    have = {"main/amd64": 1, "main/arm64": 2}
    for network, n, arch in todo:
        apply(root, apt_bundle(tmp_path, network, n, [arch]))
        have[f"main/{arch}"] = max(have[f"main/{arch}"], n)
        assert apt_sees(root) == {k: str(v) for k, v in have.items()}
        if rng.random() < .4:
            try:
                ops.clean(home)
            except sqlite3.Error:
                raise
    assert ops.verify(home) == []


def test_local_packages_on_a_combined_suite(both, tmp_path):
    """The site's own signature goes over the combined one, bundle after bundle."""
    from debs import make_deb
    from mmw.site.layers import add_site_packages
    from mmw.site.store import Store
    root, home = both
    deb = make_deb(tmp_path / "debs", "mine", "1.0", "amd64")
    with SiteDB(home) as db:
        add_site_packages(home, db, Store(root), KEY, [deb], suite="noble", component="main", signing="resign", key="site")
    ops.relayer(home, "U")
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    import gzip
    said = gzip.decompress((root / BASE / "dists/noble/main/binary-amd64/Packages.gz").read_bytes()).decode()
    assert "Package: mine" in said and "Version: 3.0" in said
    assert (root / BASE / "dists/noble/main/binary-arm64/Packages.gz").exists() and ops.verify(home) == []


def test_a_dry_run_says_the_suite_is_kept_combined(both, tmp_path):
    from mmw.site.apply import apply_bundle
    _root, home = both
    said = apply_bundle(home, apt_bundle(tmp_path, "oak", 3, ["amd64"]), dry_run=True).lines
    assert any("is kept combined" in x for x in said)
