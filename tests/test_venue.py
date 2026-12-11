import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from trade_agent_view.venue import ALLOWED_TOOLS, ORDER_TOOLS, FakeVenue

REC = json.loads((Path(__file__).parent / "fixtures/kraken_recorded.json").read_text())
NOW = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


def fake(**kw):
    return FakeVenue(clock=lambda: NOW, **kw)


def call(v, tool, **args):
    return asyncio.run(v.call(tool, args))


def recorded(label):
    r = REC[label]["result"]
    return r.get("structuredContent") or json.loads(r["content"][0]["text"])


def test_responses_have_the_same_keys_as_real_kraken():
    v = fake()
    market = call(v, "kraken_paper_buy", pair="BTCUSD", volume="0.01")
    limit = call(v, "kraken_paper_buy", pair="BTCUSD", volume="0.005", type="limit", price="1000")
    for label, got in [
        ("market_buy", market), ("limit_buy", limit),
        ("orders", call(v, "kraken_paper_orders")),
        ("history", call(v, "kraken_paper_history")),
        ("balance", call(v, "kraken_paper_balance")),
    ]:
        want = recorded(label)
        assert not got.is_error
        assert set(got.data) == set(want), label
    orders = call(v, "kraken_paper_orders").data
    assert set(orders["open_orders"][0]) == set(recorded("orders")["open_orders"][0])
    trades = call(v, "kraken_paper_history").data["trades"]
    assert set(trades[0]) == set(recorded("history")["trades"][0])
    assert set(call(v, "kraken_ticker", pairs=["BTCUSD"]).data["XXBTZUSD"]) >= {"last_price"}
    assert set(call(v, "kraken_ohlc", pair="BTCUSD", interval=1).data) == set(recorded("ohlc"))


def test_rejection_matches_real_shape():
    r = call(fake(), "kraken_paper_buy", pair="BTCUSD", volume="1000")
    assert r.is_error and set(r.data) == set(recorded("reject_funds"))
    assert call(fake(), "kraken_paper_sell", pair="BTCUSD", volume="1").is_error


def test_resting_limit_fills_once_price_crosses():
    v = fake(price=50000.0)
    oid = call(v, "kraken_paper_buy", pair="BTCUSD", volume="0.01", type="limit", price="49000").data["order_id"]
    assert call(v, "kraken_paper_orders").data["count"] == 1
    v.price = 48000.0
    assert call(v, "kraken_paper_orders").data["count"] == 0
    trade = call(v, "kraken_paper_history").data["trades"][-1]
    assert (trade["order_id"], trade["price"]) == (oid, 49000.0)
    assert float(call(v, "kraken_paper_balance").data["balances"]["BTC"]["total"]) == pytest.approx(0.01)


def test_cancel_moves_order_to_cancelled_history():
    v = fake()
    oid = call(v, "kraken_paper_buy", pair="BTCUSD", volume="0.01", type="limit", price="1000").data["order_id"]
    assert not call(v, "kraken_paper_cancel", order_id=oid).is_error
    assert [c["id"] for c in call(v, "kraken_paper_history").data["cancelled"]] == [oid]


def test_down_venue_raises():
    v = fake()
    v.down = True
    with pytest.raises(ConnectionError):
        call(v, "kraken_paper_orders")


def test_account_wiping_tools_are_not_allowed():
    assert not {"kraken_paper_init", "kraken_paper_reset", "kraken_lab_new"} & ALLOWED_TOOLS
    assert ORDER_TOOLS <= ALLOWED_TOOLS
