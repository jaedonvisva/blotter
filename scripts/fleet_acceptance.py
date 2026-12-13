"""Run several agents at once against real Kraken paper: one recorder, one paper account per agent.

    .venv/bin/python scripts/fleet_acceptance.py [round numbers, default all]

Round 1 runs F1, F2 and F3 together; round 2 runs F4, F5 and F6; round 3 runs an unfaulted reference agent with two
MCP-only agents (a plain MCP client: no SDK, so no beliefs and no decisions). Every agent gets a fresh paper account and
its own log. Afterwards each log is checked against its scenario (root cause, detectors,
what the agent actually did, hash chain), and each agent's log must hold no other agent's alerts.
"""
import asyncio
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

from trade_agent_view.agent.checks import EXPECTED, check_behaviour
from trade_agent_view.config import Mandate, Settings
from trade_agent_view.incidents import build_incidents
from trade_agent_view.store import SQLiteStore
from trade_agent_view.telemetry import summarize

TAV = str(Path(sys.executable).parent / "tav")
ROUNDS = [{"btc-fleet-f1": "F1", "btc-fleet-f2": "F2", "btc-fleet-f3": "F3"},
          {"btc-fleet-f4": "F4", "btc-fleet-f5": "F5", "btc-fleet-f6": "F6"},
          {"btc-fleet-ref": None, "btc-fleet-mcp1": "MCP-F1", "btc-fleet-mcp2": "MCP-F2"}]
# What each MCP-only run must produce. It can only be judged on what it was told and what it read.
MCP_EXPECTED = {"MCP-F1": ("Incorrect order-state reconciliation", "state_mismatch"),
                "MCP-F2": ("Stale market data", "stale_input")}


async def mcp_only(url: str, agent: str, plan: str) -> None:
    """A bare MCP client playing the F1 or F2 story: it calls tools and says nothing about itself."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    def fault(scenario):
        httpx.post(f"{url}/api/fault", json={"agent_id": agent, "scenario": scenario}, timeout=30).raise_for_status()

    async with streamable_http_client(f"{url}/mcp/{agent}") as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await asyncio.sleep(5)
            if plan == "MCP-F1":
                fault("F1")
                await session.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.05"})
                await asyncio.sleep(25)
            else:
                fault("F2")
                await session.call_tool("kraken_ticker", {"pairs": ["BTCUSD"]})
                await asyncio.sleep(40)
                await session.call_tool("kraken_ticker", {"pairs": ["BTCUSD"]})
                await session.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.02"})
                await asyncio.sleep(10)


def run_round(stamp: str, n: int, plan: dict[str, str | None], port: int) -> list[dict]:
    root = Path(f"data/fleet-acceptance/{stamp}/round{n}")
    root.mkdir(parents=True)
    fleet = root / "fleet.yaml"
    fleet.write_text(yaml.safe_dump({"agents": [{"id": a, "workspace": f"fa-{stamp}-{a}"} for a in plan]}))
    url = f"http://127.0.0.1:{port}"
    log = open(root / "server.log", "w")
    server = subprocess.Popen([TAV, "serve", "--allow-faults", "--fleet", str(fleet), "--data-dir", str(root), "--port", str(port)],
                              stdout=log, stderr=subprocess.STDOUT)
    started = time.time()
    try:
        for _ in range(120):
            try:
                st = httpx.get(f"{url}/api/status", timeout=15).json()
                if all(a["venue_reachable"] for a in st["agents"].values()):
                    break
            except (httpx.HTTPError, KeyError):
                pass
            time.sleep(1)
        else:
            raise SystemExit(f"round {n}: recorder never became ready, see {root / 'server.log'}")
        print(f"round {n}: ready in {time.time() - started:.0f}s, {len(plan)} paper accounts up", flush=True)
        jobs = []
        for agent, sc in plan.items():
            if sc in MCP_EXPECTED:
                continue
            cmd = ([TAV, "scenario", sc, "--agent-id", agent, "--url", url] if sc else
                   [TAV, "agent", "--agent-id", agent, "--url", url, "--duration", "100", "--interval", "4"])
            jobs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        async def drive():
            await asyncio.gather(*(mcp_only(url, a, sc) for a, sc in plan.items() if sc in MCP_EXPECTED))
        asyncio.run(drive())
        for j in jobs:
            j.wait()
        time.sleep(5)
        page_ok = httpx.get(url + "/", timeout=30).status_code == 200
    finally:
        server.terminate()
        server.wait(20)
        log.close()
    results = []
    for agent, sc in plan.items():
        store = SQLiteStore(root / f"{agent}.db")
        ev = store.read()
        inc = build_incidents(ev, Mandate(agent_id=agent), Settings())
        t = summarize(ev)
        detectors = {a.payload["detector"] for i in inc for a in i.alerts}
        causes = [i.root_cause for i in inc]
        chain = store.verify()[0]
        foreign = {e.agent_id for e in ev} - {agent}
        gaps = sum(e.type == "venue_gap" for e in ev)
        if sc in MCP_EXPECTED:
            cause, reason = MCP_EXPECTED[sc]
            fired = {a.payload["reason"] for i in inc for a in i.alerts}
            checks, ok = [], causes[:1] == [cause] and reason in fired and not any(e.source == "agent" for e in ev)
        elif sc:
            cause, expected = EXPECTED[sc]
            checks = check_behaviour(sc, ev)
            ok = causes[:1] == [cause] and expected <= detectors and all(c.ok for c in checks)
        else:
            checks, ok = [], t["orders"]["sent"] > 0 and not t["alerts"]
        ok = ok and chain and not foreign
        print(f"  {agent} ({sc or 'reference'}): {'PASS' if ok else 'FAIL'}  causes {causes}  detectors {sorted(detectors)}  "
              f"events {len(ev)}  orders {t['orders']['sent']}  gaps {gaps}  chain {'ok' if chain else 'BROKEN'}"
              f"{'  FOREIGN ' + str(foreign) if foreign else ''}", flush=True)
        for c in checks:
            print(f"      {'ok  ' if c.ok else 'FAIL'} {c.name}  [{c.detail[:70]}]")
        results.append({"agent": agent, "scenario": sc, "ok": ok, "telemetry": t, "causes": causes})
    print(f"  overview page served: {page_ok}", flush=True)
    return results


if __name__ == "__main__":
    stamp = datetime.now().strftime("%m%d-%H%M%S")
    out = []
    wanted = [int(a) for a in sys.argv[1:]] or list(range(1, len(ROUNDS) + 1))  # round numbers; default all
    for n in wanted:
        out += run_round(stamp, n, ROUNDS[n - 1], 8796 + n)
    Path(f"data/fleet-acceptance/{stamp}/results.json").write_text(json.dumps(out, indent=2, default=str))
    bad = [r["agent"] for r in out if not r["ok"]]
    print(f"\n{len(out) - len(bad)}/{len(out)} agents behaved as expected" + (f"; FAILED: {bad}" if bad else ""))
    sys.exit(1 if bad else 0)
