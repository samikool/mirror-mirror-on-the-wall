"""A machine with no mirror yet: `mmw site adopt MIRROR` makes the mirror
folder you already have an mmw mirror, in place — its files served where
they are, nothing moved or copied, no bundle first. A tree laid out by host
(MIRROR/deb.debian.org/debian, as apt-mirror keeps it) is served at that
host and path. The mirror belongs to no network until a bundle claims it."""
import asyncio
import hashlib

import pytest
from textual.widgets import Input
from typer.testing import CliRunner

from apt_tree import make_tree
from mmw import cli
from mmw.site.db import SiteDB
from mmw.site.mset import open_set, root_at
from waiting import until
from site_jobs import close_job, job_named, job_view, stop_job  # noqa: F401


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A machine that has opened no mirror, and the mirror folder it has."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    make_tree(mirror / "deb.debian.org/debian", day=1,
              extra={"deb.debian.org/debian/README": b"left alone"})
    make_tree(mirror / "security.debian.org/debian-security", suite="bookworm-security", day=2,
              packages={"libfoo_1.0_amd64.deb": b"sec" * 40})
    (mirror / "apt-mirror.log").write_text("not apt's")
    return mirror


def run(*args):
    return CliRunner().invoke(cli.app, ["site", *args])


def files(top):
    return {p.relative_to(top).as_posix(): (p.stat().st_ino, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in top.rglob("*") if p.is_file() and ".mmw" not in p.relative_to(top).parts
            and not any(part.startswith("@") for part in p.relative_to(top).parts)}


def test_adopts_the_mirror_you_have_in_place(fresh):
    before = files(fresh)
    r = run("adopt", str(fresh), "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert "in place" in r.output
    found = root_at(str(fresh))
    assert found is not None and found.info.network is None   # unclaimed until a bundle
    after = files(fresh)                             # the same files, the same inodes: nothing moved or copied
    assert {k: after.get(k) for k in before} == before
    assert set(after) - set(before) <= {"nginx/README.md", "nginx/compose.yaml", "nginx/mirror.conf"}
    with SiteDB(found.home) as db:
        assert {b for st in db.repo_states() for b in st.bases} == {
            "deb.debian.org/debian", "security.debian.org/debian-security"}
    assert run("roots").exit_code == 0               # now the mirror this machine has opened
    st = run("status")
    assert st.exit_code == 0 and "Debian" in st.output, st.output
    adopted = run("adopted", "--root", str(fresh))
    assert "removing it frees" not in adopted.output  # it is what's served: never offered for removal


def test_look_first_writes_nothing(fresh):
    r = run("adopt", str(fresh), "--unverified", "--dry-run")
    assert r.exit_code == 0, r.output
    assert "in place" in r.output
    assert not (fresh / ".mmw").exists()
    assert root_at(str(fresh)) is None


def test_a_tree_not_under_a_host_says_where_it_is_served(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    make_tree(tmp_path / "debian")
    r = run("adopt", str(tmp_path / "debian"), "--unverified", "--yes")
    assert r.exit_code == 1 and "--as HOST/PATH" in r.output
    assert not (tmp_path / "debian/.mmw").exists()
    r = run("adopt", str(tmp_path / "debian"), "--as", "deb.debian.org/debian", "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert (tmp_path / "debian/deb.debian.org/debian/dists/bookworm/Release").exists()


def test_the_first_bundle_claims_the_adopted_mirror(fresh, tmp_path):
    from test_repository_identity import BASE, bundle, release_tree
    from mmw.site.apply import apply_to_set
    assert run("adopt", str(fresh), "--unverified", "--yes").exit_code == 0
    b = bundle(tmp_path / "b.tar", "oak", {"http://deb.debian.org/debian": ("Debian", BASE, [release_tree(5)])})
    r = apply_to_set(open_set([str(fresh)]), b, place={"*": str(fresh)}, say=lambda *_: None)
    assert not r.foreign, r.merged().lines            # not another network's: this mirror becomes oak's
    assert root_at(str(fresh)).info.network == "oak"
    with SiteDB(root_at(str(fresh)).home) as db:
        debian = [st for st in db.repo_states() if BASE in st.bases]
    assert len(debian) == 1                          # the bundle's Debian is the one adopted
    assert (fresh / BASE / "pool/main/h/hello/hello_5_amd64.deb").exists()


def test_the_tui_start_screen_adopts_the_mirror_you_have(fresh):
    from mmw.tui.site.app import SiteApp
    before = files(fresh)

    async def go():
        app = SiteApp(None)
        async with app.run_test(size=(120, 40)) as pilot:
            await until(pilot, lambda: app.screen.query("#start-upgrade")
                        and app.screen.query_one("#start-upgrade").is_mounted)
            app.screen.query_one("#start-upgrade").press()
            await until(pilot, lambda: type(app.screen).__name__ == "AdoptPage" and app.screen.query("#adopt-path"))
            app.screen.query_one("#adopt-path", Input).value = str(fresh)
            app.screen.query_one("#btn-adopt-look").press()
            await until(pilot, lambda: "in place" in str(app.screen.query_one("#adopt-report").render()))
            assert not (fresh / ".mmw").exists()
            app.screen.query_one("#btn-adopt-go").press()
            await until(pilot, lambda: job_named(app, "AdoptRun") and job_view(app).finished)
            assert job_view(app).succeeded, str(job_view(app).query_one("#run-done").render())
            await close_job(pilot, app)
            await until(pilot, lambda: type(app.screen).__name__ == "SiteHomePage"
                        and app.screen.query("#site-repos") and app.screen.query_one("#site-repos").row_count)
    asyncio.run(go())
    after = files(fresh)
    assert {k: after.get(k) for k in before} == before


def test_the_adopted_mirror_serves_on_its_own(fresh):
    """No bundle brings its nginx: mmw writes it, for every host adopted."""
    assert run("adopt", str(fresh), "--unverified", "--yes").exit_code == 0
    conf = (fresh / "nginx/mirror.conf").read_text()
    assert "server_name deb.debian.org;" in conf and "server_name security.debian.org;" in conf
    assert (fresh / "nginx/compose.yaml").is_file()
    roots = run("roots")
    assert roots.exit_code == 0 and roots.output.startswith("no network yet:"), roots.output


def test_a_root_added_to_an_adopted_mirror_is_unclaimed_too(fresh, tmp_path):
    from mmw.site import ops
    assert run("adopt", str(fresh), "--unverified", "--yes").exit_code == 0
    ops.add_root(open_set(), str(tmp_path / "more"))
    assert root_at(str(tmp_path / "more")).info.network is None


def test_in_place_adopt_with_damage_changes_nothing_on_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mirror = tmp_path / "mirror"
    tree = mirror / "deb.debian.org/debian"
    make_tree(tree, extra={"pool/main/z/zed/zed_1_amd64.deb": b"nobody names me"})
    bh = tree / "dists/bookworm/main/binary-amd64/by-hash/SHA256"
    bh.mkdir(parents=True)
    (bh / hashlib.sha256(b"unlisted").hexdigest()).write_bytes(b"unlisted")
    (tree / "dists/bookworm/main/binary-amd64/Packages.gz").write_bytes(b"stale")
    (tree / "dists/bookworm/InRelease").write_bytes(b"not a signed release")   # Release != InRelease
    (tree / "dists/bookworm/Release.gpg").write_bytes(b"not a signature")

    def fingerprint():
        return {p.relative_to(tree).as_posix(): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                for p in tree.rglob("*") if p.is_file() and ".mmw" not in p.relative_to(tree).parts
                and not any(x.startswith("@") for x in p.relative_to(tree).parts)}
    before = fingerprint()
    r = run("adopt", str(mirror), "--unverified", "--yes")
    assert r.exit_code == 0, r.output
    assert fingerprint() == before
