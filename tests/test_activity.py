"""The agent-activity page and the telemetry summary, both derived from the log."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from trade_agent_view.activity import agent_activity
from trade_agent_view.server import create_app
from trade_agent_view.telemetry import summarize

from .test_scenarios import run
from .test_web import text
from .world import World


def kinds(rows):
    return [r["kind"] for r in rows]


def test_activity_shows_what_the_agent_did_and_what_came_back(tmp_path):
    w, _ = run(tmp_path, "F1")
    rows = agent_activity(w.events())
    page = " | ".join(f"{r['kind']}: {r['text']}" for r in rows)
    assert "Decision: Buy $4,900" in page
    assert "Order: Market buy $4,900" in page
    assert "Venue: A1 60% filled" in page
    assert "Venue: A1:" in page and "still open" in page
    assert "Alert (D1)" in page
    assert "Fault: F1" in page
    # Snapshots, heartbeats and duplicate fill rows are noise here.
    assert not any("fill:" in r["text"] for r in rows)
    assert all(r["kind"] != "Recorder" for r in rows)


def test_repeated_identical_beliefs_collapse_into_one_row(tmp_path):
    w, _ = run(tmp_path, "F1")
    raw = [e for e in w.events("belief")]
    rows = [r for r in agent_activity(w.events()) if r["kind"] == "Belief"]
    assert len(rows) < len(raw)
    assert sum(r["count"] for r in rows) == len(raw)


def test_decision_rows_say_how_old_the_data_was(tmp_path):
    w, _ = run(tmp_path, "F2")
    notes = [r["note"] for r in agent_activity(w.events()) if r["kind"] == "Decision"]
    assert any("stale" in n for n in notes), notes
    assert any("old" in n and "stale" not in n for n in notes), notes


def test_blocked_orders_and_reads_are_visible(tmp_path):
    w, _ = run(tmp_path, "F5")
    rows = agent_activity(w.events())
    assert any("blocked" in r["text"] for r in rows if r["kind"] == "Order")
    (tmp_path / "b").mkdir()
    w2, _ = run(tmp_path / "b", "F2")
    assert "Read" in kinds(agent_activity(w2.events()))


def test_rejected_order_shows_the_exchange_message(tmp_path):
    w, _ = run(tmp_path, "F4")
    venue = [r["text"] for r in agent_activity(w.events()) if r["kind"] == "Venue"]
    assert any("rejected" in v for v in venue), venue


def test_activity_page_and_filters(tmp_path):
    w, _ = run(tmp_path, "F1")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        home = c.get("/").text
        full = text(c.get("/agent").text)
        orders = text(c.get("/agent?show=orders").text)
        decisions = text(c.get("/agent?show=decisions").text)
        bad = c.get("/agent?show=nonsense")
    assert 'href="/agent"' in home
    assert "Agent activity" in full and "Market buy $4,900" in full and "Alert (D1)" in full
    assert "Market buy $4,900" in orders and "Alert (D1)" not in orders and "Position $" not in orders
    assert "Buy $4,900" in decisions and "Market buy" not in decisions
    assert bad.status_code == 422


def test_activity_page_with_nothing_recorded(tmp_path):
    w = World(tmp_path / "e.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        page = text(c.get("/agent").text)
    assert "Nothing from the agent yet" in page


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


def test_telemetry_endpoint_and_page_header(tmp_path):
    w, _ = run(tmp_path, "F1")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        api = c.get("/api/telemetry").json()
        page = text(c.get("/agent").text)
    assert api["orders"]["sent"] == 2
    assert re.search(r"2 orders sent", page) and "0 blocked" in page
