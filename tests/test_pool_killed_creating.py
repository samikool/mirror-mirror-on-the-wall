"""A first run killed while it made the pool's database."""
import os
import sqlite3
import subprocess
import sys

from mmw.core.points import prepare_history
from mmw.core.pool import Pool, database_path

KILLED = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1], isolation_level=None)
c.execute("PRAGMA cache_size = 1")
c.execute("CREATE TABLE half (x)")
c.execute("BEGIN")
c.executemany("INSERT INTO half VALUES (?)", [("y" * 3000,)] * 500)     # spills: the file is changed, the journal hot
os.kill(os.getpid(), 9)
"""


def test_the_next_command_goes_on(tmp_path):
    db = database_path(tmp_path)
    db.parent.mkdir(parents=True)
    subprocess.run([sys.executable, "-c", KILLED, str(db)])
    journal = db.with_name(db.name + "-journal")
    assert os.path.getsize(journal) > 0
    prepare_history(tmp_path)                        # what every command does first
    assert not journal.exists()
    Pool(tmp_path, read_only=True).close()
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM half").fetchone() == (0,)
