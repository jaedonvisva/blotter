"""An MCP-only agent sends no beliefs or decisions. What the proxy told it stands in for them ("told vs true")."""
from trade_agent_view.config import Mandate, Settings
from trade_agent_view.core import RecorderCore
from trade_agent_view.fleetview import agent_card
from trade_agent_view.incidents import build_incidents
from trade_agent_view.store import SQLiteStore

from .test_web import text, web
from .world import World

AGENT = "btc-momentum-01"


def inferred(w):
    return [e for e in w.events("belief") if e.payload.get("inferred")]


def test_every_reply_to_the_agent_is_recorded(tmp_path):
    w = World(tmp_path / "e.db")
    w.call("kraken_ticker", pairs=["BTCUSD"])
    w.buy(0.05)
    w.call("kraken_paper_balance")
    w.call("kraken_paper_orders")
    w.call("kraken_paper_cancel", order_id="nope")
    told = w.events("agent_told")
    by_tool = {e.payload["tool"]: e.payload for e in told}
    assert by_tool["kraken_ticker"]["as_of"] and not by_tool["kraken_ticker"]["is_error"]
    order = by_tool["kraken_paper_buy"]["order"]
    assert order["status"] == "filled" and order["side"] == "buy" and order["volume"] == 0.05
    assert by_tool["kraken_paper_balance"]["position_btc"] == 0.05
    assert by_tool["kraken_paper_orders"]["open_orders"] == []
    assert by_tool["kraken_paper_cancel"]["is_error"]


def test_mcp_only_agent_told_a_full_fill_that_was_partial_is_caught_by_d1(tmp_path):
    w = World(tmp_path / "e.db")
    w.core.activate_fault("F1")
    w.buy(0.098)
    w.sleep(20)
    assert "state_mismatch" in w.reasons(), w.reasons()
    assert inferred(w) and inferred(w)[-1].payload["position_btc"] == 0.098
    incident = build_incidents(w.events(), w.core.mandate, w.core.settings)[0]
    assert incident.root_cause == "Incorrect order-state reconciliation"
    w.sleep(20)
    assert w.core.status()["unverified"] is True  # checked against what it was told, not against what it believes


def test_an_mcp_only_agent_told_the_truth_raises_nothing(tmp_path):
    w = World(tmp_path / "e.db")
    w.call("kraken_ticker", pairs=["BTCUSD"])
    w.buy(0.05)
    w.sleep(15)
    w.call("kraken_paper_balance")
    w.call("kraken_paper_sell", pair="BTCUSD", volume="0.02")
    w.sleep(20)
    assert w.reasons() == [], w.reasons()
    assert inferred(w)[-1].payload["position_btc"] == 0.03


def test_an_agent_that_reports_its_own_beliefs_is_judged_on_those_only(tmp_path):
    w = World(tmp_path / "e.db")
    w.belief(0.0)
    w.buy(0.05)
    w.belief(0.05)
    w.sleep(15)
    assert not inferred(w) and w.reasons() == []


def test_mcp_only_order_placed_on_old_data_is_caught_by_d2(tmp_path):
    w = World(tmp_path / "e.db")
    w.core.activate_fault("F2")
    w.call("kraken_ticker", pairs=["BTCUSD"])  # the first read after the fault: frozen from here
    w.sleep(40)
    w.call("kraken_ticker", pairs=["BTCUSD"])  # still the old data
    w.buy(0.02)
    stale = [e for e in w.events("alert") if e.payload["reason"] == "stale_input"]
    assert len(stale) == 1 and "40s old" in stale[0].payload["detail"], w.reasons()


def test_mcp_only_order_on_fresh_data_or_no_data_raises_no_stale_alert(tmp_path):
    w = World(tmp_path / "e.db")
    w.buy(0.02)  # never read anything: nothing can be said about its data
    w.call("kraken_ticker", pairs=["BTCUSD"])
    w.buy(0.02)
    assert "stale_input" not in w.reasons()


def test_told_state_survives_a_restart(tmp_path):
    w = World(tmp_path / "e.db")
    w.buy(0.05)
    again = RecorderCore(SQLiteStore(w.path), w.venue, Mandate(agent_id=AGENT), Settings(), w.clock)
    w.run(again.start())
    w.run(again.tool_call(AGENT, "kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.01"}))
    beliefs = [e for e in again.store.read() if e.type == "belief" and e.payload.get("inferred")]
    assert beliefs[-1].payload["position_btc"] == 0.06


def test_an_mcp_only_agent_is_not_shown_as_waiting_and_the_page_says_it_is_inferred(tmp_path):
    w = World(tmp_path / "e.db")
    w.buy(0.05)
    card = agent_card(w.core, w.core.events(), w.core.incidents())
    assert card["state"] == "ok" and card["last_seen"]
    with web(w) as c:
        page = text(c.get("/agents/btc-momentum-01").text)
        raw = text(c.get("/agents/btc-momentum-01/raw").text)
    assert "Agent was told" in page and "Agent says" not in page
    assert "Told the agent: paper_buy filled" in raw
