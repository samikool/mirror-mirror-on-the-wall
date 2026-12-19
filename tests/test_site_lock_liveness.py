"""What status says of the run that holds the site while a merge waits."""
import os
import socket
import time
from types import SimpleNamespace

from mmw.commands import site as csite
from mmw.site import lock
from mmw.site.lock import LOCK, lock_holder


def _lock(home, text, age=0):
    path = home / LOCK
    path.write_text(text + "\n")
    t = time.time() - age
    os.utime(path, (t, t))


def test_a_lock_from_another_machine_is_neither_waited_for_nor_called_gone(tmp_path):
    _lock(tmp_path, "other-host 4242 2026-12-12T10:00:00")
    holder, kind = lock_holder(tmp_path)
    assert kind == lock.ELSEWHERE
    line = csite.lock_line({"finishing": False, "stale": None, "holder": holder, "kind": kind}, timed_out=False)
    assert "other-host 4242" in line and "on another machine" in line and "gone —" not in line
    assert "mmw site verify --break-lock" in line


def test_a_lock_dated_in_the_future_is_unknown_not_alive(tmp_path):
    _lock(tmp_path, "weird", age=-3600)
    holder, kind = lock_holder(tmp_path)
    assert kind == lock.UNKNOWN
    line = csite.lock_line({"finishing": False, "stale": None, "holder": holder, "kind": kind}, timed_out=False)
    assert "can't be told" in line and "mmw site verify --break-lock" in line


def test_a_lock_of_no_readable_owner_is_alive_when_young_and_gone_when_old(tmp_path):
    _lock(tmp_path, "weird", age=5)
    assert lock_holder(tmp_path)[1] == lock.ALIVE
    _lock(tmp_path, "weird", age=lock.LIVE_AGE + 60)
    assert lock_holder(tmp_path)[1] == lock.GONE


def test_a_live_holder_still_running_when_the_wait_ends_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(csite, "FINISHING_WAIT", 0.3)
    me = f"{socket.gethostname()} {os.getpid()} 2026-12-12T10:00:00"
    _lock(tmp_path, me)
    holder, kind = lock_holder(tmp_path)
    assert kind == lock.ALIVE
    state = {"finishing": True, "stale": None, "holder": holder, "kind": kind}
    root = SimpleNamespace(info=SimpleNamespace(name="r"), merge_notes=lambda take=False: [],
                           merge_finishing=lambda: state)
    out = csite.merge_notes(SimpleNamespace(roots=[root]))
    (_none, line), = out["r"]
    assert me in line and "mmw site verify --break-lock" in line, line


def _unreadable_merge_record(monkeypatch, err):
    from mmw.site import merge

    def reading(db):
        raise err
    monkeypatch.setattr(merge, "read_pending", reading)


def test_only_damage_found_reading_the_merge_record_is_worded_as_damage(tmp_path, monkeypatch):
    import sqlite3

    import pytest

    from mmw.site.db import SiteDB, SiteDBDamaged, error_words
    with SiteDB(tmp_path):
        pass
    _unreadable_merge_record(monkeypatch, sqlite3.DatabaseError("database disk image is malformed"))
    with pytest.raises(SiteDBDamaged, match="is damaged"):
        lock.SiteLock(tmp_path).__enter__()
    assert not (tmp_path / LOCK).exists()
    for err in (sqlite3.IntegrityError("UNIQUE constraint failed"), sqlite3.OperationalError("disk I/O error")):
        _unreadable_merge_record(monkeypatch, err)
        with pytest.raises(sqlite3.Error) as e:
            lock.SiteLock(tmp_path).__enter__()
        assert e.value is err and "damaged" not in error_words(e.value)
        assert not (tmp_path / LOCK).exists()
