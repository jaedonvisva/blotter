"""The one record type in the system, and how it is hashed."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

GENESIS = "0" * 64


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | datetime) -> datetime:
    """ISO-8601 with a timezone. Naive times are rejected: they cannot be compared safely."""
    ts = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if ts.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value!r}")
    return ts.astimezone(timezone.utc)


@dataclass(frozen=True)
class Event:
    event_id: str
    seq: int
    agent_id: str
    ts: datetime
    source: str  # agent | proxy | venue | system
    type: str
    decision_id: str | None
    client_order_id: str | None
    payload: dict
    prev_hash: str
    hash: str = ""

    def to_json(self) -> dict:
        return {**asdict(self), "ts": self.ts.isoformat()}


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compute_hash(event: Event) -> str:
    body = event.to_json()
    del body["hash"]
    return hashlib.sha256(canonical(body).encode()).hexdigest()
