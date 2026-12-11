"""Append-only, hash-chained event log. Swap SQLiteStore for another EventStore to change databases."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .events import GENESIS, Event, canonical, compute_hash, parse_ts


class EventStore(Protocol):
    def append(self, agent_id: str, source: str, type: str, payload: dict, *, ts: datetime,
               decision_id: str | None = None, client_order_id: str | None = None) -> Event: ...
    def read(self, after_seq: int = 0, until_seq: int | None = None) -> list[Event]: ...
    def verify(self) -> tuple[bool, int | None]: ...


_COLUMNS = ("seq", "event_id", "agent_id", "ts", "source", "type", "decision_id",
            "client_order_id", "payload", "prev_hash", "hash")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY, event_id TEXT UNIQUE NOT NULL, agent_id TEXT NOT NULL,
  ts TEXT NOT NULL, source TEXT NOT NULL, type TEXT NOT NULL, decision_id TEXT,
  client_order_id TEXT, payload TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'event log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'event log is append-only'); END;
"""


class SQLiteStore:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def append(self, agent_id, source, type, payload, *, ts, decision_id=None, client_order_id=None) -> Event:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                last = self._db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
                seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
                # Round-trip the payload so the returned event equals what a later read returns.
                event = Event(str(uuid.uuid4()), seq, agent_id, parse_ts(ts), source, type,
                              decision_id, client_order_id, json.loads(canonical(payload)), prev)
                event = replace(event, hash=compute_hash(event))
                row = {**event.to_json(), "payload": canonical(event.payload)}
                self._db.execute(
                    f"INSERT INTO events ({','.join(_COLUMNS)}) VALUES ({','.join('?' * len(_COLUMNS))})",
                    [row[c] for c in _COLUMNS])
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return event

    def read(self, after_seq=0, until_seq=None) -> list[Event]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {','.join(_COLUMNS)} FROM events WHERE seq > ? AND seq <= ? ORDER BY seq",
                (after_seq, until_seq if until_seq is not None else 2**62)).fetchall()
        events = []
        for row in rows:
            d = dict(zip(_COLUMNS, row))
            d["ts"] = parse_ts(d["ts"])
            d["payload"] = json.loads(d["payload"])
            events.append(Event(**d))
        return events

    def verify(self) -> tuple[bool, int | None]:
        prev, expected = GENESIS, 1
        for e in self.read():
            if e.seq != expected or e.prev_hash != prev or compute_hash(e) != e.hash:
                return False, e.seq
            prev, expected = e.hash, expected + 1
        return True, None
