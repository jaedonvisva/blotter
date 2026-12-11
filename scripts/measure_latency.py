"""Time paper orders sent straight to Kraken against the same orders through the recorder.

    .venv/bin/python scripts/measure_latency.py [rounds]
"""
import asyncio
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

from trade_agent_view.cli import ensure_workspace, find_binary
from trade_agent_view.venue import KrakenVenue

rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 10
stamp = datetime.now().strftime("%m%d-%H%M%S")
ARGS = {"pair": "BTCUSD", "volume": "0.001"}


async def direct() -> list[float]:
    ensure_workspace(f"lat-direct-{stamp}")
    venue = KrakenVenue(find_binary("kraken-mcp"), f"lat-direct-{stamp}")
    times = []
    await venue.call("kraken_paper_balance", {})  # connect first, as a running agent would have
    for i in range(rounds):
        side = "buy" if i % 2 == 0 else "sell"
        start = time.perf_counter()
        r = await venue.call(f"kraken_paper_{side}", ARGS)
        times.append(time.perf_counter() - start)
        assert not r.is_error, r.data
    await venue.close()
    return times


def proxied() -> list[float]:
    url, db = "http://127.0.0.1:8792", f"data/latency/{stamp}.db"
    server = subprocess.Popen([str(Path(sys.executable).parent / "tav"), "serve", "--db", db,
                               "--workspace", f"lat-proxy-{stamp}", "--port", "8792"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                if httpx.get(f"{url}/api/status", timeout=10).json()["venue_reachable"]:
                    break
            except httpx.HTTPError:
                time.sleep(1)
        client, times = httpx.Client(base_url=url, timeout=60), []
        for i in range(rounds):
            side = "buy" if i % 2 == 0 else "sell"
            start = time.perf_counter()
            r = client.post("/api/tool", json={"agent_id": "btc-momentum-01", "tool": f"kraken_paper_{side}",
                                               "args": ARGS}).json()
            times.append(time.perf_counter() - start)
            assert not r["is_error"], r
            time.sleep(1.5)  # let regular polls run in between, as they would for a real agent
        return times
    finally:
        server.terminate()
        server.wait(15)


def show(label, t):
    t = sorted(t)
    print(f"{label:22} median {statistics.median(t) * 1000:5.0f} ms   fastest {t[0] * 1000:5.0f}   slowest {t[-1] * 1000:5.0f}")


d, p = asyncio.run(direct()), proxied()
show("straight to Kraken", d)
show("through the recorder", p)
print(f"recorder adds a median of {(statistics.median(p) - statistics.median(d)) * 1000:.0f} ms per order ({rounds} orders each)")
