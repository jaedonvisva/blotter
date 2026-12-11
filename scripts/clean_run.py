"""F0: the reference agent on real Kraken paper with no faults. Passes only with zero alerts.

    .venv/bin/python scripts/clean_run.py [seconds, default 7200]
"""
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx

from trade_agent_view.store import SQLiteStore

TAV = str(Path(sys.executable).parent / "tav")
seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 7200
stamp = datetime.now().strftime("%m%d-%H%M%S")
out = Path(f"data/f0/{stamp}")
out.mkdir(parents=True)
db, url = str(out / "events.db"), "http://127.0.0.1:8791"


def summary() -> tuple[int, str]:
    events = SQLiteStore(db).read()
    n = Counter(e.type for e in events)
    orders = Counter(e.payload["tool"].rsplit("_", 1)[1] for e in events if e.type == "order_intent")
    return n["alert"], (f"events {len(events)}, decisions {n['decision']}, buys {orders['buy']}, "
                        f"sells {orders['sell']}, venue gaps {n['venue_gap']}, alerts {n['alert']}")


server = subprocess.Popen([TAV, "serve", "--db", db, "--workspace", f"f0-{stamp}", "--port", "8791"],
                          stdout=(out / "server.log").open("w"), stderr=subprocess.STDOUT)
agent = None
try:
    for _ in range(60):
        try:
            if httpx.get(f"{url}/api/status", timeout=10).json()["venue_reachable"]:
                break
        except httpx.HTTPError:
            time.sleep(1)
    agent = subprocess.Popen([TAV, "agent", "--url", url, "--duration", str(seconds)],
                             stdout=(out / "agent.log").open("w"), stderr=subprocess.STDOUT)
    start = time.monotonic()
    next_report = 600
    while agent.poll() is None:
        time.sleep(15)
        alerts, line = summary()
        if alerts or server.poll() is not None:
            print(f"STOPPING after {time.monotonic() - start:.0f}s: {line}", flush=True)
            break
        if time.monotonic() - start >= next_report:
            print(f"{next_report // 60} min: {line}", flush=True)
            next_report += 600
    ran = time.monotonic() - start
finally:
    for p in (agent, server):
        if p and p.poll() is None:
            p.terminate()
            p.wait(15)

alerts, line = summary()
store = SQLiteStore(db)
chain = store.verify()[0]
events = store.read()
# The venue is polled every 3s, so a long silence in the log means the machine slept or the recorder stalled.
silences = [(a.ts, b.ts) for a, b in zip(events, events[1:]) if (b.ts - a.ts).total_seconds() > 30]
wall = (events[-1].ts - events[0].ts).total_seconds() if events else 0
passed = alerts == 0 and chain and not silences and wall >= seconds - 20
print(f"F0 {'PASS' if passed else 'FAIL'}: ran {wall / 60:.0f} min by the clock, {line}, "
      f"chain {'ok' if chain else 'BROKEN'} ({db})")
for a, b in silences:
    print(f"  recording silent from {a:%H:%M:%S} to {b:%H:%M:%S} UTC: the machine probably slept")
sys.exit(0 if passed else 1)
