"""The recorder when it only watches: hook lines and the account log go in, the same events and detectors come out."""
from __future__ import annotations

import json
import logging
import math
from dataclasses import replace
from pathlib import Path
from typing import Callable

from ..coins import coin as coin_name, split_pair
from ..config import Mandate, Settings
from ..core import RecorderCore, _finite
from ..detectors import _number
from ..events import parse_ts, utcnow
from ..store import EventStore
from ..venue import ToolResult
from .hook import ORDER, PRICE, REPORT
from .journal import JournalVenue, UnreadableAccount
from .prices import Prices

log = logging.getLogger("trade_agent_view")
REFUSED = ("validation", "api", "auth", "rate_limit", "config")  # the exchange said no, so nothing happened


class WatchCore(RecorderCore):
    group_by_cause = True

    def __init__(self, store: EventStore, venue: JournalVenue, mandate: Mandate, settings: Settings,
                 spool: str | Path, clock: Callable = utcnow, notify: Callable[[str, str], None] = lambda *_: None):
        # A scheduled agent is silent between runs, so "it went quiet" means nothing here. Missed runs replace it.
        super().__init__(store, venue, mandate, replace(settings, quiet_s=math.inf), clock)
        self.spool, self.notify = Path(spool), notify
        self._read_to = self.spool.with_suffix(".offset")
        self.has_agent_beliefs = True  # never infer what the agent believes: it reports it
        self.currency = mandate.currency
        self.prices = Prices(venue, clock, mandate.currency, settings.price_read_s)
        self.cash = {coin_name(code) for code in settings.cash_assets} | {mandate.currency}
        self._lines: list[bytes] = []  # hook lines read but not yet recorded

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
        except Exception as exc:
            error = exc
        self._lines = self._unread()
        if error is None:
            try:
                market = await self._fetch_market()
            except Exception as exc:
                error = exc
        async with self.lock:
            self._drain(read_at)
            return await self._poll(market, error)

    def _offset(self) -> int:
        try:
            return int(self._read_to.read_text())
        except (OSError, ValueError):
            return 0

    def _unread(self) -> list[bytes]:
        try:
            with self.spool.open("rb") as f:
                f.seek(self._offset())
                return f.read().split(b"\n")[:-1]
        except OSError:
            return []

    async def _fetch_market(self) -> tuple:
        """Price every coin that is about to matter: on the account, or named by an order not yet recorded."""
        state = self.venue.journal.state()
        wanted = {name for name, amount in self._coins(state["balances"]).items() if amount}
        wanted |= {o["coin"] for o in state["open_orders"]} | {t["coin"] for t in state["trades"]}
        for line in self._lines:
            try:
                wanted |= set(split_pair(json.loads(line)["input"]["pair"]))
            except (ValueError, KeyError, TypeError):
                continue
        for name in sorted(wanted):
            await self.prices.get(name)
        return self.clock(), 0.0, []

    def _drain(self, read_at=None) -> None:
        offset = self._offset()
        for line in self._lines:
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
        self._lines = []

    # -- the account, coin by coin ----------------------------------------------

    def _coins(self, balances: dict) -> dict[str, float]:
        """Everything on the account that is not cash."""
        return {name: float(v.get("total", 0)) for name, v in balances.items() if name not in self.cash}

    def _held(self, balances: dict):
        return ({name: amount for name, amount in self._coins(balances).items() if abs(amount) > 1e-10},
                {name: float(v.get("total", 0)) for name, v in balances.items() if name in self.cash})

    def _snapshot(self, orders, holdings, cash, price, candles, fresh) -> dict:
        open_orders = [{"order_id": o["order_id"], "side": o["side"], "coin": o["coin"], "quote": o["quote"],
                        "size": o["volume"], "price": o["price"]} for o in orders]
        coins = {*holdings, *(o["coin"] for o in open_orders)}
        prices = {name: self.prices.known[name] for name in coins if self.prices.known.get(name) is not None}
        buying = sum(o["size"] * prices.get(o["coin"], 0) for o in open_orders if o["side"] == "buy")
        return {"holdings": holdings, "prices": prices, "unpriced": sorted(coins - set(prices)), "cash": cash,
                "currency": self.currency, "open_orders": open_orders,
                "value": sum(amount * prices.get(name, 0) for name, amount in holdings.items()) + buying}

    def _unknown(self, order_id: str, seen: dict):
        self._write("venue", "unknown_order",
                    {"order_id": order_id, "side": seen["side"], "coin": seen["coin"], "size": seen["volume"]})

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
            self._write("proxy", "agent_told", {"tool": tool, "is_error": False, "as_of": at})
        elif tool in ORDER:
            self._order(item, tool, run)

    def _claim(self, said: dict, run: dict) -> None:
        rows = said.get("holdings")
        if rows is None:  # the Bitcoin-only form of the report
            rows = [{"coin": "BTC", "amount": said["position_btc"], "open_buy": said.get("open_buy_btc", 0),
                     "open_sell": said.get("open_sell_btc", 0)}]
        claimed = {}
        for row in rows:
            name = coin_name(row["coin"])
            if name not in self.cash:
                claimed[name] = {"coin": name, "amount": _finite(row["amount"], "amount"),
                                 "open_buy": _finite(row.get("open_buy", 0), "open_buy"),
                                 "open_sell": _finite(row.get("open_sell", 0), "open_sell")}
        claim = {"holdings": list(claimed.values())}
        try:
            # Checked against the account as it was at that moment, not as it is now.
            state = self.venue.journal.state(parse_ts(run["at"]))
            claim["actual"] = self._actual(state, claimed)
        except UnreadableAccount as exc:
            log.warning("cannot check the report: %s", exc)
        self._write("agent", "claim", {**claim, **run})

    def _actual(self, state: dict, claimed: dict) -> list[dict]:
        held = self._coins(state["balances"])
        rows = []
        for name in sorted({*held, *(o["coin"] for o in state["open_orders"])} - self.cash):
            waiting = {side: round(sum(o["volume"] for o in state["open_orders"]
                                       if o["coin"] == name and o["side"] == side), 10) for side in ("buy", "sell")}
            amount, price = held.get(name, 0.0), self.prices.known.get(name)
            crumbs = price is not None and abs(amount) * price < self.settings.ignore_below
            if name not in claimed and crumbs and not any(waiting.values()):
                continue
            rows.append({"coin": name, "amount": amount, "open_buy": waiting["buy"], "open_sell": waiting["sell"]})
        return rows

    def _order(self, item: dict, tool: str, run: dict) -> None:
        use = item["tool_use_id"]
        coid, decision_id = f"hook-{use}", f"d-{use}"
        args = item["input"]
        if tool.startswith("kraken_order_") and args.get("validate"):  # a dry run: nothing is placed
            return
        side = "buy" if tool.endswith("_buy") else "sell" if tool.endswith("_sell") else None
        size = self._size(args) if side else {}
        volume = size.get("volume", 0.0)
        if item["event"] == "PreToolUse":
            if side and args.get("reason"):  # Kraken's order tools ask why; that is the decision
                self._write("agent", "decision",
                            {"action": side, "size_btc": volume, "coin": size.get("coin"), "why": str(args["reason"]),
                             "inputs": [], "client_ts": run["at"]}, decision_id)
            self._write("proxy", "order_intent",
                        {"tool": tool, "args": args, "forwarded": True, "observed": True, "decision_inferred": False,
                         "side": side, **size, **run}, decision_id, coid)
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
                self._write("venue", "order_unconfirmed",
                            {"side": side, "volume": volume, "coin": size["coin"], "message": message},
                            decision_id, coid)
            self._told(tool, args, ToolResult({"message": message}, True), decision_id, coid)

    def _size(self, args: dict) -> dict:
        """What an order asks for: the coin, how much, and its worth in your currency (None if unpriceable)."""
        try:
            name, quote = split_pair(args["pair"])
        except (ValueError, KeyError):
            name, quote = str(args.get("pair", "?")), self.currency
        unit, rate = self.prices.known.get(name), self.prices.known.get(quote)
        by_value = bool(args.get("spend")) or "viqc" in str(args.get("oflags", ""))
        if by_value:  # sized in money, so the amount of coin is an estimate
            spend = float(args.get("spend") or args.get("volume") or 0)
            notional = spend * rate if rate is not None else None
            volume = notional / unit if notional is not None and unit else 0.0
        else:
            volume = float(args.get("volume", 0))
            if args.get("type") == "limit" and args.get("price") and rate is not None:
                notional = volume * _number(args["price"], unit or 0) * rate
            else:
                notional = volume * unit if unit is not None else None
        return {"coin": name, "quote": quote, "volume": volume, "notional": notional, "by_value": by_value}

    def _outcome(self, reply: dict, decision_id: str, coid: str) -> None:
        """The reply to an order. The account log may have shown the order first, so record only what is new."""
        sent = self.engine.ledgers.intents.get(coid)
        traded = {k: sent.payload[k] for k in ("coin", "quote") if k in sent.payload} if sent else {}
        if reply.get("mode") == "live":  # fills are read from the account
            oid = reply.get("order_id")
            if reply.get("status") == "submitted" and oid and self.known_orders.get(oid) is None \
                    and reply.get("side") in ("buy", "sell"):
                self._write("venue", "order_ack",
                            {"order_id": oid, "side": reply["side"], **traded,
                             "volume": sent.payload["volume"] if sent else float(reply.get("volume") or 0),
                             "price": float(reply.get("price") or 0), "status": "open"}, decision_id, coid)
            return
        if reply.get("action") not in ("market_order_filled", "limit_order_placed"):
            return
        oid, filled = reply["order_id"], reply["action"] == "market_order_filled"
        if self.known_orders.get(oid) is None:
            self._write("venue", "order_ack",
                        {"order_id": oid, "side": reply["side"], "volume": reply["volume"], "price": reply["price"],
                         "status": "filled" if filled else "open", **traded}, decision_id, coid)
        if filled and reply["trade_id"] not in self.seen_trades:
            self._write("venue", "fill", {"order_id": oid, "trade_id": reply["trade_id"], "side": reply["side"],
                                          "qty": reply["volume"], "price": reply["price"], "fee": reply["fee"],
                                          **traded},
                        decision_id, coid)
        if filled and oid not in self.closed_orders:
            self._write("venue", "order_closed", {"order_id": oid, "status": "filled", "message": ""},
                        decision_id, coid)
