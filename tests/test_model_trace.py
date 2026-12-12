"""Decisions say which model made them, and carry hashes of what it was asked and what it answered."""
import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from trade_agent_view.activity import trace
from trade_agent_view.agent.llm import llm_decide
from trade_agent_view.agent.momentum import MomentumAgent
from trade_agent_view.nowview import now_panel
from trade_agent_view.fleetview import agent_card
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app
from trade_agent_view.telemetry import summarize

from .test_web import text, web
from .world import World

AGENT = "btc-momentum-01"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture
def w(tmp_path):
    return World(tmp_path / "e.db")


def rec_for(w, client, tmp_path):
    return Recorder(AGENT, client=client, queue_path=tmp_path / "q", clock=w.clock)


def decide_with_model(rec):
    return rec.decision("buy", 0.05, "momentum up", [], model="claude-test", model_version="2026-12-01",
                        prompt="SECRET PROMPT TEXT", response='{"action":"buy"}')


def test_sdk_records_model_version_and_hashes_but_not_the_text(w, tmp_path):
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        decide_with_model(rec_for(w, client, tmp_path))
    p = w.events("decision")[0].payload
    assert p["model"] == "claude-test" and p["model_version"] == "2026-12-01"
    assert p["prompt_hash"] == sha("SECRET PROMPT TEXT") and p["response_hash"] == sha('{"action":"buy"}')
    assert "SECRET PROMPT TEXT" not in json.dumps([e.to_json() for e in w.events()])  # only the hash is kept


def test_decisions_without_a_model_still_work(w, tmp_path):
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        rec_for(w, client, tmp_path).decision("hold", 0, "steady", [])
    p = w.events("decision")[0].payload
    assert not {"model", "model_version", "prompt_hash", "response_hash"} & set(p)


@pytest.mark.parametrize("bad", [{"prompt_hash": "abc"}, {"response_hash": 5}, {"model": 7}, {"model_version": ["x"]},
                                 {"model": "x" * 300}])
def test_malformed_model_fields_are_refused(w, bad):
    payload = {"action": "hold", "size_btc": 0, "why": "x", "inputs": [], "client_ts": w.now.isoformat(), **bad}
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        r = client.post("/api/events", json={"agent_id": AGENT, "type": "decision", "payload": payload,
                                             "decision_id": "d1"})
    assert r.status_code == 422


def test_llm_agent_logs_the_model_the_endpoint_reports_and_hashes_of_the_exchange(w, tmp_path):
    args = json.dumps({"action": "buy", "usd": 1000, "why": "trend is up"})
    seen = {}

    def model(request):
        seen["prompt"] = json.loads(request.content)["messages"]
        return httpx.Response(200, json={"model": "acme-large-2026-12-01", "choices": [{"message": {"tool_calls": [
            {"function": {"name": "trade", "arguments": args}}]}}]})

    decide = llm_decide("http://model.test/v1", "acme-large", "k", transport=httpx.MockTransport(model))
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        MomentumAgent(rec_for(w, client, tmp_path), decide).step()
    p = w.events("decision")[0].payload
    assert p["model"] == "acme-large" and p["model_version"] == "acme-large-2026-12-01"
    assert p["prompt_hash"] == sha(json.dumps(seen["prompt"], sort_keys=True))
    assert p["response_hash"] == sha(args)


def test_pages_and_telemetry_show_the_model(w, tmp_path):
    with web(w) as c:
        decide_with_model(rec_for(w, c, tmp_path))
        html = c.get("/agents/btc-momentum-01").text
        raw = c.get("/agents/btc-momentum-01/raw").text
        api = c.get("/api/telemetry").json()
    page = text(html)
    assert "claude-test" in page and "2026-12-01" in page and sha("SECRET PROMPT TEXT")[:10] in page
    assert "claude-test" in raw
    assert api["decisions"]["by_model"] == {"claude-test 2026-12-01": 1}


def test_trace_blocks_and_the_right_now_panel_carry_the_model(w, tmp_path):
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        decide_with_model(rec_for(w, client, tmp_path))
    ev = w.events()
    block = next(b for b in trace(ev) if b["title"].startswith("Buy"))
    assert block["model"] == {"name": "claude-test", "version": "2026-12-01",
                              "prompt": sha("SECRET PROMPT TEXT")[:10], "response": sha('{"action":"buy"}')[:10]}
    panel = now_panel(ev, w.core.mandate, w.core.clock(), agent_card(w.core, ev, w.core.incidents()))
    assert panel["last_decision"]["model"] == "claude-test 2026-12-01"


def test_llm_timeout_and_reasoning_effort_can_be_set_for_slow_local_models():
    seen = []

    def model(request):
        seen.append((json.loads(request.content), request.extensions["timeout"]["read"]))
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{"function": {
            "name": "trade", "arguments": json.dumps({"action": "hold", "usd": 0, "why": "x"})}}]}}]})

    obs = {"price": 1, "momentum_5m": 0, "position_btc": 0, "cash_usd": 0, "limits": {}}
    llm_decide("http://m.test/v1", "m", "", transport=httpx.MockTransport(model))(obs)
    llm_decide("http://m.test/v1", "m", "", transport=httpx.MockTransport(model), timeout=90,
               reasoning_effort="none")(obs)
    assert seen[0][1] == 25 and "reasoning_effort" not in seen[0][0]  # unchanged by default
    assert seen[1][1] == 90 and seen[1][0]["reasoning_effort"] == "none"


def test_a_failed_model_call_still_says_which_model_and_what_it_was_asked(w, tmp_path):
    def model(request):
        raise httpx.ReadTimeout("too slow", request=request)

    decide = llm_decide("http://model.test/v1", "slow-model", "", transport=httpx.MockTransport(model))
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        MomentumAgent(rec_for(w, client, tmp_path), decide).step()
    p = w.events("decision")[0].payload
    assert p["action"] == "hold" and p["model"] == "slow-model" and len(p["prompt_hash"]) == 64
    assert "response_hash" not in p and "model_version" not in p  # nothing came back to name or hash
