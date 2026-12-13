"""Run F1-F6 against real Kraken paper, each with a fresh paper account and log.

    .venv/bin/python scripts/acceptance.py [F1 F2 ...]
"""
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

from trade_agent_view.agent.checks import EXPECTED, check_behaviour
from trade_agent_view.config import Settings, load_mandate
from trade_agent_view.incidents import build_incidents
from trade_agent_view.store import SQLiteStore
from trade_agent_view.telemetry import summarize
TAV = str(Path(sys.executable).parent / "tav")
TELEMETRY: list[dict] = []


def run(scenario: str, stamp: str, port: int = 8790) -> bool:
    db = f"data/acceptance/{stamp}/{scenario}.db"
    url = f"http://127.0.0.1:{port}"
    server = subprocess.Popen([TAV, "serve", "--allow-faults", "--db", db, "--workspace", f"acc-{stamp}-{scenario}",
                               "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                if httpx.get(f"{url}/api/status", timeout=10).json()["venue_reachable"]:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            print(f"{scenario}: FAIL recorder never became ready")
            return False
        subprocess.run([TAV, "scenario", scenario, "--url", url], check=True, stdout=subprocess.DEVNULL)
        time.sleep(4)
    finally:
        server.terminate()
        server.wait(15)

    store = SQLiteStore(db)
    events = store.read()
    by_id = {e.event_id: e for e in events}
    incidents = build_incidents(events, load_mandate("examples/mandate.yaml"), Settings())
    cause, detectors = EXPECTED[scenario]
    got_causes = [i.root_cause for i in incidents]
    got = {a.payload["detector"] for i in incidents for a in i.alerts}
    gaps = sum(e.type == "venue_gap" for e in events)
    checks = check_behaviour(scenario, events)
    behaved = all(c.ok for c in checks)
    chain_ok = store.verify()[0]
    ok = got_causes == [cause] and detectors <= got and chain_ok and behaved
    print(f"{scenario}: {'PASS' if ok else 'FAIL'}  root cause {got_causes}  detectors {sorted(got)}  "
          f"events {len(events)}  venue gaps {gaps}  chain {'ok' if chain_ok else 'BROKEN'}")
    for c in checks:
        print(f"      {'ok  ' if c.ok else 'FAIL'} agent did: {c.name}  [{c.detail[:80]}]")
    if got - detectors:
        print(f"      incidental alerts (not what this scenario tests): {sorted(got - detectors)}")
    for i in incidents:
        for a in i.alerts:
            took = (a.ts - by_id[a.payload["divergence_event_id"]].ts).total_seconds()
            mark = "" if a.payload["detector"] in detectors else "  (incidental)"
            print(f"      {a.payload['detector']} {a.payload['reason']:22} {took:5.1f}s after divergence{mark}")
    summary = summarize(events)
    summary.update(scenario=scenario, passed=ok, root_cause=got_causes, expected_root_cause=cause,
                   incidental_detectors=sorted(got - detectors),
                   behaviour_checks=[{"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks])
    TELEMETRY.append(summary)
    return ok


if __name__ == "__main__":
    stamp = datetime.now().strftime("%m%d-%H%M%S")
    results = [run(s, stamp) for s in (sys.argv[1:] or list(EXPECTED))]
    Path(f"data/acceptance/{stamp}/telemetry.json").write_text(json.dumps(TELEMETRY, indent=2))
    print(f"{sum(results)}/{len(results)} passed  (logs and telemetry.json in data/acceptance/{stamp}/)")
    sys.exit(0 if all(results) else 1)
