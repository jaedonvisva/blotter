"""How slow do the pages get as a log grows?  .venv/bin/python scripts/bench_pages.py [events] [agents]

Builds synthetic logs (about 3.3 events a second per agent, like a busy one), then times what a page request costs
the way a browser tab polling every 1.5s would see it. Uses the fake exchange and a temp directory.
"""
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.core import RecorderCore
from trade_agent_view.server import create_app
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import FakeVenue

N = int(sys.argv[1]) if len(sys.argv) > 1 else 60000
AGENTS = int(sys.argv[2]) if len(sys.argv) > 2 else 3


def build(path: Path, agent: str, count: int, start: datetime) -> RecorderCore:
    store = SQLiteStore(path)
    t, i = start, 0
    store.append(agent, "system", "recorder_started", {"previous_event_ts": None}, ts=t)
    while i < count:
        t += timedelta(seconds=1)
        price = 46000 + (i // 7) % 400
        held = 0.1 if (i // 900) % 2 else 0.0
        if i % 3 == 0:
            store.append(agent, "venue", "position_snapshot", {"position_btc": held, "price": price, "cash_usd": 1e5,
                         "open_orders": [], "momentum_5m": 0.001, "momentum_overridden": False}, ts=t)
        as_of = (t - timedelta(seconds=1)).isoformat()
        store.append(agent, "proxy", "tool_call", {"tool": "kraken_ticker", "args": {"pair": "BTCUSD"}, "forwarded": True}, ts=t)
        store.append(agent, "agent", "decision", {"action": "hold", "size_btc": 0, "why": "no change", "client_ts": t.isoformat(),
                     "inputs": [{"feed": "kraken", "price": price, "as_of": as_of}]}, ts=t, decision_id=f"d{i}")
        store.append(agent, "agent", "belief", {"position_btc": held, "open_orders": [], "client_ts": t.isoformat()}, ts=t)
        i += 4
    return RecorderCore(store, FakeVenue(clock=lambda: t), Mandate(agent_id=agent), Settings(), clock=lambda: t)


def timed(label, fn, repeat=3):
    best = min((lambda s: (fn(), time.perf_counter() - s)[1])(time.perf_counter()) for _ in range(repeat))
    print(f"  {label:34} {best * 1000:8.0f} ms")
    return best


if __name__ == "__main__":
    tmp = Path(tempfile.mkdtemp())
    start = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
    t0 = time.perf_counter()
    cores = [build(tmp / f"a{k}.db", f"agent-{k}", N, start) for k in range(AGENTS)]
    print(f"{AGENTS} agents x {N:,} events built in {time.perf_counter() - t0:.0f}s")
    with TestClient(create_app(cores, poll=False), base_url="http://127.0.0.1") as c:
        c.get("/")
        timed("overview page  (GET /)", lambda: c.get("/"))
        timed("agent page     (GET /agents/x)", lambda: c.get("/agents/agent-0"))
        timed("incidents page (GET /incidents)", lambda: c.get("/incidents"))
        timed("telemetry      (GET /api/telemetry)", lambda: c.get("/api/telemetry"))
    print(f"  {'one agent: store.read() alone':34} {timed('r', cores[0].store.read) * 1000:8.0f} ms")
