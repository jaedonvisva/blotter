"""The telemetry summary, derived from the log."""
import json

from fastapi.testclient import TestClient

from trade_agent_view.server import create_app
from trade_agent_view.telemetry import summarize

from .test_scenarios import run


def test_telemetry_counts_orders_alerts_and_timing(tmp_path):
    w, _ = run(tmp_path, "F1")
    t = summarize(w.events())
    assert t["orders"]["sent"] == 2 and t["orders"]["blocked"] == 0 and t["orders"]["rejected"] == 0
    assert t["decisions"]["by_action"] == {"buy": 2}
    assert t["chain_events"] == len(w.events())
    assert {a["detector"] for a in t["alerts"]} == {"D1"}
    mismatch = next(a for a in t["alerts"] if a["reason"] == "state_mismatch")
    assert 10 <= mismatch["seconds_after_divergence"] <= 15  # 10s grace, then the next poll
    assert t["polls"]["count"] > 3 and 2.5 <= t["polls"]["median_gap_s"] <= 3.5
    assert t["order_latency_ms"]["count"] == 2
    assert t["gaps"] == 0
    json.dumps(t)  # must be plain data


def test_telemetry_counts_blocked_and_rejected(tmp_path):
    w5, _ = run(tmp_path, "F5")
    assert summarize(w5.events())["orders"]["blocked"] >= 3
    (tmp_path / "b").mkdir()
    w4, _ = run(tmp_path / "b", "F4")
    assert summarize(w4.events())["orders"]["rejected"] == 1


def test_telemetry_endpoint(tmp_path):
    w, _ = run(tmp_path, "F1")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        api = c.get("/api/telemetry").json()
    assert api["orders"]["sent"] == 2
