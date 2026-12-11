"""The immediate answer to 'what is this agent doing?': a verdict, what it says vs what the exchange says, the steps."""
from trade_agent_view.activity import trace
from trade_agent_view.fleetview import agent_card
from trade_agent_view.nowview import now_panel

from .test_fleetview import played
from .world import World


def panel(w):
    ev = w.events()
    card = agent_card(w.core, ev, w.core.incidents())
    return now_panel(ev, w.core.mandate, w.core.clock(), card)


def test_a_divergence_is_the_headline_with_both_sides_shown(tmp_path):
    p = panel(played(tmp_path, "F1"))
    assert p["tone"] == "alert"
    assert "believes" in p["headline"] and "exchange shows" in p["headline"]
    assert p["agent"]["position"] in p["headline"] and p["exchange"]["position"] in p["headline"]
    assert p["agent"]["position"] != p["exchange"]["position"] and p["agent"]["orders"] == "no open orders"
    assert p["match"] is False


def test_a_healthy_agent_says_what_it_holds_and_what_it_last_decided(tmp_path):
    w = World(tmp_path / "ok.db")
    from fastapi.testclient import TestClient
    from trade_agent_view.sdk import Recorder
    from trade_agent_view.server import create_app
    from trade_agent_view.agent.scripted import run_scenario
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        rec = Recorder("btc-momentum-01", client=c, queue_path=tmp_path / "q", clock=w.clock)
        run_scenario(rec, "F4", w.sleep, lambda *_: None)  # an order is rejected and the fault is not injected here
    p = panel(w)
    assert p["tone"] in ("ok", "alert")
    assert p["last_decision"]["title"] and p["last_decision"]["ago"].endswith("ago")


def test_an_empty_agent_says_it_is_waiting(tmp_path):
    p = panel(World(tmp_path / "e.db"))
    assert p["tone"] == "quiet" and "waiting" in p["headline"].lower()
    assert p["agent"] is None and p["match"] is None


def test_stale_data_is_named_in_the_headline(tmp_path):
    p = panel(played(tmp_path, "F2"))
    assert p["tone"] == "alert" and "data" in p["headline"].lower()


def test_each_trade_block_reads_as_four_steps_and_flags_the_mismatch(tmp_path):
    (tmp_path / "f2").mkdir()
    blocks = trace(played(tmp_path, "F1").events())
    first = next(b for b in blocks if b["has_order"])
    steps = {s["label"]: s for s in first["steps"]}
    assert list(steps) == ["Decided", "Sent", "Exchange", "Agent recorded"]
    assert "Buy $4,900" in steps["Decided"]["text"]
    assert "60% filled" in steps["Exchange"]["text"] and "still open" in steps["Exchange"]["text"]
    assert steps["Agent recorded"]["bad"] is True and steps["Exchange"]["bad"] is False
    hold = next(b for b in trace(played(tmp_path / "f2", "F2").events()) if b["title"] == "Hold")
    assert hold["steps"] == []
