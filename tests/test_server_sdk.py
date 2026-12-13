import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from trade_agent_view.sdk import Recorder, RecorderUnavailable
from trade_agent_view.server import create_app

from .world import World

AGENT = "btc-momentum-01"


@pytest.fixture
def w(tmp_path):
    return World(tmp_path / "e.db")


def sdk(w, client, tmp_path):
    return Recorder(AGENT, client=client, queue_path=tmp_path / "queue.jsonl", clock=w.clock)


def client_for(w):
    return TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1")


def test_sdk_round_trip(w, tmp_path):
    with client_for(w) as client:
        rec = sdk(w, client, tmp_path)
        ticker = rec.call_tool("kraken_ticker", {"pairs": ["BTCUSD"]}).data
        snap = rec.snapshot("kraken", ticker["XXBTZUSD"]["last_price"], ticker["as_of"])
        did = rec.decision("buy", 0.05, "momentum up", [snap])
        result = rec.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.05"}, decision=did)
        rec.belief(0.05, [])
        rec.heartbeat()
    assert not result.is_error
    intent = w.events("order_intent")[0]
    assert intent.decision_id == did and intent.payload["decision_inferred"] is False
    assert w.events("belief")[0].payload["position_btc"] == 0.05
    assert w.events("decision")[0].payload["why"] == "momentum up"


def test_unreachable_recorder_queues_logging_and_resends_in_order(w, tmp_path):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    down = httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://127.0.0.1")
    rec = sdk(w, down, tmp_path)
    did = rec.decision("buy", 0.05, "x", [])
    rec.belief(0.05, [])  # neither call raises
    made_at = w.now.isoformat()
    with pytest.raises(RecorderUnavailable):
        rec.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.05"})
    w.sleep(60)
    with client_for(w) as client:
        sdk(w, client, tmp_path).heartbeat()
    sent = [e for e in w.events() if e.source == "agent"]
    assert [e.type for e in sent] == ["decision", "belief", "heartbeat"]
    assert sent[0].decision_id == did and sent[1].payload["client_ts"] == made_at
    assert not (tmp_path / "queue.jsonl").exists()


def test_malformed_input_is_a_422_and_the_recorder_carries_on(w, tmp_path):
    with client_for(w) as client:
        for body in [
            {"agent_id": AGENT, "type": "belief", "payload": {}},
            {"agent_id": AGENT, "type": "belief",
             "payload": {"position_btc": 1, "open_orders": [], "client_ts": "2026-12-11T10:00:00"}},
            {"agent_id": "someone-else", "type": "heartbeat", "payload": {}},
            {"type": "heartbeat"},
        ]:
            assert client.post("/api/events", json=body).status_code == 422, body
        with pytest.raises(ValueError):
            sdk(w, client, tmp_path).belief("lots", [])
        assert client.get("/api/status").json()["recording"] is True


def test_requests_from_other_hosts_and_web_pages_are_refused(w):
    with client_for(w) as client:
        assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 400
        r = client.post("/api/fault", json={"scenario": "F5"}, headers={"origin": "https://evil.example"})
        assert r.status_code == 403
    assert w.core.faults.scenario is None


def test_fault_endpoint(w):
    app = create_app(w.core, poll=False, allow_faults=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/api/fault", json={"scenario": "F1"}).status_code == 200
        assert client.post("/api/fault", json={"scenario": "F9"}).status_code == 422
        assert client.post("/api/fault", json={"scenario": None}).status_code == 200
    assert [e.payload["scenario"] for e in w.events("fault_injected")] == ["F1"]


def test_plain_mcp_client_can_trade_through_the_proxy(w):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(w.core, poll=False), port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)

        async def trade():
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    result = await session.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.01"})
                    return names, result

        names, result = asyncio.run(trade())
    finally:
        server.should_exit = True
        thread.join(5)
    assert "kraken_paper_buy" in names and "kraken_paper_reset" not in names
    assert not result.is_error
    assert w.venue.btc == 0.01 and w.events("order_intent")
