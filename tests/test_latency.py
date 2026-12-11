"""Orders must not wait on things they don't need: slow market data, a poll in progress."""
import asyncio
import time

import pytest

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.core import RecorderCore
from trade_agent_view.events import utcnow
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import FakeVenue

MARKET = {"kraken_ticker": 0.3, "kraken_ohlc": 0.3}
FAST_ACCOUNT = {"kraken_paper_orders": 0.01, "kraken_paper_history": 0.01, "kraken_paper_balance": 0.01}


class SlowVenue(FakeVenue):
    def __init__(self, delays):
        super().__init__(clock=utcnow)
        self.delays = delays

    async def call(self, tool, args):
        await asyncio.sleep(self.delays.get(tool, 0))
        return await super().call(tool, args)


def make(tmp_path, **delays):
    return RecorderCore(SQLiteStore(tmp_path / "e.db"), SlowVenue({**MARKET, **FAST_ACCOUNT, **delays}),
                        Mandate(), Settings())


async def timed(coro):
    start = time.monotonic()
    result = await coro
    return result, time.monotonic() - start


def buy(core, volume=0.01):
    return core.tool_call("btc-momentum-01", "kraken_paper_buy", {"pair": "BTCUSD", "volume": str(volume)})


def read(core):
    return core.tool_call("btc-momentum-01", "kraken_ticker", {"pairs": ["BTCUSD"]})


def test_order_does_not_wait_for_market_data(tmp_path):
    async def go():
        core = make(tmp_path, kraken_paper_buy=0.02)
        await core.start()
        await core.poll_once()
        return await timed(buy(core))

    result, took = asyncio.run(go())
    assert not result.is_error and took < 0.25, took


def test_order_is_not_blocked_by_a_poll_in_progress(tmp_path):
    async def go():
        core = make(tmp_path)
        await core.start()
        await core.poll_once()
        poll = asyncio.create_task(core.poll_once())  # spends 0.6s fetching market data
        await asyncio.sleep(0.05)
        result, took = await timed(buy(core))
        await poll
        return result, took

    result, took = asyncio.run(go())
    assert not result.is_error and took < 0.25, took


def test_market_data_read_is_not_blocked_by_an_order_in_flight(tmp_path):
    async def go():
        core = make(tmp_path, kraken_paper_buy=0.4)
        await core.start()
        await core.poll_once()
        order = asyncio.create_task(buy(core))
        await asyncio.sleep(0.05)
        _, took = await timed(core.tool_call("btc-momentum-01", "kraken_paper_balance", {}))
        await order
        return took

    assert asyncio.run(go()) < 0.2


def test_rapid_back_to_back_orders_are_still_checked_against_the_cap(tmp_path):
    async def go():
        core = make(tmp_path)
        await core.start()
        await core.poll_once()
        for _ in range(3):  # 3 x $4,500 against a $10,000 cap, with no pause
            await buy(core, 0.09)
        return [e.payload["reason"] for e in core.store.read() if e.type == "alert"]

    assert "order_over_cap" in asyncio.run(go())


def test_snapshot_after_an_order_has_no_momentum_and_the_next_poll_restores_it(tmp_path):
    async def go():
        core = make(tmp_path)
        await core.start()
        await core.poll_once()
        await buy(core)
        await core.poll_once()
        return [e.payload for e in core.store.read() if e.type == "position_snapshot"]

    first, after_order, regular = asyncio.run(go())
    assert first["momentum_5m"] is not None and regular["momentum_5m"] is not None
    assert after_order["momentum_5m"] is None and after_order["position_btc"] == 0.01
    assert after_order["price"] == first["price"]
