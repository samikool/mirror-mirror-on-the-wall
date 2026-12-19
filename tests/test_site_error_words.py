"""One wording for a database failure, wherever it is said."""
import sqlite3

import pytest

from mmw.site.db import error_words


@pytest.mark.parametrize("err", [sqlite3.OperationalError("disk I/O error"), sqlite3.DatabaseError("odd")])
def test_a_disk_or_permission_failure_says_to_check_them(err):
    assert "check its disk and permissions" in error_words(err)


@pytest.mark.parametrize("err", [sqlite3.IntegrityError("UNIQUE constraint failed: x"),
                                 sqlite3.ProgrammingError("Incorrect number of bindings"),
                                 sqlite3.InterfaceError("bad parameter")])
def test_an_mmw_mistake_is_said_as_a_bug_to_report_with_the_command(err):
    said = error_words(err)
    assert "disk" not in said.replace("not your disk", "") and "permissions" not in said
    assert "bug in mmw" in said and "report it with the command you ran" in said
    assert type(err).__name__ in said


def test_damage_first_seen_at_a_transaction_commit_is_named(tmp_path, monkeypatch):
    from mmw.site import db as dbmod
    from mmw.site.db import SiteDB, SiteDBDamaged

    def malformed():
        raise sqlite3.DatabaseError("database disk image is malformed")
    with SiteDB(tmp_path) as db:
        monkeypatch.setattr(dbmod._Connection, "commit", lambda self: dbmod._guard(self, malformed))
        with pytest.raises(SiteDBDamaged, match="is damaged"):
            db.restore_legacy_selection("nope", set(), network=None)


def test_a_failed_transaction_is_rolled_back(tmp_path):
    from mmw.site.db import SiteDB
    with SiteDB(tmp_path) as db:
        with pytest.raises(RuntimeError):
            with db._transaction() as c:
                c.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")
                raise RuntimeError("stop")
        assert db.get_meta("x") is None
