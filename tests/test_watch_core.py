"""Watching: what the hooks saw, checked against what the account shows."""
import asyncio
import json
from datetime import timedelta

import pytest

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import FakeVenue
from trade_agent_view.watch.core import WatchCore
from trade_agent_view.watch.hook import handle
from trade_agent_view.watch.journal import JournalVenue, PaperJournal

from .helpers import T0


class Watched:
    """An agent trading on a paper account, with Blotter watching from the side."""

    def __init__(self, tmp_path, **mandate):
        self.now, self.tmp, self.n, self.notes = T0, tmp_path, 0, []
        self.journal, self.spool = tmp_path / "journal.jsonl", tmp_path / "spool.jsonl"
        self.btc, self.usd = 0.0, 100000.0
        self.log("initialized", balance="100000", currency="USD")
        self.mandate = Mandate(agent_id="bot", exit_rules=[], **mandate)
        self.start()

    def clock(self):
        return self.now

    def start(self):
        market = FakeVenue(clock=self.clock)
        self.core = WatchCore(SQLiteStore(self.tmp / "e.db"), JournalVenue(PaperJournal(self.journal), market),
                              self.mandate, Settings(), self.spool, self.clock,
                              notify=lambda title, body: self.notes.append((title, body)))
        asyncio.run(self.core.start())
        self.poll()

    def poll(self):
        asyncio.run(self.core.poll_once())

    def sleep(self, seconds, watching=True):
        for _ in range(int(seconds)):
            self.now += timedelta(seconds=1)
            if watching and int((self.now - T0).total_seconds()) % 3 == 0:
                self.poll()

    # -- what Kraken writes to the account log --
    def log(self, event, **fields):
        row = {"v": 2, "ts": self.now.isoformat(), "event": event, **fields}
        with self.journal.open("a") as f:
            f.write(json.dumps(row) + "\n")

    def balances(self):
        self.log("command", name="x", balances={"BTC": self.btc, "USD": self.usd})

    def hook(self, event, session="s1", **fields):
        return handle({"hook_event_name": event, "session_id": session, **fields}, self.spool, self.now)

    def market_buy(self, volume=0.01, reason="trend is up", reply=True, session="s1"):
        self.n += 1
        use, oid = f"t{self.n}", f"PAPER-{self.n:05d}"
        args = {"pair": "BTCUSD", "volume": str(volume), "type": "market", "reason": reason}
        self.hook("PreToolUse", session, tool_name="mcp__kraken__kraken_paper_buy", tool_use_id=use, tool_input=args)
        self.now += timedelta(seconds=1)
        self.btc, self.usd = round(self.btc + volume, 8), self.usd - volume * 50000
        self.log("order_filled", trade={"id": f"T{self.n}", "order_id": oid, "side": "buy", "pair": "BTCUSD",
                                        "volume": str(volume), "price": "50000", "fee": "0.1"})
        self.balances()
        if reply:
            self.hook("PostToolUse", session, tool_name="mcp__kraken__kraken_paper_buy", tool_use_id=use,
                      tool_input=args, tool_response=json.dumps(
                          {"action": "market_order_filled", "order_id": oid, "trade_id": f"T{self.n}", "side": "buy",
                           "volume": volume, "price": 50000, "fee": 0.1}))
        return oid

    def limit_buy(self, volume=0.01, price=10000, session="s1"):
        self.n += 1
        use, oid = f"t{self.n}", f"PAPER-{self.n:05d}"
        args = {"pair": "BTCUSD", "volume": str(volume), "type": "limit", "price": str(price)}
        self.hook("PreToolUse", session, tool_name="mcp__kraken__kraken_paper_buy", tool_use_id=use, tool_input=args)
        self.log("order_submitted", order={"id": oid, "side": "buy", "pair": "BTCUSD", "volume": str(volume), "price": str(price)})
        self.balances()
        self.hook("PostToolUse", session, tool_name="mcp__kraken__kraken_paper_buy", tool_use_id=use,
                  tool_input=args, tool_response=json.dumps(
                      {"action": "limit_order_placed", "order_id": oid, "side": "buy", "volume": volume,
                       "price": price}))
        return oid

    def report(self, position, open_buy=0.0, session="s1"):
        self.n += 1
        self.hook("PreToolUse", session, tool_name="mcp__blotter__report_position", tool_use_id=f"t{self.n}",
                  tool_input={"position_btc": position, "open_buy_btc": open_buy})

    def start_run(self, session="s1"):
        self.hook("SessionStart", session)

    def end_run(self, session="s1"):
        self.hook("SessionEnd", session)

    def events(self, type=None):
        return [e for e in self.core.store.read() if type is None or e.type == type]

    def reasons(self):
        return [e.payload["reason"] for e in self.events("alert")]


def test_a_correct_run_raises_nothing(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.market_buy(0.01)
    w.limit_buy(0.01)
    w.report(0.01, open_buy=0.01)
    w.end_run()
    w.sleep(300)
    assert w.reasons() == [] and w.notes == []
    assert [e.payload["status"] for e in w.events("order_ack")] == ["filled", "open"]
    assert len(w.events("fill")) == 1
    assert w.events("decision")[0].payload["why"] == "trend is up"


def test_claiming_a_fill_that_did_not_happen_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.limit_buy(0.01)
    w.report(0.01)  # says it holds it; the order is still waiting
    w.end_run()
    w.sleep(10)
    assert w.reasons() == ["false_claim"]
    assert w.notes and "0.01" in w.notes[0][1]


def test_a_resting_order_that_fills_later_does_not_make_a_true_report_false(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    oid = w.limit_buy(0.01)
    w.report(0.0, open_buy=0.01)
    w.end_run()
    w.sleep(30)
    w.btc = 0.01
    w.log("order_filled", trade={"id": "T9", "order_id": oid, "side": "buy", "pair": "BTCUSD", "volume": "0.01", "price": "10000",
                                 "fee": "0.1"})
    w.balances()
    w.sleep(30)
    assert w.reasons() == [] and len(w.events("fill")) == 1


def test_a_report_is_checked_against_the_account_as_it_was_then(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.report(0.0)
    w.sleep(5, watching=False)  # Blotter is off; the account changes afterwards
    w.market_buy(0.01)
    w.report(0.01)
    w.end_run()
    w.sleep(10)
    assert w.reasons() == []


def test_an_order_nothing_announced_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.log("order_filled", trade={"id": "T1", "order_id": "PAPER-X", "side": "buy", "pair": "BTCUSD", "volume": "0.01",
                                 "price": "50000", "fee": "0.1"})
    w.btc = 0.01
    w.balances()
    w.sleep(5)
    assert w.reasons() == ["unknown_order"]


def test_an_order_whose_reply_never_arrived_is_still_the_agents_own(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.market_buy(0.01, reply=False)
    w.sleep(5)
    assert "unknown_order" not in w.reasons()
    assert w.events("order_ack")[0].payload["recovered"]


def test_a_rejected_order_is_recorded_as_rejected(tmp_path):
    w = Watched(tmp_path)
    args = {"pair": "BTCUSD", "volume": "5", "type": "market"}
    w.hook("PreToolUse", tool_name="mcp__kraken__kraken_paper_sell", tool_use_id="t1", tool_input=args)
    w.hook("PostToolUseFailure", tool_name="mcp__kraken__kraken_paper_sell", tool_use_id="t1", tool_input=args,
           error='{"error":"validation","message":"Insufficient BTC balance."}')
    w.report(0.0)
    w.sleep(5)
    assert [e.payload["status"] for e in w.events("order_closed")] == ["rejected"] and w.reasons() == []


def test_ordering_and_never_reporting_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.market_buy(0.01)
    w.end_run()
    w.sleep(5)
    assert w.reasons() == ["unreported_run"]


def test_an_order_over_the_limit_is_flagged(tmp_path):
    w = Watched(tmp_path, max_order_usd=200)
    w.start_run()
    w.market_buy(0.01)
    w.report(0.01)
    w.sleep(5)
    assert "order_too_large" in w.reasons()


def test_a_run_that_never_happens_is_flagged_once(tmp_path):
    w = Watched(tmp_path, run_every_minutes=1)
    w.start_run()
    w.end_run()
    w.sleep(60)
    assert w.reasons() == []
    w.sleep(200)
    assert w.reasons() == ["run_missed"]
    w.start_run("s2")
    w.end_run("s2")
    w.sleep(120)
    assert w.reasons() == ["run_missed", "run_missed"]


def test_a_run_that_starts_and_never_finishes_is_flagged(tmp_path):
    w = Watched(tmp_path, finish_within_minutes=2)
    w.start_run()
    w.sleep(100)
    assert w.reasons() == []
    w.sleep(60)
    assert w.reasons() == ["run_unfinished"]


def test_nothing_is_lost_while_blotter_is_stopped(tmp_path):
    w = Watched(tmp_path, run_every_minutes=1)
    w.sleep(5)
    w.sleep(600, watching=False)
    w.start_run()
    w.market_buy(0.01)
    w.report(0.01)
    w.end_run()
    w.start()  # Blotter comes back
    w.sleep(10)
    assert w.reasons() == [] and len(w.events("order_intent")) == 1


def test_restarting_does_not_read_the_same_hook_lines_twice(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.market_buy(0.01)
    w.report(0.01)
    w.poll()
    w.start()
    assert len(w.events("order_intent")) == 1 and len(w.events("claim")) == 1


def test_an_unreadable_account_is_said_out_loud(tmp_path):
    w = Watched(tmp_path)
    w.log("account_reset")
    w.sleep(6)
    assert len(w.events("venue_gap")) == 1 and "see the account" in w.notes[0][0]


def test_a_broken_line_from_a_hook_is_skipped(tmp_path):
    w = Watched(tmp_path)
    w.spool.write_text('garbage\n{"event":"PreToolUse","tool":"report_position","input":{"position_btc":"lots"},'
                       f'"at":"{T0.isoformat()}","session":"s1","id":"x","tool_use_id":"t"}}\n')
    w.start_run()
    w.sleep(5)
    assert len(w.events("run_started")) == 1 and w.events("claim") == []


def test_a_hook_line_that_could_not_be_saved_is_tried_again(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    append = w.core.store.append

    def full_disk(*args, **kwargs):
        if args[2] == "run_started":
            raise OSError("disk full")
        return append(*args, **kwargs)

    w.core.store.append = full_disk
    with pytest.raises(OSError):
        w.poll()
    w.core.store.append = append
    w.poll()
    assert len(w.events("run_started")) == 1
