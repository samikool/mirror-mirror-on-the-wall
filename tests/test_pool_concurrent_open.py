"""Several opens of one brand-new pool at once: no "database is locked", no
"duplicate column name"."""
import multiprocessing as mp
import sqlite3
import threading

import pytest

from mmw.core.pool import Pool

N = 6


def _open_in_process(path, barrier, results):
    from pathlib import Path
    try:
        barrier.wait(30)
        Pool(Path(path), defer_writes=False)
        results.put(None)
    except Exception as e:  # reported to the parent, which asserts
        results.put(f"{type(e).__name__}: {e}")


def test_threads_opening_a_fresh_pool_together_all_succeed(tmp_path):
    for i in range(8):
        d = tmp_path / f"t{i}"
        barrier = threading.Barrier(N)
        errors = []

        def work():
            try:
                barrier.wait(30)
                Pool(d, defer_writes=False)
            except Exception as e:
                errors.append(f"{type(e).__name__}: {e}")

        threads = [threading.Thread(target=work) for _ in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


def test_processes_opening_a_fresh_pool_together_all_succeed(tmp_path):
    ctx = mp.get_context("spawn")
    for i in range(3):
        d = tmp_path / f"p{i}"
        barrier = ctx.Barrier(N)
        results = ctx.Queue()
        procs = [ctx.Process(target=_open_in_process, args=(str(d), barrier, results))
                 for _ in range(N)]
        for p in procs:
            p.start()
        out = [results.get(timeout=60) for _ in procs]
        for p in procs:
            p.join()
        assert [r for r in out if r] == []


def test_add_column_ignores_only_duplicate_column(tmp_path):
    pool = Pool(tmp_path, defer_writes=False)
    pool._add_column("ALTER TABLE refs ADD COLUMN kind TEXT")      # already there
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        pool._add_column("ALTER TABLE no_such_table ADD COLUMN x TEXT")
