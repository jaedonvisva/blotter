"""Watching a real agent: alerts share an incident when they are about the same thing, not merely close in time."""
from .test_watch_core import Watched


def grouped(w):
    return [sorted(a.payload["reason"] for a in i.alerts) for i in w.core.incidents()]


def hand_order(w, oid="PAPER-HAND"):
    """An order placed outside the agent's tools."""
    w.log("order_submitted", order={"id": oid, "side": "buy", "pair": "BTCUSD", "volume": "0.001", "price": "10000"})
    w.balances()


def test_separate_problems_minutes_apart_are_separate_incidents(tmp_path):
    w = Watched(tmp_path, max_order_usd=100, max_exposure_usd=100)
    w.start_run()
    w.market_buy(0.01)
    w.report(0.01)
    w.sleep(30)
    hand_order(w)
    w.sleep(30)
    w.report(0.01)  # says nothing about the order waiting on the account
    w.sleep(30)

    assert grouped(w) == [["exposure_over_cap", "order_over_cap", "order_too_large"],
                          ["unknown_order"], ["false_claim"]]
    assert [i.root_cause for i in w.core.incidents()] == [
        "Over your limits", "Order the agent did not place", "Agent misreported its position"]


def test_each_incident_shows_only_its_own_alerts(tmp_path):
    w = Watched(tmp_path, max_order_usd=100, max_exposure_usd=100)
    w.start_run()
    w.market_buy(0.01)
    w.report(0.01)
    w.sleep(30)
    hand_order(w)
    w.sleep(30)

    for incident in w.core.incidents():
        shown = [e for e in incident.timeline + incident.events if e.type == "alert"]
        assert {e.event_id for e in shown} == {a.event_id for a in incident.alerts}


def test_two_over_limit_orders_are_two_incidents(tmp_path):
    w = Watched(tmp_path, max_order_usd=100)
    w.start_run()
    w.market_buy(0.01)
    w.sleep(30)
    w.market_buy(0.02)
    w.report(0.03)
    w.sleep(30)

    assert grouped(w) == [["order_too_large"], ["order_too_large"]]
