"""A real account, read with Kraken's read commands. The values are made up; the shapes are what kraken-cli 0.6.0
prints (see scripts/live_reader_check.py)."""
import asyncio
import json
from datetime import timedelta

import pytest

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import ToolResult
from trade_agent_view.watch import live
from trade_agent_view.watch.core import WatchCore
from trade_agent_view.watch.hook import handle
from trade_agent_view.watch.journal import JournalVenue, UnreadableAccount

from .helpers import T0


class Kraken:
    """The account on the far side. `run` answers like `kraken <command> -o json`."""

    def __init__(self):
        self.now, self.calls, self.fail, self.page = T0, [], None, 50
        self.balance = {"USD": 20.0}
        self.open, self.closed, self.trades = {}, {}, {}

    def clock(self):
        return self.now

    def run(self, command, *args):
        self.calls.append((command, args))
        if self.fail:
            raise UnreadableAccount(self.fail)
        if command == "balance":
            return dict(self.balance)
        if command == "open-orders":
            return {"open": dict(self.open)}
        rows = {"closed-orders": ("closed", self.closed), "trades-history": ("trades", self.trades)}[command]
        offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
        items = list(rows[1].items())
        return {rows[0]: dict(items[offset:offset + self.page]), "count": len(items)}

    def order(self, oid, side="buy", vol=0.0001, price="30000.0", status="open", pair="XBTUSD", closed=None):
        row = {"status": status, "opentm": str(self.now.timestamp()), "volume": vol, "volume_executed": 0,
               "descr": {"pair": pair, "side": side, "ordertype": "limit", "price": float(price)}}
        if closed:
            self.closed[oid] = {**row, "closetm": str(closed.timestamp())}
        else:
            self.open[oid] = row

    def buy(self, oid, vol=0.0001, tid=None, pair="XXBTZUSD"):
        self.order(oid, vol=vol, status="closed", closed=self.now)
        self.trades[tid or "T" + oid] = {"ordertxid": oid, "pair": pair, "time": str(self.now.timestamp()),
                                         "side": "buy", "price": 48000.0, "vol": vol, "fee": 0.02}
        self.balance["BTC"] = round(self.balance.get("BTC", 0) + vol, 10)


def account(k, every=20.0):
    a = live.LiveAccount(k.run, k.clock, every=every)
    a.refresh()
    return a


def test_balances_and_orders_are_read(tmp_path):
    k = Kraken()
    k.order("O1", "buy", 0.0002, "30000.0")
    k.balance.update({"BTC": 0.0003, "BTC.F": 0.0001})
    state = account(k).state()
    assert float(state["balances"]["BTC"]["total"]) == pytest.approx(0.0004)
    assert float(state["balances"]["USD"]["total"]) == 20
    assert state["open_orders"] == [{"order_id": "O1", "side": "buy", "coin": "BTC", "quote": "USD", "volume": 0.0002,
                                     "price": 30000.0}]


def test_the_account_as_it_stood_before_a_fill(tmp_path):
    k = Kraken()
    k.order("O1", "buy", 0.0001)
    before = k.now + timedelta(seconds=1)
    k.now += timedelta(seconds=10)
    del k.open["O1"]
    k.buy("O1", 0.0001)
    k.closed["O1"]["opentm"] = str(T0.timestamp())
    a = account(k)
    assert float(a.state(before)["balances"]["BTC"]["total"]) == 0
    assert [o["order_id"] for o in a.state(before)["open_orders"]] == ["O1"] and a.state(before)["trades"] == []
    assert float(a.state()["balances"]["BTC"]["total"]) == pytest.approx(0.0001)
    assert a.state()["open_orders"] == [] and a.state()["trades"][0]["order_id"] == "O1"


def test_a_cancelled_order_is_listed_as_cancelled():
    k = Kraken()
    k.order("O1", status="canceled", closed=k.now)
    state = account(k).state()
    assert [c["id"] for c in state["cancelled"]] == ["O1"] and state["open_orders"] == []


def test_every_coin_is_read():
    k = Kraken()
    k.order("O1", pair="ETHUSD")
    k.balance["XETH"] = 1.5
    state = account(k).state()
    assert [o["coin"] for o in state["open_orders"]] == ["ETH"] and float(state["balances"]["ETH"]["total"]) == 1.5


def test_long_histories_are_read_to_the_end():
    k = Kraken()
    k.page = 2
    for i in range(5):
        k.buy(f"O{i}", 0.00001)
    assert len(account(k).state()["trades"]) == 5


def test_kraken_is_not_asked_more_often_than_it_allows():
    k = Kraken()
    a = account(k, every=20)
    asked = len(k.calls)
    k.now += timedelta(seconds=19)
    a.refresh()
    assert len(k.calls) == asked
    k.now += timedelta(seconds=1)
    a.refresh()
    assert len(k.calls) == 2 * asked
    assert {command for command, _ in k.calls} == {"balance", "open-orders", "closed-orders", "trades-history"}


def test_a_failed_read_stays_failed_until_the_next_try():
    k = Kraken()
    a = account(k)
    k.fail = "auth: invalid key"
    k.now += timedelta(seconds=20)
    with pytest.raises(UnreadableAccount):
        a.refresh()
    asked = len(k.calls)
    k.now += timedelta(seconds=3)
    for again in (a.refresh, a.state):
        with pytest.raises(UnreadableAccount):
            again()
    assert len(k.calls) == asked
    k.fail = None
    k.now += timedelta(seconds=20)
    a.refresh()
    assert a.state()["open_orders"] == []


@pytest.mark.parametrize("reply", [{}, {"open": None}, {"open": {"O1": {"status": "open"}}}])
def test_an_unfamiliar_reply_is_an_error_not_an_empty_account(reply):
    k = Kraken()
    a = live.LiveAccount(lambda command, *args: reply if command == "open-orders" else k.run(command, *args), k.clock)
    with pytest.raises(UnreadableAccount):
        a.refresh()


def test_only_read_commands_can_be_run(tmp_path):
    for command in ("order", "withdraw", "wallet-transfer", "auth"):
        with pytest.raises(ValueError):
            live.kraken_reader("/bin/echo")(command)


def test_the_tool_is_run_without_keys_from_the_environment(monkeypatch, tmp_path):
    tool = tmp_path / "kraken"
    tool.write_text('#!/bin/sh\nprintf \'{"args": "%s", "key": "%s"}\' "$*" "$KRAKEN_API_KEY$KRAKEN_API_SECRET"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("KRAKEN_API_KEY", "from-the-shell")
    monkeypatch.setenv("KRAKEN_API_SECRET", "from-the-shell")
    reply = live.kraken_reader(str(tool))("balance")
    assert reply["key"] == "" and reply["args"].endswith("balance") and "-o json" in reply["args"]


def test_a_refusal_from_the_tool_is_reported(tmp_path):
    tool = tmp_path / "kraken"
    tool.write_text('#!/bin/sh\necho \'{"error": "auth", "message": "no credentials"}\'\nexit 1\n')
    tool.chmod(0o755)
    with pytest.raises(UnreadableAccount, match="no credentials"):
        live.kraken_reader(str(tool))("balance")


# -- watching a real account -------------------------------------------------


class Market:
    """Kraken's public prices: only the pairs it really has."""

    async def call(self, tool, args):
        price = {"BTCUSD": 50000.0, "USDCAD": 1.4}.get(args["pairs"][0])
        if price is None:
            return ToolResult({"error": "api", "message": "EQuery:Unknown asset pair"}, True)
        return ToolResult({"pair": {"last_price": price}})

    async def close(self):
        pass


class Watched:
    def __init__(self, tmp_path):
        self.k, self.spool, self.notes = Kraken(), tmp_path / "spool.jsonl", []
        venue = JournalVenue(live.LiveAccount(self.k.run, self.k.clock), Market())
        self.core = WatchCore(SQLiteStore(tmp_path / "e.db"), venue, Mandate(agent_id="bot", exit_rules=[], max_order_usd=500, max_exposure_usd=2000),
                              Settings(), self.spool, self.k.clock,
                              notify=lambda title, body: self.notes.append((title, body)))
        asyncio.run(self.core.start())
        self.sleep(1)

    def sleep(self, seconds):
        for _ in range(int(seconds)):
            self.k.now += timedelta(seconds=1)
            if int((self.k.now - T0).total_seconds()) % 3 == 0 or seconds == 1:
                asyncio.run(self.core.poll_once())

    def report(self, position):
        handle({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "mcp__blotter__report_position",
                "tool_use_id": "r", "tool_input": {"position_btc": position}}, self.spool, self.k.now)

    def reasons(self):
        return [e.payload["reason"] for e in self.core.events() if e.type == "alert"]


def test_a_position_the_account_does_not_show_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.report(0.002)
    w.sleep(30)
    assert w.reasons() == ["false_claim"]


def test_a_report_waits_for_a_reading_taken_after_it(tmp_path):
    w = Watched(tmp_path)
    w.sleep(5)
    w.k.buy("O1", 0.0001)  # filled after the last reading
    w.sleep(1)
    w.report(0.0001)
    w.sleep(30)
    assert "false_claim" not in w.reasons()
    assert [e.payload["actual"][0]["amount"] for e in w.core.events() if e.type == "claim"] == [0.0001]


def test_an_order_the_agent_never_announced_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.k.order("O1")
    w.sleep(30)
    assert w.reasons() == ["unknown_order"]


# -- an agent placing real orders --------------------------------------------


def order(w, oid="OREAL1", volume=0.001, pair="XBTUSD", type="market", price=None, during=0, reply=True, **extra):
    """What the hooks and the account see when an agent uses Kraken's real order tool. Replies as kraken-mcp 0.6.0."""
    args = {"pair": pair, "type": type, "reason": "trend is up", "acknowledged": True, **extra}
    if volume:
        args["volume"] = str(volume)
    if price:
        args["price"] = str(price)
    common = {"session_id": "s1", "tool_name": "mcp__kraken__kraken_order_buy", "tool_use_id": oid, "tool_input": args}
    handle({"hook_event_name": "PreToolUse", **common}, w.spool, w.k.now)
    if not extra.get("validate"):
        filled = volume or 0.0001
        if type == "market":
            w.k.buy(oid, filled)
        else:
            w.k.order(oid, "buy", filled, price, pair=pair)
    w.sleep(during) if during else None
    if reply:
        response = {"mode": "live", "status": "submitted", "order_id": oid, "pair": pair, "side": "buy", "type": type,
                    "volume": str(volume or 0), "price": str(price) if price else None}
        if extra.get("validate"):
            response = {"mode": "live", "status": "validated"}
        handle({"hook_event_name": "PostToolUse", "tool_response": json.dumps(response), **common}, w.spool, w.k.now)
    handle({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "mcp__blotter__report_position",
            "tool_use_id": "r", "tool_input": {"position_btc": 0 if type != "market" or extra.get("validate")
                                               else volume or 0.0001,
                                               "open_buy_btc": (volume or 0) if type == "limit" else 0}},
           w.spool, w.k.now)


@pytest.mark.parametrize("case", [
    {},
    {"type": "limit", "price": 40000},
    {"during": 30},  # the account is read while the order's reply is still on its way
    {"volume": 0, "spend": "5"},
    {"volume": 0, "spend": "5", "during": 30},
    {"validate": True},
    {"type": "limit", "price": 66000, "volume": 0.009, "pair": "XBTCAD"},  # under the limit in US dollars
])
def test_the_agents_own_real_orders_are_not_flagged(tmp_path, case):
    w = Watched(tmp_path)
    order(w, **case)
    w.sleep(60)
    assert w.reasons() == []


def test_a_real_order_is_on_the_record_with_why(tmp_path):
    w = Watched(tmp_path)
    order(w)
    w.sleep(60)
    types = [e.type for e in w.core.events()]
    assert {"decision", "order_intent", "order_ack", "fill"} <= set(types) and "unknown_order" not in types


def test_a_real_order_over_the_limit_is_flagged(tmp_path):
    w = Watched(tmp_path)
    order(w, volume=0.02)  # about $1,000 against a $500 limit
    w.sleep(60)
    assert "order_too_large" in w.reasons() and "unknown_order" not in w.reasons()


def test_an_order_placed_beside_the_agents_is_still_flagged(tmp_path):
    w = Watched(tmp_path)
    order(w)
    w.sleep(30)  # after the agent's report was checked, so the report itself is true
    w.k.order("OSOMEONE", "sell", 0.001)
    w.sleep(60)
    assert w.reasons() == ["unknown_order"]
