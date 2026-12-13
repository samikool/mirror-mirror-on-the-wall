"""A repository deployed from another network keeps getting its keys."""

import pytest

from mmw.core.pool import KIND_META, KIND_PKG, Pool
from test_site_apply_set_foreign import _bundle, _oak_site, _root_db, _set_apply, two_nets, _xdg  # noqa: F401
from test_dry_run_totals import _index, _sha, two_mirrors  # noqa: F401
from test_site_apply_timeline import _add_c, env, set_a  # noqa: F401


def _key_bytes(md, data: bytes, label: str = "c") -> None:
    (md / "keys" / label).mkdir(parents=True, exist_ok=True)
    (md / "keys" / label / "key.gpg").write_bytes(data)


def test_later_bundles_update_a_deployed_repositorys_keys(two_nets, tmp_path):  # noqa: F811
    cfg, oak, elm, md = two_nets
    root = _oak_site(cfg, oak, md, tmp_path, days=(1,))
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [oak, elm]})
    _key_bytes(md, b"old key")
    _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None), deploy={"c"})
    assert (root / "keys/c/key.gpg").read_bytes() == b"old key"

    _key_bytes(md, b"rotated key")
    _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y2", from_ref=None))
    assert (root / "keys/c/key.gpg").read_bytes() == b"rotated key"


def test_an_older_remote_without_foreign_says_none(monkeypatch):
    from mmw.site import sshroot
    info = {"path": "/x", "name": "x", "set_id": "s", "network": "n", "members": ["x"], "hostnames": []}
    root = sshroot.SshRoot("h:/x", info)
    monkeypatch.setattr(root, "_call", lambda verb, *a, **k: dict(info))
    assert root.foreign_repos() == set()
    monkeypatch.setattr(root, "_call", lambda verb, *a, **k: {**info, "foreign": ["k"]})
    assert root.foreign_repos() == {"k"}


def _clash(two_nets, tmp_path, local: bytes, foreign: bytes):  # noqa: F811
    """This mirror serves keys/c/key.gpg as a network file; elm deploys "c" with its own."""
    cfg, oak, elm, md = two_nets
    from mmw.core import config
    own = config.SourceConfig(name="k", label="c", provider="apt-flat", url="https://local.example.org/c/")
    data = b"k" * 130
    idx = _index({"k.deb": data})
    with Pool(md) as pool:
        pool.add(data, _sha(data), "sha256", "k.deb", len(data))
        pool.add(idx, _sha(idx), "sha256", "Packages", len(idx))
        pool.reconcile_refs("k", [(_sha(data), "k.deb", KIND_PKG), (_sha(idx), "Packages", KIND_META)])
    oaks = cfg.model_copy(update={"sources": [*cfg.sources, own]})    # oak's own "c", filed under keys/c/
    _key_bytes(md, local)
    root = _oak_site(oaks, oak, md, tmp_path, days=(1,))
    assert (root / "keys/c/key.gpg").read_bytes() == local
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [oak, elm]})
    _key_bytes(md, foreign)
    return root, cfg2, elm, md


def test_local_key_is_never_replaced(two_nets, tmp_path):  # noqa: F811
    root, cfg2, elm, md = _clash(two_nets, tmp_path, b"A", b"B")
    result = _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None), deploy={"c"})
    assert (root / "keys/c/key.gpg").read_bytes() == b"A"
    assert (root / "keys/elm-c/key.gpg").read_bytes() == b"B"
    assert any("c: its key key.gpg would replace this mirror's own at keys/c/ — "
               "served at keys/elm-c/key.gpg instead" in line for line in result.lines)

    # The same clash again lands at the same place; the key rotating follows it.
    _key_bytes(md, b"B2")
    _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y2", from_ref=None))
    assert (root / "keys/c/key.gpg").read_bytes() == b"A"
    assert (root / "keys/elm-c/key.gpg").read_bytes() == b"B2"
    assert not (root / "keys/elm-c/keys").exists()

    # The local key gone: the deployed one stays where it is served, not flipping back.
    (root / "keys/c/key.gpg").unlink()
    with _root_db(root) as db:
        db.set_network_files({p: c for p, c in db.network_files().items() if p != "keys/c/key.gpg"}, {})
    _key_bytes(md, b"B3")
    _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y3", from_ref=None))
    assert (root / "keys/elm-c/key.gpg").read_bytes() == b"B3"
    assert not (root / "keys/c/key.gpg").exists()


def test_the_same_key_is_simply_shared(two_nets, tmp_path):  # noqa: F811
    root, cfg2, elm, md = _clash(two_nets, tmp_path, b"A", b"A")
    result = _set_apply(root, _bundle(cfg2, elm, md, tmp_path / "y1", from_ref=None), deploy={"c"})
    assert (root / "keys/c/key.gpg").read_bytes() == b"A"
    assert not (root / "keys/elm-c").exists()
    assert not any("would replace" in line for line in result.lines)


def _parts(two_nets, tmp_path):  # noqa: F811
    """elm's bundle deploying "c" as `_foreign` sees it: header, rows (c's key among them)."""
    import tarfile

    from mmw.core.publisher.manifest import iter_manifest_v2
    from mmw.core.served_tree import MANIFEST_MEMBER
    cfg, oak, elm, md = two_nets
    cfg2 = _add_c(cfg, md).model_copy(update={"networks": [oak, elm]})
    _key_bytes(md, b"B")
    with tarfile.open(_bundle(cfg2, elm, md, tmp_path / "y", from_ref=None)) as tar:
        (tmp_path / "m.jsonl").write_bytes(tar.extractfile(MANIFEST_MEMBER).read())
    header, rows = iter_manifest_v2(tmp_path / "m.jsonl")
    rows = [(p, c, r, None) for p, c, r in rows]
    key = next(c for p, c, r, _s in rows if p == "keys/c/key.gpg")
    return header, rows, key


def _run(header, rows, **kw):
    from mmw.site.apply import ApplyResult, _foreign
    result = ApplyResult()
    out = _foreign("oak", set(), header, rows, {"c"}, result, **kw)
    return out, result.lines


def test_an_unsafe_network_name_never_makes_an_unsafe_key_path(two_nets, tmp_path):  # noqa: F811
    from dataclasses import replace

    from mmw.site.apply import ApplyError
    header, rows, key = _parts(two_nets, tmp_path)
    with pytest.raises(ApplyError, match="unsafe path"):
        _run(replace(header, network="x/../../../etc"), rows, served_keys={"keys/c/key.gpg": "other"})


def test_a_format2_bundle_leaves_a_clashing_key_out_and_says_so(two_nets, tmp_path):  # noqa: F811
    from dataclasses import replace
    header, rows, _key = _parts(two_nets, tmp_path)
    h2 = replace(header, format=2, points=None,
                 repos={k: {"label": m["label"], "bases": m["bases"]} for k, m in header.points.items()})
    (_h, kept, dropped, _fm), lines = _run(h2, rows, served_keys={"keys/c/key.gpg": "other"})
    assert not any(p.startswith("keys/") for p, *_ in kept)
    assert "keys/c/key.gpg" in dropped
    assert ("  c: its key key.gpg would replace this mirror's own at keys/c/ — left out "
            "(a format-2 bundle can't serve it beside; bundle again with a newer mmw)") in lines


def test_a_clash_at_the_renamed_place_leaves_the_key_out(two_nets, tmp_path):  # noqa: F811
    header, rows, _key = _parts(two_nets, tmp_path)
    (_h, kept, dropped, _fm), lines = _run(header, rows, served_keys={"keys/c/key.gpg": "other",
                                                                        "keys/elm-c/key.gpg": "another"})
    assert not any(p.startswith("keys/") for p, *_ in kept)
    assert "keys/c/key.gpg" in dropped
    assert ("  c: its key key.gpg would replace this mirror's own at keys/c/ and at keys/elm-c/ — left out"
            ) in lines


def test_an_ssh_root_says_its_keys_cannot_be_checked(two_nets, tmp_path):  # noqa: F811
    header, rows, _key = _parts(two_nets, tmp_path)
    _out, lines = _run(header, rows, ssh_roots=[("far", "me@far:/srv")])
    assert ("  keys/ on root far (over ssh) can't be checked for a clash here — if it serves its own keys/c/, "
            "check it after this apply (mmw site status --root me@far:/srv)") in lines
    _out, lines = _run(header, [r for r in rows if not r[0].startswith("keys/")], ssh_roots=[("far", "me@far:/srv")])
    assert not any("over ssh" in line for line in lines)


def test_served_keys_names_the_ssh_roots_of_a_set(monkeypatch):
    from types import SimpleNamespace

    from mmw.site.apply import _served_keys
    root = SimpleNamespace(info=SimpleNamespace(name="far", location="me@far:/srv"))
    assert _served_keys(SimpleNamespace(roots=[root]))["ssh_roots"] == [("far", "me@far:/srv")]
