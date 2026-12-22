"""Files only kept history holds: checked, repaired and pruned where they are."""
import shutil

from mmw.commands import history, prune, verify
from mmw.core import config
from mmw.core.pool import Pool
from test_upstream_trust import NEW, make  # noqa: F401


def _two(m):
    m.sync()
    m.publish("2", date=NEW)
    m.sync()
    with Pool(m.cfg.settings.mirror_dir, read_only=True) as pool:
        [old] = [r for r in pool.history_blobs() if r[3].endswith("alpha_1_amd64.deb")]
    return old


def test_a_file_only_history_holds_is_checked(make, capsys):  # noqa: F811
    from pathlib import Path
    m = make()
    old = _two(m)
    assert verify.run(m.tmp, stat_blobs=True) == 0
    Path(old[4]).unlink()
    capsys.readouterr()
    assert verify.run(m.tmp) == 0                       # the quick check is about what is current
    assert verify.run(m.tmp, stat_blobs=True) == 1
    err = capsys.readouterr().err
    assert "kept history" in err and "jammy 2022-04-21" in err and "mmw history delete" in err
    assert verify.run(m.tmp, repair=True) == 1
    assert verify.run(m.tmp, stat_blobs=True) == 1      # dropped, still lacking: said until the point goes
    assert history.run_delete(m.tmp, m.up.url, "2022-04-21", yes=True) == 0
    assert verify.run(m.tmp, stat_blobs=True) == 0


def test_a_moved_pool_deletes_its_own_files_not_the_old_places(make):  # noqa: F811
    from pathlib import Path
    m = make()
    old = _two(m)
    was = m.cfg.settings.mirror_dir
    moved = m.tmp / "moved"
    shutil.copytree(was, moved)
    m.cfg = m.cfg.model_copy(update={"settings": m.cfg.settings.model_copy(update={"mirror_dir": moved})})
    config.save(m.cfg, m.tmp)
    here = moved / Path(old[4]).relative_to(was)
    here.write_bytes(b"damaged")
    verify.run(m.tmp, repair=True)
    assert not here.exists() and Path(old[4]).exists()
    assert history.run_delete(m.tmp, m.up.url, "2022-04-21", yes=True) == 0
    assert prune.run(m.tmp) == 0
    left = {p.name for p in (moved / ".pool/packages").rglob("*") if p.is_file()}
    with Pool(moved, read_only=True) as pool, pool._read() as c:
        assert left == {f"{cs}-{fn}" for cs, fn in c.execute("SELECT checksum, filename FROM packages")}
    assert Path(old[4]).exists()
