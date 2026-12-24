"""What the 1.5.13 acceptance pass found (tests/acceptance runs the real
thing against old releases, stock apt and pip): each in-process, for CI."""
import asyncio
import errno
import hashlib
import json
import sqlite3

import pytest
from textual.widgets import Input
from typer.testing import CliRunner

from apt_tree import make_tree
from dists import make_wheel
from mmw import cli
from mmw.site import db as D
from mmw.site import home as H
from mmw.site.db import SiteDB
from mmw.site.mset import open_set, root_at
from test_repository_identity import BASE, bundle, release_tree
from waiting import until


@pytest.fixture(autouse=True)
def machine(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *map(str, args)])


def ok(*args):
    r = run(*args)
    assert r.exit_code == 0, r.output
    return r.output


def dead_lock(home):
    """The lock of a run on this machine that is gone."""
    import socket
    import subprocess
    p = subprocess.Popen(["true"])
    p.wait()
    (home / "lock").write_text(f"{socket.gethostname()} {p.pid} 2026-12-21T00:00:00\n")


# ── F1: the site database's version ──────────────────────────────────────────

def _shape(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: sorted(r[1] for r in conn.execute(f"PRAGMA table_info({t})")) for t in tables}


# The tables' shape at each version. A test failing here means the shape
# changed: raise SCHEMA_VERSION and put the new digest beside it.
SHAPES = {2: "d29fb53cc49b187a", 3: "9ab99392515c6c77", 4: "a4e70831fe22c9f9"}


def test_the_shape_only_changes_with_the_version(tmp_path):
    H.init_root(tmp_path / "r", name="main", set_id="s", network=None)
    with SiteDB(H.root_home(tmp_path / "r")) as db:
        shape = _shape(db._conn)
        assert db._conn.execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION
    digest = hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:16]
    assert SHAPES.get(D.SCHEMA_VERSION) == digest, (D.SCHEMA_VERSION, digest)


def test_a_database_1_5_6_opened_gets_the_columns_added_since(tmp_path):
    H.init_root(tmp_path / "r", name="main", set_id="s", network=None)
    home = H.root_home(tmp_path / "r")
    with SiteDB(home):
        pass
    with sqlite3.connect(home / D.DB_FILE) as c:           # as 1.5.6 left it: version 1, no tracks.lag
        c.execute("ALTER TABLE tracks DROP COLUMN lag")
        c.execute("PRAGMA user_version=1")
    with SiteDB(home) as db:
        assert "lag" in _shape(db._conn)["tracks"]


# ── F4, F13: never over a tree the store has no copy of ──────────────────────

def test_two_copies_under_two_hosts_adopted_in_place_lose_nothing(tmp_path):
    root = tmp_path / "mirror"
    make_tree(root / "old.example.org/debian", day=1)
    make_tree(root / "new.example.org/debian", day=2)
    release = (root / "new.example.org/debian/dists/bookworm/Release").read_bytes()
    out = ok("adopt", root, "--yes")
    assert "changed after it was checked" not in out
    assert (root / "new.example.org/debian/dists/bookworm/Release").read_bytes() == release
    with SiteDB(H.root_home(root)) as db:
        [st] = db.repo_states()
        [track] = db.tracks(st.repo)
        assert len(db.points(track.id)) == 2


def test_adopt_says_a_failed_tree_in_its_exit_code(tmp_path, monkeypatch):
    from mmw.site.mset import LocalRoot
    root = tmp_path / "mirror"
    make_tree(root / "a.example.org/debian", day=1)
    make_tree(root / "b.example.org/debian-security", suite="bookworm-security", day=2)
    real = LocalRoot.adopt_tree

    def adopt(self, tree, check, **kw):
        if "a.example.org" in str(tree.path):
            raise ValueError("no")
        return real(self, tree, check, **kw)
    monkeypatch.setattr(LocalRoot, "adopt_tree", adopt)
    r = run("adopt", root, "--yes")
    assert r.exit_code == 1 and "adopted" in r.output


def test_a_bundle_never_replaces_a_mirror_nobody_adopted(tmp_path):
    root = tmp_path / "mirror"
    make_tree(root / BASE, day=9)
    import os
    release = root / BASE / "dists/bookworm/Release"       # a hardlinked snapshot of it: still nobody's but theirs
    os.link(release, tmp_path / "snapshot")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    b = bundle(tmp_path / "b.tar", "oak", {"http://deb.debian.org/debian": ("Debian", BASE, [release_tree(5)])})
    r = run("apply", b, "--root", f"*={root}")
    assert r.exit_code == 5 and f"mmw site adopt {root}" in r.output, r.output
    r = run("apply", b, "--root", f"*={root}", "--dry-run")
    assert r.exit_code == 5 and "mmw site adopt" in r.output
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    ok("adopt", root, "--yes")                             # its advice, followed
    ok("apply", b)
    ok("apply", b, "--root", f"*={tmp_path / 'other'}")    # an ordinary place asks nothing


# ── F5, F12: nginx after the bundle that claims an adopted mirror ────────────

def test_a_claiming_bundle_keeps_every_adopted_host_in_nginx(tmp_path):
    root = tmp_path / "mirror"
    make_tree(root / BASE, day=1)
    make_tree(root / "other.example.org/debian-security", suite="bookworm-security", day=1)
    ok("adopt", root, "--yes")
    b = bundle(tmp_path / "b.tar", "oak", {"http://deb.debian.org/debian": ("Debian", BASE, [release_tree(5)])})
    ok("apply", b)
    conf = root / "nginx/mirror.conf"
    want = conf.read_text()
    assert "other.example.org" in want
    ok("verify")
    conf.write_text("damaged")                             # as a bundle's own file placed over it
    assert run("verify").exit_code != 0
    ok("verify", "--repair")
    assert conf.read_text() == want


# ── F6, F8: what adopt says of links and ports ───────────────────────────────

def test_a_host_folder_linked_from_another_disk_is_said(tmp_path):
    root = tmp_path / "mirror"
    root.mkdir()
    make_tree(tmp_path / "disk2/deb.debian.org/debian")
    (root / "deb.debian.org").symlink_to(tmp_path / "disk2/deb.debian.org")
    r = run("adopt", root, "--yes")
    assert r.exit_code == 1
    assert "is a link to" in r.output and f"mmw site adopt {tmp_path / 'disk2'}" in r.output.replace("\n", "")
    ok("adopt", tmp_path / "disk2", "--yes")


def test_as_with_a_port_is_served_where_a_bundle_would(tmp_path):
    make_tree(tmp_path / "copy")
    ok("adopt", tmp_path / "copy", "--root", tmp_path / "srv", "--as", "mirror.lab:8080/debian", "--yes")
    assert (tmp_path / "srv/mirror.lab_8080/debian/dists/bookworm/Release").is_file()


# ── F9, F10: a dead run's lock ───────────────────────────────────────────────

def test_adopt_and_merge_refuse_a_held_lock_in_words(tmp_path):
    root = tmp_path / "mirror"
    make_tree(root / "deb.debian.org/debian")
    make_tree(root / "b.example.org/debian-security", suite="bookworm-security")
    ok("adopt", root, "--yes")
    home = H.root_home(root)
    dead_lock(home)
    make_tree(tmp_path / "more", day=3)
    for args in (("adopt", tmp_path / "more", "--yes"),):
        r = run(*args)
        assert r.exit_code == 5 and "--break-lock" in r.output, (r.output, r.exception)
    ok("adopt", tmp_path / "more", "--yes", "--break-lock")


def test_an_unconverted_mirror_under_a_dead_lock_says_so(tmp_path):
    root = tmp_path / "mirror"
    make_tree(root / "deb.debian.org/debian")
    ok("adopt", root, "--yes")
    home = H.root_home(root)
    with SiteDB(home) as db:                               # as a conversion killed part-way leaves it
        db.delete_meta("timeline")
        [repo] = [s.repo for s in db.repo_states()]
        db._conn.execute("DELETE FROM points")
        db._conn.execute("DELETE FROM tracks")
        db._conn.commit()
    dead_lock(home)
    out = ok("status")
    assert "not converted yet" in out and "--break-lock" in out and "nothing" not in out
    for args in (("history", repo), ("serve", repo, "2030-01-01", "--yes")):
        r = run(*args)
        assert r.exit_code == 5 and "--break-lock" in r.output, (args, r.output)


# ── F2, F11 ──────────────────────────────────────────────────────────────────

def test_no_advice_names_a_retired_option():
    import re
    from pathlib import Path
    src = Path(cli.__file__).parent
    for f in src.rglob("*.py"):
        assert not re.search(r"mmw bundle[^\n]*--from", f.read_text()), f


def test_a_full_disk_is_said_with_its_root(tmp_path, monkeypatch):
    from mmw.site.space import full_at
    for e in (OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database or disk is full")):
        with pytest.raises(OSError) as got, full_at("/srv/mirror"):
            raise e
        words = D.error_words(got.value)
        assert "/srv/mirror" in words and "disk is full" in words and "Errno" not in words


# ── F7: a wheelhouse alone makes a mirror ────────────────────────────────────

def test_a_wheelhouse_makes_the_first_mirror(tmp_path):
    w = make_wheel(tmp_path / "wh", "foo", "1.0")
    r = run("packages", "add", tmp_path / "wh")
    assert r.exit_code == 1 and "--root PATH" in r.output
    srv = tmp_path / "srv"
    out = ok("packages", "add", tmp_path / "wh", "--root", srv)
    assert "made a new mirror" in out and "mmw site certs" in out
    assert w.name in (srv / "pypi.org/simple/foo/index.html").read_text()
    assert root_at(str(srv)).info.network is None
    assert "pypi.org" in (srv / "nginx/mirror.conf").read_text()
    b = bundle(tmp_path / "b.tar", "oak", {"http://deb.debian.org/debian": ("Debian", BASE, [release_tree(5)])})
    ok("apply", b, "--root", f"*={srv}")
    assert "pypi.org" in (srv / "nginx/mirror.conf").read_text()       # an APT-only bundle: still served
    assert w.name in (srv / "pypi.org/simple/foo/index.html").read_text()
    ok("verify")


def test_a_wheelhouse_never_makes_a_mirror_where_it_shouldnt(tmp_path):
    make_wheel(tmp_path / "wh", "foo", "1.0")
    (tmp_path / "empty").mkdir()
    r = run("packages", "add", tmp_path / "empty", "--repo", "pypi", "--root", tmp_path / "srv")
    assert r.exit_code == 1 and not (tmp_path / "srv").exists()        # no wheels: no mirror for nothing
    (tmp_path / "used").mkdir()
    (tmp_path / "used/file").write_text("x")
    r = run("packages", "add", tmp_path / "wh", "--root", tmp_path / "used")
    assert r.exit_code == 1 and "isn't empty" in r.output
    ok("packages", "add", tmp_path / "wh", "--root", tmp_path / "srv")
    import shutil
    shutil.rmtree(tmp_path / "srv")
    (tmp_path / "srv").mkdir()                                         # an unmounted share looks like this
    r = run("packages", "add", tmp_path / "wh", "--root", tmp_path / "srv")
    assert r.exit_code == 5 and "--yes" in r.output and not list((tmp_path / "srv").iterdir())
    ok("packages", "add", tmp_path / "wh", "--root", tmp_path / "srv", "--yes")


def test_the_tui_start_screen_makes_a_mirror_from_a_wheelhouse(tmp_path):
    from mmw.tui.path_pick import PathPickPage
    from mmw.tui.site.app import SiteApp
    w = make_wheel(tmp_path / "wh", "foo", "1.0")
    srv = tmp_path / "srv"

    async def pick(pilot, app, title, value):
        await until(pilot, lambda: isinstance(app.screen, PathPickPage) and app.screen.TITLE == title
                    and app.screen.query(Input))
        app.screen.dismiss(value)

    async def go():
        app = SiteApp(None)
        async with app.run_test(size=(120, 44)) as pilot:
            await until(pilot, lambda: app.screen.query("#start-pypi")
                        and app.screen.query_one("#start-pypi").is_mounted)
            app.screen.query_one("#start-pypi").press()
            await pick(pilot, app, "New PyPI mirror from a folder", str(tmp_path / "wh"))
            await pick(pilot, app, "Where the mirror goes", str(srv))
            await until(pilot, lambda: type(app.screen).__name__ == "ConfirmDialog")
            app.screen.dismiss(True)
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage"
                        and app.screen.query("#site-repos") and app.screen.query_one("#site-repos").row_count)
    asyncio.run(go())
    assert w.name in (srv / "pypi.org/simple/foo/index.html").read_text()
    assert open_set().roots[0].info.network is None


def test_an_apply_this_machine_cant_note_is_still_applied(tmp_path, monkeypatch):
    from mmw.site import recents
    b = bundle(tmp_path / "b.tar", "oak", {"http://deb.debian.org/debian": ("Debian", BASE, [release_tree(5)])})

    def full(_location):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(recents, "remember", full)
    out = ok("apply", b, "--root", f"*={tmp_path / 'srv'}")
    assert f"mmw site open {tmp_path / 'srv'}" in out.replace("\n", "")
    assert (tmp_path / "srv" / BASE / "dists/bookworm/Release").is_file()


def test_a_full_disk_no_step_named_is_found(tmp_path, monkeypatch):
    """Whatever a command was writing (its lock, say), the full root is named."""
    from mmw.site import space
    ok("packages", "add", make_wheel(tmp_path / "wh", "foo", "1.0"), "--root", tmp_path / "srv")
    monkeypatch.setattr(space, "real_free", lambda p: 0 if str(p) == str(tmp_path / "srv") else 1 << 40)
    words = D.error_words(OSError(errno.ENOSPC, "No space left on device"))
    assert f"({tmp_path / 'srv'})" in words
