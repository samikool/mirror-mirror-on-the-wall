"""PyPI and VS Code kept merged: what every network sends, the newest word on each file."""
import pytest
from two_networks import (
    apply, extension, pypi_bundle, pypi_sees, record, vscode_bundle, vscode_sees,
)

from mmw.site import home as H
from mmw.site import ops
from mmw.site.combine import change, notes
from mmw.site.db import SiteDB
from mmw.site.recipe import made


@pytest.fixture
def far(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = (tmp_path / "srv").resolve()
    return root, H.init_root(root, name="main", set_id="s1", network="oak")


def W(name, version="1.0", **kw):
    return record(name, version, **kw)


def _live(folder, pattern):
    """The files served now (the dated trees keep each day as it was)."""
    return [p for p in folder.rglob(pattern) if "/@" not in str(p)]


def fn(name, version="1.0"):
    return f"{name}-{version}-py3-none-any.whl"


@pytest.fixture
def merged(far, tmp_path):
    root, home = far
    apply(root, pypi_bundle(tmp_path, "oak", 1, [W("alpha"), W("both")]))
    lines = apply(root, pypi_bundle(tmp_path, "elm", 2, [W("beta"), W("both")]))
    assert set(pypi_sees(root)) == {fn("beta"), fn("both")}
    assert any("no longer served: alpha 1.0" in x and "mmw site combine 'PyPI' serves both" in x for x in lines)
    change(home, "PyPI")
    assert set(pypi_sees(root)) == {fn("alpha"), fn("beta"), fn("both")}
    return root, home


def test_the_merge_grows_with_every_bundle(merged, tmp_path):
    root, home = merged
    lines = apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0"), W("both")]))
    assert set(pypi_sees(root)) == {fn("alpha"), fn("alpha", "2.0"), fn("beta"), fn("both")}
    assert any("combined: elm 2026-11-02, 1 day behind · oak 2026-11-03" in x for x in lines)
    apply(root, pypi_bundle(tmp_path, "elm", 4, [W("gamma")]))
    assert set(pypi_sees(root)) == {fn("alpha"), fn("alpha", "2.0"), fn("beta"), fn("both"), fn("gamma")}
    assert ops.narrowing(home, "pypi") == ["combined: elm 2026-11-04 · oak 2026-11-03, 1 day behind"]
    assert ops.verify(home) == []


def test_ten_days_one_network_slow(far, tmp_path):
    root, home = far
    want, started = set(), False
    for day in range(1, 14):
        for network, n in (("oak", day), ("elm", day - 3)):
            if not 1 <= n <= 10 or (network, n) in (("oak", 4), ("elm", 6)):       # lost
                continue
            name = "alpha" if network == "oak" else "beta"
            made_at = f"202611{n:02d}T{'00' if network == 'oak' else '06'}0000Z"
            apply(root, pypi_bundle(tmp_path, network, n, [W(name, f"{n}.0"), W("both")], made=made_at))
            want |= {fn(name, f"{n}.0"), fn("both")}
            if started:
                assert set(pypi_sees(root)) == want, (network, n)
        if day == 4:
            change(home, "pypi")
            started, want = True, {fn("alpha", "3.0"), fn("beta", "1.0"), fn("both")}      # each network's newest
            assert set(pypi_sees(root)) == want
    assert ops.verify(home) == [] and ops.verify_points(home) == []


def test_the_newest_word_wins_and_an_older_one_never_undoes_it(merged, tmp_path):
    root, _home = merged
    apply(root, pypi_bundle(tmp_path, "elm", 5, [W("both", yanked="broken", requires_python=">=3.9")]))
    assert pypi_sees(root)[fn("both")][1:] == [True, ">=3.9"]
    apply(root, pypi_bundle(tmp_path, "oak", 4, [W("both"), W("late")]))          # late: from before the yank
    assert pypi_sees(root)[fn("both")][1:] == [True, ">=3.9"] and fn("late") in pypi_sees(root)
    apply(root, pypi_bundle(tmp_path, "oak", 6, [W("other")]))                    # a point without the project
    assert pypi_sees(root)[fn("both")][1] is True
    apply(root, pypi_bundle(tmp_path, "oak", 7, [W("both")]))                     # un-yanked upstream since
    assert pypi_sees(root)[fn("both")][1:] == [False, None]


def test_a_word_from_between_two_points(merged, tmp_path):
    """The day of each word is kept, not only the day of the merge."""
    root, _home = merged
    apply(root, pypi_bundle(tmp_path, "elm", 6, [W("beta", "6.0")]))              # says nothing of `both`
    apply(root, pypi_bundle(tmp_path, "oak", 5, [W("both", yanked=True)]))        # older than the merge, newer on it
    assert pypi_sees(root)[fn("both")][1] is True


def test_one_name_two_contents(merged, tmp_path):
    root, home = merged
    lines = apply(root, pypi_bundle(tmp_path, "oak", 3, [W("both", body=b"other bytes")]))
    assert pypi_sees(root)[fn("both")][0] == b"other bytes"
    assert sum("came with two contents" in x for x in lines) == 1
    assert len(_live(root / "files.pythonhosted.org", "both-1.0*.whl")) == 1
    lines = apply(root, pypi_bundle(tmp_path, "elm", 4, [W("both")]))             # and back: said once
    assert pypi_sees(root)[fn("both")][0] != b"other bytes" and not any("two contents" in x for x in lines)


def test_block_and_unblock(merged, tmp_path):
    root, home = merged
    said = change(home, "PyPI", block=["Alpha", "never.seen"], dry_run=True).lines
    assert any("1 package no longer served: alpha 1.0" in x for x in said), said
    change(home, "PyPI", block=["Alpha", "never.seen"])
    assert set(pypi_sees(root)) == {fn("beta"), fn("both")}
    assert not _live(root / "files.pythonhosted.org", "alpha*")
    assert not (root / "pypi.org/simple/alpha").exists()
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0"), W("never-seen")]))
    assert set(pypi_sees(root)) == {fn("beta"), fn("both")}
    assert "blocked: alpha, never-seen" in ops.narrowing(home, "pypi")[0]
    change(home, "PyPI", unblock=["alpha", "never-seen"])
    assert {fn("alpha"), fn("alpha", "2.0"), fn("never-seen")} <= set(pypi_sees(root))


def test_started_again_from_the_newest_points(merged, tmp_path):
    root, home = merged
    change(home, "pypi", block=["gamma"])
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0")]))
    apply(root, pypi_bundle(tmp_path, "elm", 4, [W("beta", "2.0"), W("gamma")]))
    change(home, "pypi")
    assert set(pypi_sees(root)) == {fn("alpha", "2.0"), fn("beta", "2.0")}        # what was blocked stays blocked
    change(home, "pypi", days=["2026-11-01", "2026-11-04"])
    assert set(pypi_sees(root)) == {fn("alpha"), fn("both"), fn("beta", "2.0")}


def test_a_bundle_with_everything_is_served_as_it_came(merged, tmp_path):
    root, home = merged
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha"), W("beta"), W("both")]))
    with SiteDB(home) as db:
        (t,) = db.tracks("pypi")
        assert made(db, db.point(ops._served_points(db, "pypi")[t.id])) is None
    apply(root, pypi_bundle(tmp_path, "elm", 4, [W("delta")]))
    assert set(pypi_sees(root)) == {fn("alpha"), fn("beta"), fn("both"), fn("delta")}


def test_the_same_content_on_another_day_is_no_new_line(merged, tmp_path):
    root, home = merged
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha"), W("both")]))
    apply(root, pypi_bundle(tmp_path, "oak", 4, [W("alpha"), W("both")]))
    with SiteDB(home) as db:
        (t,) = db.tracks("pypi")
        points = db.points(t.id)
        assert len(points) == 3 and sum(made(db, p) is not None for p in points) == 1
        assert notes(db, "pypi")[points[0].id] == "combined from elm 2026-11-02, 2 days behind · oak 2026-11-04"


def test_stop_and_hold(merged, tmp_path):
    root, home = merged
    ops.hold(home, "pypi")
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0")]))
    assert fn("alpha", "2.0") not in pypi_sees(root)
    ops.forward(home, "pypi")
    assert {fn("alpha"), fn("alpha", "2.0"), fn("beta")} <= set(pypi_sees(root))
    assert any("no longer served" in x for x in change(home, "pypi", stop=True, dry_run=True).lines)
    change(home, "pypi", stop=True)
    assert set(pypi_sees(root)) == {fn("alpha", "2.0")}


def test_local_packages_stay_on_top(merged, tmp_path):
    from dists import make_wheel
    from mmw.site.pypi_layer import add_pypi_packages
    root, home = merged
    add_pypi_packages(home, [make_wheel(tmp_path / "in", "mine", "1.0")])
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0")]))
    assert {fn("mine"), fn("alpha", "2.0"), fn("beta")} <= set(pypi_sees(root))


def test_only_the_pages_of_what_changed_are_written(merged, tmp_path, monkeypatch):
    from mmw.providers.pypi import simple
    root, _home = merged
    seen, real = [], simple.shards
    monkeypatch.setattr(simple, "shards", lambda entries: (seen.append([e["name"] for e in entries]), real(entries))[1])
    apply(root, pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0"), W("both")]))
    merged_ones = [names for names in seen if names != []]
    assert ["alpha"] in merged_ones and not any("beta" in names for names in merged_ones[-1:])


# ── VS Code ──────────────────────────────────────────────────────────────────

E = extension


@pytest.fixture
def code(far, tmp_path):
    root, home = far
    apply(root, vscode_bundle(tmp_path, "oak", 1, [E("p.alpha", "1.0.0", "linux-x64"), E("p.both", "1.0.0", "linux-x64")],
                              builds=[("server-linux-x64", "c1")], malicious=[]))
    apply(root, vscode_bundle(tmp_path, "elm", 2, [E("q.beta", "1.0.0"), E("p.both", "1.0.0", "win32-x64")],
                              builds=[("win32-x64", "c1")], malicious=[]))
    change(home, "VS Code")
    return root, home


def test_extensions_by_version_and_platform(code, tmp_path):
    root, home = code
    assert vscode_sees(root) == {"p.alpha": ["1.0.0 linux-x64"], "p.both": ["1.0.0 linux-x64", "1.0.0 win32-x64"],
                                 "q.beta": ["1.0.0 any"], "server-linux-x64": "c1", "win32-x64": "c1"}
    apply(root, vscode_bundle(tmp_path, "oak", 3, [E("p.both", "1.10.0", "linux-x64")],
                              builds=[("server-linux-x64", "c1"), ("server-linux-x64", "c3")], malicious=[]))
    sees = vscode_sees(root)
    assert sees["p.both"] == ["1.10.0 linux-x64", "1.0.0 linux-x64", "1.0.0 win32-x64"] and sees["p.alpha"]
    assert sees["server-linux-x64"] == "c3" and sees["win32-x64"] == "c1"
    with SiteDB(home) as db:                                                    # both publishers' hosts
        assert {"p.gallerycdn.vsassets.io", "q.gallerycdn.vsassets.io"} <= set(db.repo_state("vscode").bases)
    assert ops.verify(home) == []


def test_a_late_point_names_no_latest(code, tmp_path):
    root, _home = code
    apply(root, vscode_bundle(tmp_path, "oak", 5, [E("p.alpha", "5.0.0", "linux-x64")],
                              builds=[("server-linux-x64", "c5")], malicious=[]))
    apply(root, vscode_bundle(tmp_path, "elm", 4, [E("q.beta", "4.0.0")],
                              builds=[("server-linux-x64", "c4")], malicious=["p.alpha"]))
    sees = vscode_sees(root)
    assert sees["server-linux-x64"] == "c5" and sees["q.beta"] == ["4.0.0 any", "1.0.0 any"]
    assert "p.alpha" in sees                                                    # an older list says nothing now


def test_the_newest_malicious_list_empties_the_merge_of_what_it_names(code, tmp_path):
    root, _home = code
    lines = apply(root, vscode_bundle(tmp_path, "oak", 3, [E("p.both", "1.0.0", "linux-x64")], malicious=["Q.beta"]))
    assert "q.beta" not in vscode_sees(root) and not _live(root / "q.gallerycdn.vsassets.io", "*VSIXPackage")
    assert any("q.beta is on the malicious list of 2026-11-03 — gone from the merge" in x for x in lines)
    apply(root, vscode_bundle(tmp_path, "elm", 4, [E("p.gamma", "1.0.0")]))      # no list of its own: the last one stands
    assert "q.beta" not in vscode_sees(root)
    assert b'"day": 3' in (root / "main.vscode-cdn.net/extensions/marketplace.json").read_bytes()


def test_one_version_two_contents(code, tmp_path):
    root, _home = code
    lines = apply(root, vscode_bundle(tmp_path, "oak", 3, [E("q.beta", "1.0.0", body=b"rebuilt")], malicious=[]))
    (vsix,) = _live(root / "q.gallerycdn.vsassets.io", "*VSIXPackage")
    assert vsix.read_bytes() == b"rebuilt" and sum("two contents" in x for x in lines) == 1
    apply(root, vscode_bundle(tmp_path, "elm", 1, [E("q.beta", "1.0.0", body=b"older")], made="20261102T120000Z"))
    assert vsix.read_bytes() == b"rebuilt"


def test_block_an_extension(code, tmp_path):
    root, home = code
    change(home, "vscode", block=["P.Both"])
    assert "p.both" not in vscode_sees(root) and "p.alpha" in vscode_sees(root)
    with pytest.raises(ValueError, match="no extension id"):
        change(home, "vscode", block=["both"])
    change(home, "vscode", unblock=["p.both"])
    assert vscode_sees(root)["p.both"] == ["1.0.0 linux-x64", "1.0.0 win32-x64"]


@pytest.mark.parametrize("kind", ["pypi", "vscode"])
def test_a_kill_anywhere_leaves_old_or_new(far, tmp_path, monkeypatch, kind):
    import shutil

    from mmw.site import apply as A
    from mmw.site import recipe as R
    from mmw.site import switch as S
    root, home = far
    if kind == "pypi":
        first = [pypi_bundle(tmp_path, "oak", 1, [W("alpha")]), pypi_bundle(tmp_path, "elm", 2, [W("beta")])]
        third, sees = pypi_bundle(tmp_path, "oak", 3, [W("alpha", "2.0")]), pypi_sees
    else:
        first = [vscode_bundle(tmp_path, "oak", 1, [E("p.alpha", "1.0.0")]),
                 vscode_bundle(tmp_path, "elm", 2, [E("q.beta", "1.0.0")])]
        third, sees = vscode_bundle(tmp_path, "oak", 3, [E("p.alpha", "2.0.0")]), vscode_sees
    for b in first:
        apply(root, b)
    change(home, kind)
    old, seed = sees(root), tmp_path / "seed"
    shutil.copytree(root, seed, symlinks=True)
    apply(root, third)
    new = sees(root)
    assert old != new and set(old) <= set(new)

    class Killed(BaseException):
        pass

    def kill(*_a, **_k):
        raise Killed
    for where, name in ((R, "plan"), (R.Maker, "add"), (SiteDB, "put_combined"), (SiteDB, "set_recipe"),
                        (R, "_drop_superseded"), (A, "choose"), (A, "ensure_state"), (SiteDB, "begin_switch"),
                        (S, "_run"), (SiteDB, "record_applied")):
        shutil.rmtree(root)
        shutil.copytree(seed, root, symlinks=True)
        with monkeypatch.context() as m:
            m.setattr(where, name, kill)
            with pytest.raises(Killed):
                apply(root, third)
        assert sees(root) == old or name == "record_applied", name
        apply(root, third)
        assert sees(root) == new and ops.verify(home) == [], name


@pytest.mark.parametrize("seed", range(8))
def test_any_order_and_loss_ends_with_the_newest_word(far, tmp_path, seed):
    """A model: every file any network has brought, as the newest point naming it says; blocked ones out."""
    import random
    root, home = far
    rng, words, newest, blocked, wheels = random.Random(seed), {}, {}, set(), ["a", "b", "c", "d"]

    def content():
        out = {}
        for name in rng.sample(wheels, rng.randint(1, 4)):
            for v in rng.sample(["1.0", "2.0", "3.0"], rng.randint(1, 2)):
                out[name, v] = (rng.random() < .3, rng.choice([None, ">=3.9"]), rng.choice([None, b"other"]))
        return out

    def bundle(network, day):
        c = content()
        return network, day, c, pypi_bundle(tmp_path, network, day, [
            W(n, v, yanked=y, requires_python=r, body=b and b + f"{n}{v}".encode()) for (n, v), (y, r, b) in c.items()])

    def bring(network, day, c, path):
        apply(root, path)
        if day > newest.get(network, 0):                       # an older bundle of the same network changes nothing
            newest[network] = day
            for key, word in c.items():
                if day > words.get(key, (0,))[0]:
                    words[key] = (day, word)
    first = [bundle("oak", 1), bundle("elm", 2)]
    for b in first:
        bring(*b)
    change(home, "pypi")
    todo = [bundle(rng.choice(["oak", "elm"]), day) for day in range(3, 12)]
    while todo:
        b = todo.pop(0 if rng.random() < .6 else rng.randrange(len(todo)))
        if rng.random() < .15:
            continue                                           # lost
        bring(*b)
        if rng.random() < .3:
            name = rng.choice(wheels)
            change(home, "pypi", **{"unblock" if name in blocked else "block": [name]})
            blocked ^= {name}
        if rng.random() < .2:
            change(home, "pypi", again=True)
        want = {fn(n, v): [b and b + f"{n}{v}".encode() or f"{n} {v} py3-none-any".encode(), y, r]
                for (n, v), (_day, (y, r, b)) in words.items() if n not in blocked}
        assert pypi_sees(root) == want
    assert ops.verify(home) == [] and ops.verify_points(home) == []
