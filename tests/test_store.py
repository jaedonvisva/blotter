import sqlite3
from datetime import datetime, timezone

import pytest

from trade_agent_view.store import SQLiteStore

T = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


def add(store, n=1, **payload):
    return [store.append("a1", "agent", "heartbeat", {"i": i, **payload}, ts=T) for i in range(n)]


def test_seq_and_hash_chain(tmp_path):
    s = SQLiteStore(tmp_path / "e.db")
    a, b = add(s, 2)
    assert (a.seq, b.seq) == (1, 2)
    assert b.prev_hash == a.hash and a.hash != b.hash
    assert s.read() == [a, b]
    assert s.read(after_seq=1) == [b]
    assert s.read(until_seq=1) == [a]
    assert s.verify() == (True, None)


def test_reopen_continues_chain(tmp_path):
    a = add(SQLiteStore(tmp_path / "e.db"))[0]
    s = SQLiteStore(tmp_path / "e.db")
    b = add(s)[0]
    assert b.seq == 2 and b.prev_hash == a.hash
    assert s.verify() == (True, None)


@pytest.mark.parametrize("sql", ["UPDATE events SET agent_id='x'", "DELETE FROM events"])
def test_rows_cannot_be_changed(tmp_path, sql):
    add(SQLiteStore(tmp_path / "e.db"))
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(tmp_path / "e.db").execute(sql)


def test_tampering_is_detected(tmp_path):
    s = SQLiteStore(tmp_path / "e.db")
    add(s, 3)
    c = sqlite3.connect(tmp_path / "e.db")
    c.execute("DROP TRIGGER events_no_update")
    c.execute("""UPDATE events SET payload='{"i":99}' WHERE seq=2""")
    c.commit()
    assert s.verify() == (False, 2)


def test_deleted_row_is_detected(tmp_path):
    s = SQLiteStore(tmp_path / "e.db")
    add(s, 3)
    c = sqlite3.connect(tmp_path / "e.db")
    c.execute("DROP TRIGGER events_no_delete")
    c.execute("DELETE FROM events WHERE seq=2")
    c.commit()
    assert s.verify() == (False, 3)
