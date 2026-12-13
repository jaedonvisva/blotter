"""One recorder watching several agents, each with its own account, mandate, log and detectors."""
import asyncio
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.incidents import build_incidents
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app

from .world import World


@pytest.fixture
def two(tmp_path):
    a = World(tmp_path / "a.db", agent_id="alpha")
    b = World(tmp_path / "b.db", agent_id="beta")
    return a, b


def client(*worlds):
    app = create_app([w.core for w in worlds], poll=False, allow_faults=True)
    return TestClient(app, base_url="http://127.0.0.1")


def test_each_agent_s_calls_and_events_land_only_in_its_own_log(two, tmp_path):
    a, b = two
    with client(a, b) as c:
        ra = Recorder("alpha", client=c, queue_path=tmp_path / "qa", clock=a.clock)
        rb = Recorder("beta", client=c, queue_path=tmp_path / "qb", clock=b.clock)
        ra.belief(0.0, [])
        rb.belief(0.0, [])
        d = ra.decision("buy", 0.02, "test", [])
        ra.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.020000"}, decision=d)
    assert a.venue.btc == 0.02 and b.venue.btc == 0
    assert any(e.type == "order_intent" for e in a.events()) and not any(e.type == "order_intent" for e in b.events())
    assert {e.agent_id for e in a.events() if e.source == "agent"} == {"alpha"}
    assert {e.agent_id for e in b.events() if e.source == "agent"} == {"beta"}


def test_unknown_agent_is_refused_everywhere(two):
    a, b = two
    with client(a, b) as c:
        tool = c.post("/api/tool", json={"agent_id": "ghost", "tool": "kraken_ticker", "args": {"pair": "BTCUSD"}})
        event = c.post("/api/events", json={"agent_id": "ghost", "type": "heartbeat", "payload": {}})
    assert tool.json()["is_error"] and tool.json()["data"]["error"] == "unknown_agent"
    assert event.status_code == 422


def test_a_fault_on_one_agent_leaves_the_other_alone(two, tmp_path):
    a, b = two
    with client(a, b) as c:
        assert c.post("/api/fault", json={"scenario": "F1"}).status_code == 422  # which agent?
        assert c.post("/api/fault", json={"scenario": "F1", "agent_id": "alpha"}).json() == {"fault": "F1"}
        ra = Recorder("alpha", client=c, queue_path=tmp_path / "qa", clock=a.clock)
        rb = Recorder("beta", client=c, queue_path=tmp_path / "qb", clock=b.clock)
        run_scenario(rb, "F4", b.sleep, lambda s: c.post("/api/fault", json={"scenario": s, "agent_id": "beta"}))
        status = c.get("/api/status").json()
    assert status["agents"]["alpha"]["fault"] == "F1" and status["agents"]["beta"]["fault"] == "F4"
    assert [e.payload["scenario"] for e in a.events("fault_injected")] == ["F1"]
    assert [e.payload["scenario"] for e in b.events("fault_injected")] == ["F4"]


def test_detectors_do_not_cross_agents(two, tmp_path):
    a, b = two
    with client(a, b) as c:
        ra = Recorder("alpha", client=c, queue_path=tmp_path / "qa", clock=a.clock)
        run_scenario(ra, "F1", a.sleep, lambda s: c.post("/api/fault", json={"scenario": s, "agent_id": "alpha"}))
        b.sleep(30)
    assert build_incidents(a.events(), a.core.mandate, a.core.settings)
    assert not b.events("alert")


def test_status_and_telemetry_by_agent(two):
    a, b = two
    with client(a, b) as c:
        both = c.get("/api/status").json()
        one = c.get("/api/status?agent=beta").json()
        tele = c.get("/api/telemetry?agent=alpha").json()
        missing = c.get("/api/status?agent=ghost")
        all_tele = c.get("/api/telemetry").json()
    assert set(both["agents"]) == {"alpha", "beta"} and one["agent_id"] == "beta"
    assert tele["orders"]["sent"] == 0 and missing.status_code == 404
    assert set(all_tele["agents"]) == {"alpha", "beta"}


def test_a_single_agent_keeps_the_old_shape(tmp_path):
    w = World(tmp_path / "s.db")
    with client(w) as c:
        assert c.get("/api/status").json()["agent_id"] == "btc-momentum-01"
        assert c.post("/api/fault", json={"scenario": "F1"}).json() == {"fault": "F1"}


def test_two_agents_cannot_share_an_id(tmp_path):
    a = World(tmp_path / "a.db", agent_id="same")
    b = World(tmp_path / "b.db", agent_id="same")
    with pytest.raises(ValueError, match="same"):
        create_app([a.core, b.core], poll=False)


def test_each_agent_has_its_own_mcp_endpoint(two):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    a, b = two
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app([a.core, b.core], poll=False), port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)

        async def trade(name):
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp/{name}") as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    return await session.call_tool("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.01"})

        result = asyncio.run(trade("beta"))
    finally:
        server.should_exit = True
        thread.join(5)
    assert not result.is_error and b.venue.btc == 0.01 and a.venue.btc == 0
    assert any(e.type == "order_intent" and e.agent_id == "beta" for e in b.events())
