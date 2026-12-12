"""Seconds from the first divergence to each alert, across saved real-Kraken runs.

    .venv/bin/python scripts/detection_times.py [directory ...]     default: data/acceptance data/fleet-acceptance

Prints a markdown table. "Divergence" is the event each alert points back to (see the alert's definition), not the
moment a fault was injected.
"""
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from trade_agent_view.store import SQLiteStore
from trade_agent_view.telemetry import summarize

if __name__ == "__main__":
    roots = sys.argv[1:] or ["data/acceptance", "data/fleet-acceptance"]
    logs = sorted(p for root in roots for p in Path(root).rglob("*.db"))
    seconds: dict[tuple[str, str], list[float]] = defaultdict(list)
    for path in logs:
        for a in summarize(SQLiteStore(path).read())["alerts"]:
            if a["seconds_after_divergence"] is not None:
                seconds[a["detector"], a["reason"]].append(a["seconds_after_divergence"])
    print(f"From {len(logs)} real-Kraken paper logs, {sum(map(len, seconds.values()))} alerts:\n")
    print("| Detector | Alert | Count | Median | Fastest | Slowest |\n|---|---|---|---|---|---|")
    for (detector, reason), v in sorted(seconds.items()):
        print(f"| {detector} | `{reason}` | {len(v)} | {statistics.median(v):.1f} s | {min(v):.1f} s | {max(v):.1f} s |")
