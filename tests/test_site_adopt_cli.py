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
    assert r.exit_code == 1 and "no APT trees" in r.output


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
    assert "signature not checked: stable 2026-11-01" in out
    assert "signature bad: stable 2026-11-02" in out
    assert "differs from its Release: stable 2026-11-02 (1 file) — a clean copy of the same Release replaces them" in out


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
