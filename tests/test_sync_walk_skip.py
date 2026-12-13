"""A sync that changed nothing a network serves doesn't walk it again: the
network's last recording is linked again, exactly what a walk would record,
and any change the walk could see — a key, a layer's deb, the config, a
point, an image, mmw itself — makes the next sync walk."""
import shutil
import uuid

import pytest
from debs import make_deb
from test_gallery_image import _fake_docker
from test_one_model_parity import _apt, _sync_all, second  # noqa: F401  (fixture)
from test_one_path_transfer import _record
from test_provider_points import vs  # noqa: F401  (fixture)
from test_vscode_publish import docker  # noqa: F401  (fixture)

from mmw.core import points, runtime
from mmw.core.pool import Pool
from mmw.providers.vscode import image as gallery_image

SAID = "lab: nothing it serves changed — not walked again"


@pytest.fixture
def walks(monkeypatch):
    """The walks `record_network_points` makes, by network name."""
    calls = []
    real = points.walk_tree

    def counted(network, *args, **kwargs):
        calls.append(network.name)
        return real(network, *args, **kwargs)
    monkeypatch.setattr(points, "walk_tree", counted)
    return calls


def _sources(lab):
    return {lab.src.identity, lab.pypi.identity, lab.code.identity}


def _state(md, network="lab"):
    """What a network's recording leaves: its recordings, the points it
    links (and when first), their slices, and its settings."""
    with Pool(md) as pool:
        recordings = pool.latest_recordings(network)
    with Pool(md) as pool, pool._read() as c:
        return {
            "recordings": recordings,
            "history": sorted(c.execute("SELECT repo, stamp, points FROM network_recordings "
                                        "WHERE network = ?", (network,))),
            "linked": sorted(c.execute("SELECT point, stamp, last_seen FROM network_points "
                                       "WHERE network = ?", (network,))),
            "slices": sorted(c.execute("SELECT point, files FROM network_slices WHERE network = ?", (network,))),
            "dates": sorted(c.execute("SELECT point, date FROM network_slice_dates WHERE network = ?", (network,))),
            "settings": sorted(c.execute("SELECT stamp, settings FROM network_settings "
                                         "WHERE network = ?", (network,))),
            "points": c.execute("SELECT COUNT(*) FROM points").fetchone()[0],
        }


def _resync(lab, monkeypatch, stamp="20261102T150000Z"):
    """Every provider syncs again (nothing upstream moved) and the points are
    recorded — the reports returned."""
    reports = []
    real = points.record_points_after_sync

    def keep(*args, **kwargs):
        reports.extend(real(*args, **kwargs))
        return reports
    with monkeypatch.context() as m:
        m.setattr(points, "record_points_after_sync", keep)
        _sync_all(lab, monkeypatch, stamp)
    return reports


def test_unchanged_sync_skips_the_walk(second, walks, monkeypatch):  # noqa: F811
    lab = second
    before = _state(lab.md)
    reports = _resync(lab, monkeypatch)
    assert walks == []                              # the fixture's sync walked; this one didn't
    (report,) = [r for r in reports if r.network == "lab"]
    assert report.notes == [SAID] and not report.new
    after = _state(lab.md)
    assert after["recordings"] == before["recordings"]
    assert after["history"] == before["history"]
    assert after["slices"] == before["slices"] and after["points"] == before["points"]
    assert report.settings == before["settings"][-1][1]
    # Seen again: every point of the last recording, at this sync.
    last = {pid for ids in before["recordings"].values() for pid in ids}
    seen = {pid: last_seen for pid, _stamp, last_seen in after["linked"]}
    assert last and all(seen[pid] == "20261102T150000Z" for pid in last)


def _key_changed(lab, monkeypatch):
    from mmw.core.publisher.links import _key_groups
    from mmw.core.resolve import network_mirrors
    group = sorted(_key_groups([u for u in network_mirrors(lab.net, lab.cfg, lab.md)
                                if u.source == lab.src.identity]))[0]
    keys = lab.md / "keys" / group
    keys.mkdir(parents=True, exist_ok=True)
    (keys / "rotated.asc").write_text("-----BEGIN PGP PUBLIC KEY BLOCK-----\nnew\n")


def _layer_deb_was_added(lab, monkeypatch):
    make_deb(lab.folder, "new-tool", "1.0")


def _the_network_config_changed(lab, monkeypatch):
    lab.net = lab.net.model_copy(update={"retention": "30d"})
    lab.cfg = lab.cfg.model_copy(update={"networks": [lab.net]})


def _a_point_moved(lab, monkeypatch):
    u = lab.tmp / "u"
    _apt(lab, "2026-11-03", [make_deb(u, "hello", "2.10-3")], monkeypatch)


def _mmw_was_upgraded(lab, monkeypatch):
    real = runtime.mmw_version()
    monkeypatch.setattr(runtime, "mmw_version", lambda: real + ".post1")


def _the_gallery_image_changed(lab, monkeypatch):
    path, _log = _fake_docker(lab.tmp, image_id="sha256:newer")
    monkeypatch.setattr(gallery_image, "DOCKER", path)


def _an_upstream_file_changed(lab, monkeypatch):
    from mmw.core import upstream
    from mmw.core.resolve import network_mirrors
    unit = next(u for u in network_mirrors(lab.net, lab.cfg, lab.md) if u.source == lab.src.identity)
    extra = upstream.group_dir(lab.md, upstream.repository_group(unit)) / "keys.example.org" / "extra.asc"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("an upstream file fetched beside the repository\n")


def _a_recorded_point_was_dropped(lab, monkeypatch):
    with Pool(lab.md) as pool:      # the network's own track: no repository sync records it again
        pid = max(pool.latest_recordings("lab")["network:lab"])
        with pool._lock:
            pool._conn.execute("UPDATE points SET held = 0 WHERE id = ?", (pid,))
            pool._conn.commit()


def test_walk_runs_when_only_a_key_changed(second, walks, monkeypatch):  # noqa: F811
    _key_changed(second, monkeypatch)
    _resync(second, monkeypatch)
    assert walks == ["lab"]


@pytest.mark.parametrize("change", [_layer_deb_was_added, _the_network_config_changed, _a_point_moved,
                                    _mmw_was_upgraded, _the_gallery_image_changed, _an_upstream_file_changed,
                                    _a_recorded_point_was_dropped],
                         ids=lambda f: f.__name__.lstrip("_"))
def test_walk_runs_when(second, walks, monkeypatch, change):  # noqa: F811
    change(second, monkeypatch)
    _resync(second, monkeypatch)
    assert walks == ["lab"]


def _fingerprint(md, network="lab"):
    with Pool(md) as pool:
        return pool.get_meta(points.WALK_FINGERPRINT + network)


def _record_saying(lab, stamp, monkeypatch, sources=None):
    """Record after a sync at `stamp`: (reports, lines said)."""
    said = []
    with monkeypatch.context() as m:
        m.setattr("mmw.core.publisher.manifest.now_stamp", lambda: stamp)
        reports = points.record_points_after_sync(lab.cfg, lab.md, sources or _sources(lab), say=said.append)
    return {r.network: r for r in reports}, said


def test_a_failed_walk_keeps_no_fingerprint(second, walks, monkeypatch):  # noqa: F811
    """The fixture's sync stored a fingerprint. A sync forced to walk whose
    walk fails clears it, so the next sync — nothing changed at all — walks."""
    lab = second
    assert _fingerprint(lab.md) is not None

    def broken(*args, **kwargs):
        raise ValueError("walk failed")
    with monkeypatch.context() as m:
        m.setattr(points, "walk_fingerprint", lambda *a, **k: uuid.uuid4().hex)
        m.setattr(points, "walk_tree", broken)
        by, _said = _record_saying(lab, "20261102T150000Z", monkeypatch)
    assert any("walk failed" in w for w in by["lab"].warnings)
    assert _fingerprint(lab.md) is None
    _record_saying(lab, "20261102T160000Z", monkeypatch)
    assert walks == ["lab"]


def test_a_fingerprint_that_fails_means_a_walk(second, walks, monkeypatch):  # noqa: F811
    """Working out the fingerprint raises (a package file gone mid-scan): the
    network is walked and recorded, never left unrecorded."""
    lab = second

    def gone(*args, **kwargs):
        raise FileNotFoundError("mmw/core/a-file-that-just-went.py")
    with monkeypatch.context() as m:
        m.setattr(points, "walk_inputs", gone)
        by, said = _record_saying(lab, "20261102T150000Z", monkeypatch)
    assert walks == ["lab"]
    assert not any("not recorded" in line for line in said), said
    assert not any("not recorded" in w for w in by["lab"].warnings)
    with Pool(lab.md) as pool:
        last = {pid for ids in pool.latest_recordings("lab").values() for pid in ids}
        seen = pool.network_point_stamps("lab")
    assert last and all(seen[pid][1] == "20261102T150000Z" for pid in last)


def test_a_fingerprint_that_cannot_be_stored_leaves_the_recording(second, walks, monkeypatch):  # noqa: F811
    """The walk and recording succeed but storing the fingerprint raises: the
    recording stands, nothing says it wasn't recorded, and the next sync walks."""
    lab = second
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return "differs"              # the comparison: walk
        raise OSError("disk full")        # the store, after the recording
    with monkeypatch.context() as m:
        m.setattr(points, "walk_fingerprint", flaky)
        by, said = _record_saying(lab, "20261102T150000Z", monkeypatch)
    assert walks == ["lab"] and len(calls) == 2
    assert not any("not recorded" in line for line in said), said
    assert not any("not recorded" in w for w in by["lab"].warnings)
    with Pool(lab.md) as pool:
        last = {pid for ids in pool.latest_recordings("lab").values() for pid in ids}
        seen = pool.network_point_stamps("lab")
    assert last and all(seen[pid][1] == "20261102T150000Z" for pid in last)
    assert _fingerprint(lab.md) is None
    _record_saying(lab, "20261102T160000Z", monkeypatch)
    assert walks == ["lab", "lab"]


def test_a_repository_without_a_point_is_walked_every_sync(second, walks, monkeypatch):  # noqa: F811
    """PyPI has no current point (its live refs are what a walk lays out):
    two unchanged syncs both walk."""
    lab = second
    with Pool(lab.md) as pool, pool._lock:
        pool._conn.execute("DELETE FROM repository_current WHERE repo = 'pypi'")
        pool._conn.commit()
    only_apt = {lab.src.identity}                   # nothing records PyPI's point again
    _record_saying(lab, "20261102T150000Z", monkeypatch, only_apt)
    _record_saying(lab, "20261102T160000Z", monkeypatch, only_apt)
    assert walks == ["lab", "lab"]


def test_a_network_with_a_layer_error_is_walked_every_sync(second, walks, monkeypatch):  # noqa: F811
    """A layer in error (custom packages for a suite the network doesn't
    publish): two unchanged syncs both walk."""
    lab = second
    make_deb(lab.folder.parent.parent / "noble" / "main", "stray", "1.0")
    by, _ = _record_saying(lab, "20261102T150000Z", monkeypatch)
    assert any("noble/main" in w for w in by["lab"].warnings)
    _record_saying(lab, "20261102T160000Z", monkeypatch)
    assert walks == ["lab", "lab"]


def test_skipped_and_walked_recordings_are_equal(second, walks, monkeypatch, tmp_path):  # noqa: F811
    """Unchanged: the pool after a skip equals the pool after a forced walk."""
    lab = second
    forced_md = tmp_path / "forced"
    shutil.copytree(lab.md, forced_md, symlinks=True)
    forced_cfg = lab.cfg.model_copy(update={"settings": lab.cfg.settings.with_mirror_dir(forced_md)})

    _record(lab.cfg, _sources(lab), "20261102T150000Z", monkeypatch)
    assert walks == []
    with monkeypatch.context() as m:
        m.setattr(points, "walk_fingerprint", lambda *a, **k: uuid.uuid4().hex)
        _record(forced_cfg, _sources(lab), "20261102T150000Z", monkeypatch)
    assert walks == ["lab"]
    assert _state(lab.md) == _state(forced_md)
