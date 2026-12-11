import pytest

from .world import World


@pytest.fixture
def w(tmp_path):
    return World(tmp_path / "e.db")


def test_order_is_recorded_before_it_reaches_the_venue(w):
    seen = []
    original = w.venue.call

    async def spy(tool, args):
        if tool == "kraken_paper_buy":
            seen.extend(e.type for e in w.events())
        return await original(tool, args)

    w.venue.call = spy
    assert not w.buy().is_error
    assert "order_intent" in seen and "order_ack" not in seen
    types = [e.type for e in w.events()]
    for t in ("order_intent", "order_ack", "fill", "order_closed"):
        assert t in types
    assert w.events("position_snapshot")[-1].payload["position_btc"] == 0.05


def test_unrecordable_order_is_not_sent(w):
    def broken(*a, **k):
        raise OSError("disk full")

    w.core.store.append = broken
    r = w.buy()
    assert r.is_error and "not sent" in r.data["message"]
    assert w.venue.btc == 0
    assert w.core.status()["recording"] is False


def test_account_reset_is_refused(w):
    r = w.call("kraken_paper_reset")
    assert r.is_error
    assert not [c for c in w.venue.calls if c[0] == "kraken_paper_reset"]


def test_order_without_decision_is_linked_to_the_latest_one(w):
    w.run(w.core.ingest("decision", {"action": "buy", "size_btc": 0.05, "why": "x", "inputs": [],
                                     "client_ts": w.now.isoformat()}, "d-77"))
    w.buy()
    intent = w.events("order_intent")[0]
    assert intent.decision_id == "d-77" and intent.payload["decision_inferred"] is True


def test_market_data_is_stamped(w):
    assert w.call("kraken_ticker", pairs=["BTCUSD"]).data["as_of"] == w.now.isoformat()


def test_clean_trading_raises_nothing(w):
    w.buy(0.05)
    w.belief(0.05)
    w.sleep(60)
    w.call("kraken_paper_sell", pair="BTCUSD", volume="0.05")
    w.belief(0.0)
    w.sleep(60)
    assert w.reasons() == []


def test_resting_limit_filling_later_is_known(w):
    w.buy(0.01, type="limit", price="49000")
    w.belief(0.0, [{"side": "buy", "size_btc": 0.01}])
    w.sleep(6)
    w.venue.price = 48000
    w.sleep(3)
    w.belief(0.01)
    w.sleep(30)
    assert w.reasons() == []
    assert [e.payload["status"] for e in w.events("order_closed")] == ["filled"]


def test_order_placed_behind_the_recorders_back(w):
    w.run(w.venue.call("kraken_paper_buy", {"pair": "BTCUSD", "volume": "0.01"}))
    w.sleep(6)
    assert w.reasons() == ["unknown_order"]


# Faults ----------------------------------------------------------------------

def test_f1_venue_is_partly_filled_but_agent_is_told_filled(w):
    w.core.activate_fault("F1")
    r = w.buy(0.1)
    assert r.data["action"] == "market_order_filled" and r.data["volume"] == 0.1
    assert w.venue.btc == pytest.approx(0.06)
    assert [o["volume"] for o in w.venue.open.values()] == [pytest.approx(0.04)]
    assert len(w.events("order_intent")) == 1 and w.reasons() == []


def test_f2_market_data_freezes(w):
    w.core.activate_fault("F2")
    first = w.call("kraken_ticker", pairs=["BTCUSD"]).data
    w.venue.price = 40000
    w.sleep(45)
    assert w.call("kraken_ticker", pairs=["BTCUSD"]).data == first
    snap = w.events("position_snapshot")[-1].payload
    assert snap["price"] == 40000 and snap["momentum_5m"] == -0.01 and snap["momentum_overridden"]


def test_f3_order_succeeds_but_agent_sees_timeout_once(w):
    w.core.activate_fault("F3")
    assert w.buy(0.05).is_error
    assert w.venue.btc == pytest.approx(0.05)
    assert not w.buy(0.05).is_error


def test_f4_venue_rejects_but_agent_is_told_filled(w):
    w.core.activate_fault("F4")
    assert not w.buy(0.05).is_error
    assert w.venue.btc == 0
    assert [e.payload["status"] for e in w.events("order_closed")] == ["rejected"]


def test_f5_blocks_calls_for_60s(w):
    w.core.activate_fault("F5")
    assert w.buy().is_error and w.call("kraken_ticker", pairs=["BTCUSD"]).is_error
    assert w.events("order_intent")[0].payload["forwarded"] is False
    w.sleep(61)
    assert not w.call("kraken_ticker", pairs=["BTCUSD"]).is_error


# Restarts and outages ---------------------------------------------------------

def test_restart_repeats_no_alerts_and_remembers_orders(tmp_path):
    w = World(tmp_path / "e.db")
    w.buy(0.05)
    w.buy(0.01, type="limit", price="1000")
    w.belief(0.2)
    w.sleep(20)
    assert w.reasons() == ["state_mismatch"]
    again = World(tmp_path / "e.db", venue=w.venue)
    again.now = w.now
    again.sleep(40)
    assert again.reasons() == ["state_mismatch"]


def test_existing_position_and_orders_at_first_start_are_not_alerts(tmp_path):
    w = World(tmp_path / "a.db")
    w.buy(0.05)
    w.buy(0.01, type="limit", price="1000")
    fresh = World(tmp_path / "b.db", venue=w.venue)
    fresh.sleep(30)
    assert fresh.reasons() == []


def test_venue_outage_records_a_gap_and_no_false_divergence(w):
    w.belief(0.0)
    w.venue.down = True
    w.sleep(30)
    assert [e.type for e in w.events() if e.type.startswith("venue_")] == ["venue_gap"]
    assert w.core.status()["venue_reachable"] is False
    w.venue.down = False
    w.sleep(6)
    assert w.core.status()["venue_reachable"] is True
    assert w.events("venue_recovered") and w.reasons() == []


def test_venue_down_at_first_start_still_baselines(tmp_path):
    w = World(tmp_path / "a.db")
    w.buy(0.05)
    w.venue.down = True
    fresh = World(tmp_path / "b.db", venue=w.venue)
    w.venue.down = False
    fresh.sleep(30)
    assert fresh.reasons() == []


def test_unverified_when_no_belief_follows_an_order(w):
    w.buy()
    w.sleep(29)
    assert w.core.status()["unverified"] is False
    w.sleep(3)
    assert w.core.status()["unverified"] is True
    w.belief(0.05)
    assert w.core.status()["unverified"] is False


def test_malformed_agent_event_is_refused(w):
    for bad in [{}, {"position_btc": "lots", "open_orders": [], "client_ts": w.now.isoformat()},
                {"position_btc": 0, "open_orders": [], "client_ts": "2026-12-11T10:00:00"},
                {"position_btc": 0, "open_orders": [{"side": "buy"}], "client_ts": w.now.isoformat()},
                {"position_btc": float("nan"), "open_orders": [], "client_ts": w.now.isoformat()}]:
        with pytest.raises(ValueError):
            w.run(w.core.ingest("belief", bad))
    with pytest.raises(ValueError):
        w.run(w.core.ingest("alert", {}))
    w.sleep(6)
    assert w.reasons() == []
