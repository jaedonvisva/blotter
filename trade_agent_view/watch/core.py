"""The recorder when it only watches: hook lines and the account log go in, the same events and detectors come out."""
from __future__ import annotations

import json
import logging
import math
from dataclasses import replace
from pathlib import Path
from typing import Callable

from ..config import Mandate, Settings
from ..core import RecorderCore, _finite
from ..events import parse_ts, utcnow
from ..store import EventStore
from ..venue import ToolResult
from .hook import ORDER, PRICE, REPORT
from .journal import JournalVenue, UnreadableAccount

log = logging.getLogger("trade_agent_view")
REFUSED = ("validation", "api", "auth", "rate_limit", "config")  # the exchange said no, so nothing happened


class WatchCore(RecorderCore):
    def __init__(self, store: EventStore, venue: JournalVenue, mandate: Mandate, settings: Settings,
                 spool: str | Path, clock: Callable = utcnow, notify: Callable[[str, str], None] = lambda *_: None):
        # A scheduled agent is silent between runs, so "it went quiet" means nothing here. Missed runs replace it.
        super().__init__(store, venue, mandate, replace(settings, quiet_s=math.inf), clock)
        self.spool, self.notify = Path(spool), notify
        self._read_to = self.spool.with_suffix(".offset")
        self.has_agent_beliefs = True  # never infer what the agent believes: it reports it

    def _write(self, source, type, payload, decision_id=None, client_order_id=None):
        event = super()._write(source, type, payload, decision_id, client_order_id)
        if type == "alert":
            self.notify(f"Blotter: {payload['summary']}", payload["detail"])
        elif type == "venue_gap":
            self.notify("Blotter cannot see the account", str(payload.get("error", "")))
        return event

    async def poll_once(self) -> bool:
        self._note_stall()
        market = error = read_at = None
        started = self.clock()
        try:
            # Read the account before the spool: a hook writes its line before the order is sent, so every order
            # seen here has already been announced.
            self.venue.journal.refresh()
            read_at = getattr(self.venue.journal, "read_at", started)
            market = await self._fetch_market()
        except Exception as exc:
            error = exc
        async with self.lock:
            self._drain(read_at)
            return await self._poll(market, error)

    def _drain(self, read_at=None) -> None:
        try:
            offset = int(self._read_to.read_text())
        except (OSError, ValueError):
            offset = 0
        try:
            with self.spool.open("rb") as f:
                f.seek(offset)
                chunk = f.read()
        except OSError:
            return
        for line in chunk.split(b"\n")[:-1]:
            try:
                item = json.loads(line)
                # A report is checked against a reading taken after it, so it waits for one. (A real account is
                # read only every few seconds.) With no reading to be had, it is recorded unchecked instead.
                if read_at and item.get("tool") == REPORT and item.get("event") == "PreToolUse" \
                        and parse_ts(item["at"]) > read_at:
                    break
                self._apply(item)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:  # a bad line must not stop the watching
                log.warning("skipping an unreadable hook line: %s", exc)
            offset += len(line) + 1
            self._read_to.write_text(str(offset))

    def _apply(self, item: dict) -> None:
        event, tool, at = item["event"], item.get("tool"), parse_ts(item["at"]).isoformat()
        run = {"session": item["session"], "at": at}
        if event == "SessionStart":
            self._write("agent", "run_started", run)
        elif event == "SessionEnd":
            self._write("agent", "run_ended", run)
        elif event == "Stop":
            self._write("agent", "agent_message", {**run, "text": item.get("message", "")})
        elif tool == REPORT and event == "PreToolUse":
            self._claim(item["input"], run)
        elif tool in PRICE and event == "PostToolUse":
            self._told(tool, item["input"], ToolResult({"as_of": at}), None, None)
        elif tool in ORDER:
            self._order(item, tool, run)

    def _claim(self, said: dict, run: dict) -> None:
        claim = {key: _finite(said.get(key, 0) if key != "position_btc" else said[key], key)
                 for key in ("position_btc", "open_buy_btc", "open_sell_btc")}
        try:
            # Checked against the account as it was at that moment, not as it is now.
            state = self.venue.journal.state(parse_ts(run["at"]))
            claim.update(
                actual_position_btc=float(state["balances"].get("BTC", {}).get("total", 0)),
                actual_open_buy_btc=sum(o["volume"] for o in state["open_orders"] if o["side"] == "buy"),
                actual_open_sell_btc=sum(o["volume"] for o in state["open_orders"] if o["side"] == "sell"))
        except UnreadableAccount as exc:
            log.warning("cannot check the report: %s", exc)
        self._write("agent", "claim", {**claim, **run})

    def _order(self, item: dict, tool: str, run: dict) -> None:
        use = item["tool_use_id"]
        coid, decision_id = f"hook-{use}", f"d-{use}"
        args = item["input"]
        side = "buy" if tool.endswith("_buy") else "sell" if tool.endswith("_sell") else None
        by_value = False
        if tool.startswith("kraken_order_"):
            if args.get("validate"):  # a dry run: nothing is placed
                return
            if side:
                args, by_value = self._in_btc(args)
                if args is None:
                    return
        volume = float(args.get("volume", 0)) if side else 0.0
        if item["event"] == "PreToolUse":
            if side and args.get("reason"):  # Kraken's order tools ask why; that is the decision
                self._write("agent", "decision", {"action": side, "size_btc": volume, "why": str(args["reason"]),
                                                  "inputs": [], "client_ts": run["at"]}, decision_id)
            self._write("proxy", "order_intent",
                        {"tool": tool, "args": args, "forwarded": True, "observed": True, "decision_inferred": False,
                         "side": side, "volume": volume, "by_value": by_value, **run}, decision_id, coid)
        elif item["event"] == "PostToolUse":
            reply = item.get("response") if isinstance(item.get("response"), dict) else {}
            self._outcome(reply, decision_id, coid)
            self._told(tool, args, ToolResult(reply), decision_id, coid)
        else:
            try:
                error = json.loads(item.get("error", ""))
            except ValueError:
                error = {}
            message = str(error.get("message") or item.get("error", ""))[:500]
            if error.get("error") in REFUSED:
                self._write("venue", "order_closed", {"order_id": None, "status": "rejected", "message": message},
                            decision_id, coid)
            elif side:
                self._write("venue", "order_unconfirmed", {"side": side, "volume": volume, "message": message},
                            decision_id, coid)
            self._told(tool, args, ToolResult({"message": message}, True), decision_id, coid)

    def _in_btc(self, args: dict) -> tuple[dict | None, bool]:
        """A real order's inputs the way the checks read them: a size in BTC, and a price only if it is in dollars.
        None for another coin, which the account reader leaves out too."""
        pair = str(args.get("pair", "")).upper().replace("/", "")
        if not pair.startswith(("BTC", "XBT", "XXBT")):
            return None, False
        args = dict(args)
        by_value = bool(args.get("spend")) or "viqc" in str(args.get("oflags", ""))
        if by_value:  # sized in money, so the BTC is an estimate from the latest price
            price = self._market[1] if self._market else 0
            args["volume"] = str(float(args.get("spend") or args.get("volume") or 0) / price) if price else "0"
        if not pair.endswith(("USD", "USDC", "USDT")):  # limits are in dollars: value it at the dollar price
            args.pop("type", None)
            args["quoted_price"] = args.pop("price", None)
        return args, by_value

    def _outcome(self, reply: dict, decision_id: str, coid: str) -> None:
        """The reply to an order. The account log may have shown the order first, so record only what is new."""
        if reply.get("mode") == "live":  # fills are read from the account
            oid = reply.get("order_id")
            if reply.get("status") == "submitted" and oid and self.known_orders.get(oid) is None \
                    and reply.get("side") in ("buy", "sell"):
                self._write("venue", "order_ack",
                            {"order_id": oid, "side": reply["side"], "volume": float(reply.get("volume") or 0),
                             "price": float(reply.get("price") or 0), "status": "open"}, decision_id, coid)
            return
        if reply.get("action") not in ("market_order_filled", "limit_order_placed"):
            return
        oid, filled = reply["order_id"], reply["action"] == "market_order_filled"
        if self.known_orders.get(oid) is None:
            self._write("venue", "order_ack",
                        {"order_id": oid, "side": reply["side"], "volume": reply["volume"], "price": reply["price"],
                         "status": "filled" if filled else "open"}, decision_id, coid)
        if filled and reply["trade_id"] not in self.seen_trades:
            self._write("venue", "fill", {"order_id": oid, "trade_id": reply["trade_id"], "side": reply["side"],
                                          "qty": reply["volume"], "price": reply["price"], "fee": reply["fee"]},
                        decision_id, coid)
        if filled and oid not in self.closed_orders:
            self._write("venue", "order_closed", {"order_id": oid, "status": "filled", "message": ""},
                        decision_id, coid)
