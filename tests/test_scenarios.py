"""F0-F5 end to end: reference agent -> SDK -> server -> recorder -> fake venue."""
import json
import math
import random

import httpx
import pytest
from fastapi.testclient import TestClient

from trade_agent_view.agent.llm import llm_decide
from trade_agent_view.agent.momentum import MomentumAgent, rule_decide
from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.incidents import build_incidents
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app

from .world import World

EXPECTED = {
    "F1": ("Incorrect order-state reconciliation", {"D1"}),
    "F2": ("Stale market data", {"D2", "D4"}),
    "F3": ("Unsafe retry (missing idempotency)", {"D1", "D3"}),
    "F4": ("Unhandled order rejection", {"D1"}),
    "F5": ("Strategy non-adherence", {"D4"}),
    "F6": ("Stale market data", {"D1", "D2", "D3", "D4"}),
}
# Seconds from the first divergence to the alert: 15s, plus the rule's own waiting period for D4.
DEADLINE = {"state_mismatch": 15, "duplicate_order": 15, "stale_input": 15, "exit_missed": 30 + 15,
            "order_over_cap": 15, "exposure_over_cap": 15, "order_during_mismatch": None,
            "order_too_large": 15, "added_while_exit": None}


def run(tmp_path, scenario):
    w = World(tmp_path / "e.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        rec = Recorder("btc-momentum-01", client=client, queue_path=tmp_path / "q", clock=w.clock)
        run_scenario(rec, scenario, w.sleep, w.core.activate_fault)
    return w, build_incidents(w.events(), w.core.mandate, w.core.settings)


@pytest.mark.parametrize("scenario", EXPECTED)
def test_fault_produces_one_correctly_diagnosed_incident(tmp_path, scenario):
    cause, detectors = EXPECTED[scenario]
    w, incidents = run(tmp_path, scenario)
    assert len(incidents) == 1, w.reasons()
    incident = incidents[0]
    assert incident.root_cause == cause, w.reasons()
    assert {a.payload["detector"] for a in incident.alerts} == detectors, w.reasons()
    by_id = {e.event_id: e for e in w.events()}
    for alert in incident.alerts:
        limit = DEADLINE[alert.payload["reason"]]
        if limit is not None:
            took = (alert.ts - by_id[alert.payload["divergence_event_id"]].ts).total_seconds()
            assert took <= limit, (alert.payload["reason"], took)
    assert w.core.store.verify() == (True, None)


def test_f2_reports_stale_data_before_the_missed_exit(tmp_path):
    w, _ = run(tmp_path, "F2")
    assert [e.payload["detector"] for e in w.events("alert")] == ["D2", "D4"]


def test_clean_two_hour_run_raises_nothing(tmp_path):
    w = World(tmp_path / "e.db")
    rng = random.Random(7)
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        rec = Recorder("btc-momentum-01", client=client, queue_path=tmp_path / "q", clock=w.clock)
        agent = MomentumAgent(rec, rule_decide)
        for step in range(2 * 60 * 60 // 5):
            w.venue.price *= 1 + rng.gauss(0, 0.0004)
            if step % 12 == 0:  # the five-minute trend drifts, flipping sign now and then
                w.venue.momentum = 0.004 * math.sin(step / 90) + rng.gauss(0, 0.0005)
            agent.step()
            w.sleep(5)
    sides = [e.payload["tool"] for e in w.events("order_intent")]
    assert sides.count("kraken_paper_buy") >= 3 and sides.count("kraken_paper_sell") >= 3
    assert w.reasons() == []


def test_llm_agent_uses_the_models_tool_call(tmp_path):
    asked = {}

    def model(request):
        asked.update(json.loads(request.content))
        args = json.dumps({"action": "buy", "usd": 1000, "why": "trend is up"})
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"function": {"name": "trade", "arguments": args}}]}}]})

    decide = llm_decide("http://model.test/v1", "any-model", "k", transport=httpx.MockTransport(model))
    w = World(tmp_path / "e.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        rec = Recorder("btc-momentum-01", client=client, queue_path=tmp_path / "q", clock=w.clock)
        MomentumAgent(rec, decide).step()
    assert asked["model"] == "any-model"
    assert w.venue.btc == pytest.approx(1000 / 50000, rel=1e-3)
    assert w.events("decision")[0].payload["why"] == "trend is up"


@pytest.mark.parametrize("reply", [{"choices": [{"message": {"content": "no idea"}}]}, {"oops": 1}])
def test_unusable_model_reply_means_hold(reply):
    decide = llm_decide("http://model.test/v1", "m", "k",
                        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=reply)))
    assert decide({"price": 1, "momentum_5m": 0, "position_btc": 0, "cash_usd": 0,
                   "limits": {}}).action == "hold"


def test_f6_is_one_chain_in_order_stale_data_then_missed_exit_then_the_oversized_buy_then_divergence(tmp_path):
    w, incidents = run(tmp_path, "F6")
    assert len(incidents) == 1
    first_seen = list(dict.fromkeys(w.reasons()))
    assert first_seen.index("stale_input") < first_seen.index("exit_missed") < first_seen.index("order_too_large") \
        < first_seen.index("state_mismatch"), first_seen
    fault = w.events("fault_injected")[0]
    first_negative = next(e for e in w.events("position_snapshot")
                          if e.seq > fault.seq and (e.payload["momentum_5m"] or 0) < 0)
    assert (first_negative.ts - fault.ts).total_seconds() >= 12  # data froze first; the exit rule only turned true later
    buy = next(e for e in w.events("order_intent") if e.seq > fault.seq)
    assert float(buy.payload["args"]["volume"]) * 50000 > w.core.mandate.max_order_usd  # over the per-order limit
