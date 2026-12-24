"""`mmw site combine` — start, edit, again, stop, list — on a root here or
over ssh; and what goes along with a move, a merge, serving as of a bundle."""
import io
import json
from dataclasses import replace

import pytest
from site_format3 import write_format3
from test_site_recipe import both, far  # noqa: F401  (fixtures)
from two_networks import BASE, KEY, apply, apt, apt_bundle, apt_sees, at, pypi_bundle, pypi_sees, record
from typer.testing import CliRunner

from mmw import cli
from mmw.core.signing import Keyring
from mmw.site import home as H
from mmw.site import ops, recents, remote
from mmw.site.combine import change, notes
from mmw.site.db import SiteDB
from mmw.site.merge import merge_site_repositories
from mmw.site.mset import open_set


def _cli(*args):
    r = CliRunner().invoke(cli.app, ["site", *map(str, args)])
    return r.exit_code, " ".join(r.output.split())


def test_a_suite_from_start_to_stop(far, tmp_path):  # noqa: F811
    root, _home = far
    at_root = ("--root", root)
    apply(root, apt_bundle(tmp_path, "oak", 1, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "elm", 2, ["arm64"]))
    assert _cli("combine", "--list", *at_root) == (0, "nothing is kept combined — mmw site combine REPO starts it")
    code, said = _cli("combine", "U", "--track", "noble", "--key", "site", *at_root)
    assert code == 1 and "no longer signed by upstream" in said and "pass --yes" in said and "mmw-keys/site.gpg" in said
    code, said = _cli("combine", "U", "--track", "noble", "--key", "site", "--yes", *at_root)
    assert code == 0 and "combined U noble from 2026-11-01, 2026-11-02, signed by site" in said
    assert apt_sees(root) == {"main/amd64": "1", "main/arm64": "2"}
    assert "U noble: combined: amd64 2026-11-01, 1 day behind · arm64 2026-11-02 — signed by site" in _cli(
        "combine", "--list", *at_root)[1]
    assert "noble: combined: amd64 2026-11-01, 1 day behind" in _cli("status", *at_root)[1]
    assert "in that day's combined point" in _cli("history", "U", *at_root)[1]
    code, said = _cli("combine", "U", "--again", *at_root)
    assert code == 0, said
    code, said = _cli("combine", "U", "--arch", "arm64", "--yes", *at_root)
    assert code == 0 and "no longer served, once a newer day lacks it: amd64" in said
    assert apt_sees(root) == {"main/arm64": "2"}
    code, said = _cli("combine", "U", "--stop", "--yes", *at_root)
    assert code == 0 and "no longer combined — serving 2026-11-02" in said


def test_a_merge_from_start_to_stop(far, tmp_path):  # noqa: F811
    root, _home = far
    at_root = ("--root", root)
    apply(root, pypi_bundle(tmp_path, "oak", 1, [record("alpha", "1.0")]))
    apply(root, pypi_bundle(tmp_path, "elm", 2, [record("beta", "1.0")]))
    code, said = _cli("combine", "pypi", "--yes", *at_root)
    assert code == 0 and "1 package served in addition: alpha 1.0" in said, said
    code, said = _cli("combine", "pypi", "--block", "alpha", "--yes", *at_root)
    assert code == 0 and "1 package no longer served: alpha 1.0" in said and list(pypi_sees(root)) == [
        "beta-1.0-py3-none-any.whl"]
    assert "blocked: alpha" in _cli("status", *at_root)[1]
    assert _cli("combine", "pypi", "--unblock", "alpha", "--yes", *at_root)[0] == 0 and len(pypi_sees(root)) == 2
    code, said = _cli("combine", "pypi", "--stop", "--yes", *at_root)
    assert code == 0 and "no longer served: alpha 1.0" in said and len(pypi_sees(root)) == 1


@pytest.mark.parametrize("args, why", [
    ((), "which repository?"), (("U", "--again", "--stop"), "one thing at a time"),
    (("U", "--again"), "isn't combined"), (("U", "--stop"), "isn't combined"),
    (("U", "--block", "x"), "take a PyPI project"), (("U", "--track", "noble"), "which signing key"),
    (("U", "--track", "noble", "--key", "none", "--arch", "amd64"), "no signing key 'none'"),
    (("nope",), "nope"), (("U", "--list", "--stop"), "one thing at a time")])
def test_what_is_refused_says_the_fix(far, tmp_path, args, why):  # noqa: F811
    root, _home = far
    apply(root, apt_bundle(tmp_path, "oak", 1, ["amd64"]))
    code, said = _cli("combine", *args, "--yes", "--root", root)
    assert code != 0 and why in said, said


@pytest.fixture
def over_ssh(monkeypatch):
    """A root's calls answered as its own host would (`mmw site _root`)."""
    from mmw.site import ssh, sshroot

    def run(_host, argv, input=None):
        out = io.BytesIO()
        code = remote.serve_root_command(argv[argv.index("_root") + 1:], io.BytesIO(input or b""), out)
        if code:
            raise ssh.RemoteFailed(code, out.getvalue())
        return out.getvalue()
    monkeypatch.setattr(ssh, "run", run)
    return lambda root: sshroot.SshRoot(f"far:{root}", {"path": str(root), "name": "main", "set_id": "s1", "network": "oak",
                                                      "members": []})


def test_over_ssh(both, tmp_path, over_ssh, monkeypatch):  # noqa: F811
    root, home = both
    far_root = over_ssh(root)
    assert far_root.recipes()[0]["arches"] == ["amd64", "arm64"]
    assert far_root.combine(KEY, arches=["arm64"], dry_run=True).lines
    far_root.combine(KEY, arches=["arm64"])
    assert apt_sees(root) == {"main/arm64": "2"}
    far_root.combine(KEY, stop=True)
    assert far_root.recipes() == []
    for verb in ("keep-combined", "recipes"):
        monkeypatch.delitem(remote._VERBS, verb)
    assert far_root.recipes() == []
    with pytest.raises(ValueError, match="its mmw is older and can't keep a repository combined"):
        far_root.combine(KEY, again=True)


def _second_root(tmp_path, root):
    other = (tmp_path / "r2").resolve()
    H.init_root(other, name="r2", set_id="s1", network="oak")
    for r in (root, other):
        recents.remember(str(r))
    return other


@pytest.mark.parametrize("with_key", [True, False])
def test_the_recipe_moves_along(both, tmp_path, with_key):  # noqa: F811
    root, home = both
    other = _second_root(tmp_path, root)
    if with_key:
        keys = Keyring(home)
        Keyring(H.root_home(other)).import_carried("site", keys.private_armor("site"))
        keys.stop_agent()
    ops.move_repo(open_set(), "U", "r2")
    assert apt_sees(other) == {"main/amd64": "1", "main/arm64": "2"}
    there = H.root_home(other)
    with SiteDB(there) as db:
        assert any("mmw-signed (site)" in n for n in notes(db, KEY).values())
    assert ops.narrowing(there, "U") == ["noble: combined: amd64 2026-11-01, 1 day behind · arm64 2026-11-02 — signed by site"]
    lines = apply(other, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    assert apt_sees(other) == ({"main/amd64": "3", "main/arm64": "2"} if with_key else
                               {"main/amd64": "1", "main/arm64": "2"})
    assert with_key or any("no signing key 'site'" in x for x in lines)


def test_the_recipe_goes_into_the_repository_it_is_merged_into(both, tmp_path):  # noqa: F811
    root, home = both
    draft, blobs = apt(3, ["arm64"])
    draft = replace(draft, track=draft.track.replace(BASE, "mirror.test/debian"),
                    files={p.replace(BASE, "mirror.test/debian"): c for p, c in draft.files.items()})
    bundle = write_format3(tmp_path / "new.tar", "oak", {"mirror.test/debian": ("N", ["mirror.test/debian"], [
        (draft, at(3, 9), None)])}, blobs, created=at(3, 9), selection=True)
    apply(root, bundle)
    merge_site_repositories(home, "U", "N", confirmed=True)
    assert ops.narrowing(home, "N") == [
        "noble: combined: amd64 2026-11-01, 2 days behind · arm64 2026-11-03 — signed by site"]
    assert (root / "mirror.test/debian/dists/noble/main/binary-amd64/Packages.gz").exists()
    assert ops.verify(home) == [] and ops.verify_points(home) == []


def test_as_of_a_bundle_serves_that_days_combination(both, tmp_path):  # noqa: F811
    root, _home = both
    recents.remember(str(root))
    apply(root, apt_bundle(tmp_path, "oak", 3, ["amd64"]))
    apply(root, apt_bundle(tmp_path, "elm", 4, ["arm64"]))
    ops.serve_bundle(ops.bundle_plan(open_set([str(root)]), "2026-11-03"))
    assert apt_sees(root) == {"main/amd64": "3", "main/arm64": "2"}


def test_a_root_without_a_recipe_answers_none(far):  # noqa: F811
    root, _home = far
    out = io.BytesIO()
    assert remote.serve_root_command(["recipes", str(root)], io.BytesIO(b""), out) == 0
    assert json.loads(out.getvalue().splitlines()[-1]) == []


def test_the_key_made_again_signs_after_again(both, tmp_path):  # noqa: F811
    root, home = both
    keys = Keyring(home)
    before = (root / BASE / "mmw-keys/site.gpg").read_bytes()
    keys.remove("site")
    keys.generate("site")
    keys.stop_agent()
    change(home, "U", again=True)
    assert (root / BASE / "mmw-keys/site.gpg").read_bytes() != before
