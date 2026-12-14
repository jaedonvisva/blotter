"""The recorder: everything that writes to the log goes through here, one operation at a time."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import uuid
from datetime import datetime, timedelta
from typing import Callable

from .config import Mandate, Settings
from .detectors import Engine
from .events import Event, parse_ts, utcnow
from .faults import FaultInjector
from .incidents import Incident, build_incidents
from .store import EventStore
from .venue import ALLOWED_TOOLS, MARKET_TOOLS, ORDER_TOOLS, PRICE_TOOLS, ToolResult, Venue

log = logging.getLogger("trade_agent_view")
AGENT_EVENTS = {"decision", "belief", "heartbeat", "market_snapshot"}


def _error(kind: str, message: str) -> ToolResult:
    return ToolResult({"error": kind, "message": message}, True)


def _finite(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number, got {value!r}")
    return float(value)


def validate_agent_event(type: str, payload: dict) -> None:
    """Refuse anything the detectors could choke on."""
    if type not in AGENT_EVENTS:
        raise ValueError(f"agents may only send {sorted(AGENT_EVENTS)}, not {type!r}")
    try:
        if type == "belief":
            _finite(payload["position_btc"], "position_btc")
            for order in payload["open_orders"]:
                if order["side"] not in ("buy", "sell"):
                    raise ValueError("open order side must be buy or sell")
                _finite(order["size_btc"], "size_btc")
            parse_ts(payload["client_ts"])
        elif type == "decision":
            parse_ts(payload["client_ts"])
            payload["action"]
            _finite(payload.get("size_btc", 0), "size_btc")
            for item in payload["inputs"]:
                item["feed"]
                parse_ts(item["as_of"])
            for key in ("model", "model_version"):
                if key in payload and not (isinstance(payload[key], str) and len(payload[key]) <= 200):
                    raise ValueError(f"{key} must be text of at most 200 characters")
            for key in ("prompt_hash", "response_hash"):
                if key in payload and not (isinstance(payload[key], str) and re.fullmatch(r"[0-9a-f]{64}", payload[key])):
                    raise ValueError(f"{key} must be a SHA-256 hash in lowercase hex")
    except (KeyError, TypeError) as exc:
        raise ValueError(f"malformed {type}: missing or wrong field {exc}") from exc


def momentum_from(candles: list[dict], price: float, now: datetime) -> float | None:
    """Fractional change between now and five minutes ago."""
    cutoff = now.timestamp() - 300
    older = [c for c in candles if c["time"] <= cutoff]
    return price / float(older[-1]["open"]) - 1 if older else None


class RecorderCore:
    def __init__(self, store: EventStore, venue: Venue, mandate: Mandate, settings: Settings,
                 clock: Callable[[], datetime] = utcnow):
        self.store, self.venue, self.mandate, self.settings, self.clock = store, venue, mandate, settings, clock
        self.engine = Engine(mandate, settings)
        self.faults = FaultInjector(clock)
        self._lock: asyncio.Lock | None = None
        self._lock_loop = None
        self.known_orders: dict[str, str | None] = {}  # venue order id -> client_order_id
        self.seen_trades: set[str] = set()
        self.closed_orders: set[str] = set()
        self.unconfirmed: dict[str, Event] = {}  # orders sent whose reply never came, by client_order_id
        self.latest_decision: str | None = None
        self.unverified_since: datetime | None = None
        # What the replies we passed back have told the agent. It stands in for beliefs an agent never sends.
        self.has_agent_beliefs = False
        self.told_btc: float | None = None
        self.told_open: dict[str, dict] = {}
        self.needs_baseline = True
        self.in_gap = False
        self.recording = True
        self.last_poll: datetime | None = None
        self._last_tick: datetime | None = None
        self._market: tuple[datetime, float, list[dict]] | None = None  # when, price, candles
        self._chain: tuple[datetime, tuple[bool, int | None]] | None = None
        self._cache: list[Event] = []  # the log as pages see it; the log is append-only, so it only ever grows
        self._cache_lock = threading.Lock()  # pages run in worker threads, the recorder in the event loop
        self._incidents: tuple[int, list[Incident]] | None = None

    @property
    def lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
        return self._lock

    # -- reading, for the pages ------------------------------------------------

    def events(self) -> list[Event]:
        """The whole log, reading only the rows added since the last call. A copy: callers may not change the cache."""
        with self._cache_lock:
            self._cache.extend(self.store.read(self._cache[-1].seq if self._cache else 0))
            return list(self._cache)

    def log_id(self) -> str | None:
        """Names this particular log, so a client can tell it from another one at the same address."""
        events = self._cache or self.events()
        return events[0].event_id if events else None

    group_by_cause = False  # scripted scenarios tell one story across several orders, so group those by time

    def incidents(self) -> list[Incident]:
        """Incidents are a pure function of the log, so they are rebuilt only when the log has grown."""
        events = self.events()
        last = events[-1].seq if events else 0
        with self._cache_lock:
            if self._incidents is None or self._incidents[0] != last:
                self._incidents = (last, build_incidents(events, self.mandate, self.settings,
                                                         self.group_by_cause))
            return list(self._incidents[1])

    # -- writing ---------------------------------------------------------------

    def _write(self, source, type, payload, decision_id=None, client_order_id=None) -> Event:
        try:
            event = self.store.append(self.mandate.agent_id, source, type, payload, ts=self.clock(),
                                      decision_id=decision_id, client_order_id=client_order_id)
        except Exception:
            self.recording = False
            raise
        self.recording = True
        self._track(event)
        for alert in self.engine.process(event):
            self._write("system", "alert", alert, decision_id, client_order_id)
            log.warning("ALERT %s %s: %s", alert["detector"], alert["reason"], alert["detail"])
        return event

    def _track(self, e: Event):
        """Bookkeeping that must be rebuilt from the log after a restart."""
        p = e.payload
        if e.type == "recorder_started" and "baseline_orders" in p:
            self.known_orders.update(dict.fromkeys(p["baseline_orders"]))
            self.seen_trades.update(p["baseline_trades"])
            self.closed_orders.update(p["baseline_closed"])
            self.needs_baseline = False
        elif e.type == "order_unconfirmed":
            self.unconfirmed[e.client_order_id] = e
        elif e.type in ("order_ack", "unknown_order"):
            self.known_orders[p["order_id"]] = e.client_order_id
            self.unconfirmed.pop(e.client_order_id, None)
        elif e.type == "fill":
            self.seen_trades.add(p["trade_id"])
        elif e.type == "order_closed":
            if p.get("order_id"):
                self.closed_orders.add(p["order_id"])
            else:  # refused: nothing on the account will ever belong to it
                self.unconfirmed.pop(e.client_order_id, None)
        elif e.type == "claim":
            self.unverified_since = None
        elif e.type == "decision":
            self.latest_decision = e.decision_id
        elif e.type == "belief" and e.source == "agent":  # a belief inferred from replies verifies nothing about its mind
            self.unverified_since = None
            self.has_agent_beliefs = True
        elif e.type == "order_intent" and p["forwarded"]:
            if p.get("observed") and p.get("side"):  # announced by a hook; the account may show it before the reply
                self.unconfirmed[e.client_order_id] = e
            if self.unverified_since is None:
                self.unverified_since = e.ts
            if self.told_btc is None:  # where the account stood before the agent's first order
                snap = self.engine.ledgers.snapshot
                self.told_btc = snap.payload.get("position_btc", 0.0) if snap else 0.0
        elif e.type == "agent_told":
            self._learn(p)

    def _learn(self, told: dict) -> None:
        order = told.get("order")
        if order and self.told_btc is not None:
            if order["status"] == "filled":
                signed = order["volume"] if order["side"] == "buy" else -order["volume"]
                self.told_btc = round(self.told_btc + signed, 8)
            else:
                self.told_open[order["order_id"]] = {"side": order["side"], "size_btc": order["volume"]}
        if "position_btc" in told:
            self.told_btc = told["position_btc"]
        if "open_orders" in told:
            self.told_open = {o["order_id"]: {"side": o["side"], "size_btc": o["size_btc"]} for o in told["open_orders"]}
        if told.get("cancelled_all"):
            self.told_open = {}
        elif told.get("cancelled"):
            self.told_open.pop(told["cancelled"], None)

    def _told(self, tool: str, args: dict, result: ToolResult, decision_id, coid) -> None:
        """Record what went back to the agent. An agent that sends no beliefs of its own is then held to this."""
        d = result.data if isinstance(result.data, dict) else {}
        told: dict = {"tool": tool, "is_error": result.is_error}
        if result.is_error:
            told["error"] = str(d.get("message") or d.get("error") or "")[:500]
        elif tool in MARKET_TOOLS:
            pairs = args.get("pairs") or [args.get("pair")]
            if tool in PRICE_TOOLS and any(p is None or "BTC" in str(p).upper() or "XBT" in str(p).upper()
                                           for p in pairs):
                told["as_of"] = d.get("as_of")
        elif d.get("action") in ("market_order_filled", "limit_order_placed"):
            told["order"] = {"order_id": d["order_id"], "side": d["side"], "volume": d["volume"], "price": d["price"],
                             "status": "filled" if d["action"] == "market_order_filled" else "open"}
        elif tool == "kraken_paper_balance":
            told["position_btc"] = float(d.get("balances", {}).get("BTC", {}).get("total", 0))
        elif tool == "kraken_paper_orders":
            told["open_orders"] = [{"order_id": o["order_id"], "side": o["side"], "size_btc": o["volume"]}
                                   for o in d.get("open_orders", [])]
        elif tool == "kraken_paper_cancel":
            told["cancelled"] = args.get("order_id")
        elif tool == "kraken_paper_cancel_all":
            told["cancelled_all"] = True
        try:
            self._write("proxy", "agent_told", told, decision_id, coid)
            changed = {"order", "position_btc", "open_orders", "cancelled", "cancelled_all"} & set(told)
            if changed and not self.has_agent_beliefs and self.told_btc is not None:
                self._write("proxy", "belief", {"position_btc": self.told_btc, "inferred": True,
                                                "open_orders": list(self.told_open.values()),
                                                "client_ts": self.clock().isoformat()}, decision_id, coid)
        except Exception as exc:  # the exchange has already acted: report it, and let the agent have its answer
            log.error("could not record the reply to %s: %s", tool, exc)

    # -- lifecycle -------------------------------------------------------------

    async def start(self):
        async with self.lock:
            history = self.store.read()
            for e in history:  # rebuild detector state; the alerts are already in the log
                self._track(e)
                self.engine.process(e)
            payload = {"previous_event_ts": history[-1].ts.isoformat() if history else None}
            if self.needs_baseline:
                try:
                    payload.update(await self._baseline())
                except ConnectionError as exc:
                    log.warning("venue unreachable at startup: %s", exc)
            self._write("system", "recorder_started", payload)
            self._write("system", "mandate_set", self.mandate.to_json())

    async def _read(self, tool: str, args: dict | None = None) -> dict:
        result = await self.venue.call(tool, args or {})
        if result.is_error:
            raise ConnectionError(f"{tool}: {result.data.get('message', result.data)}")
        return result.data

    async def _baseline(self) -> dict:
        """Whatever is already on the account when we first look is not the agent's doing."""
        orders = await self._read("kraken_paper_orders")
        history = await self._read("kraken_paper_history")
        cancelled = [c["id"] for c in history["cancelled"]]
        filled = [t["order_id"] for t in history["trades"]]
        return {"baseline_orders": [o["order_id"] for o in orders["open_orders"]] + filled + cancelled,
                "baseline_trades": [t["id"] for t in history["trades"]],
                "baseline_closed": filled + cancelled}

    # -- polling ---------------------------------------------------------------

    async def poll_once(self) -> bool:
        """Slow market-data fetches happen before taking the lock, so an order never waits behind them."""
        self._note_stall()
        market, error = None, None
        try:
            market = await self._fetch_market()
        except Exception as exc:
            error = exc
        async with self.lock:
            return await self._poll(market, error)

    def _note_stall(self):
        """If the machine slept or the process froze, nothing was watching. Say so, and start fresh."""
        now = self.clock()
        last, self._last_tick = self._last_tick, now
        if last is not None and (now - last).total_seconds() > self.settings.stall_s:
            self._write("system", "recorder_stalled", {"from": last.isoformat(), "to": now.isoformat(),
                                                       "seconds": (now - last).total_seconds()})

    def _held(self, balances: dict):
        return (float(balances.get("BTC", {}).get("total", 0)), float(balances.get("USD", {}).get("total", 0)))

    async def _fetch_market(self) -> tuple[datetime, float, list[dict]]:
        ticker = await self._read("kraken_ticker", {"pairs": ["BTCUSD"]})
        candles = (await self._read("kraken_ohlc", {"pair": "BTCUSD", "interval": 1}))["candles"]
        price = float(next(v for v in ticker.values() if isinstance(v, dict))["last_price"])
        self._market = (self.clock(), price, candles)
        return self._market

    async def _poll(self, market, error: Exception | None = None, fresh: bool = True) -> bool:
        """Read the account and record a snapshot. With fresh=False (right after an order) the last market
        data is reused and no momentum is recorded, so an order pays only for the quick account reads."""
        try:
            if error:
                raise error
            if self.needs_baseline:
                self._write("system", "recorder_started", {**await self._baseline(), "previous_event_ts": None})
            orders = (await self._read("kraken_paper_orders"))["open_orders"]
            history = await self._read("kraken_paper_history")
            balances = (await self._read("kraken_paper_balance"))["balances"]
            _, price, candles = market or self._market or await self._fetch_market()
            position, cash = self._held(balances)
        except Exception as exc:  # anything that stops us seeing the venue is a gap, and gaps get recorded
            if not self.in_gap:
                self.in_gap = True
                self._write("system", "venue_gap", {"error": str(exc)})
            return False
        if self.in_gap:
            self.in_gap = False
            self._write("system", "venue_recovered", {})

        for o in orders:
            if o["order_id"] not in self.known_orders and not self._recover(o["order_id"], o, "open"):
                self._unknown(o["order_id"], o)
        still_open = {o["order_id"] for o in orders}
        for t in history["trades"]:
            oid = t["order_id"]
            if t["id"] not in self.seen_trades:
                if oid not in self.known_orders and not self._recover(oid, t, "filled"):
                    self._unknown(oid, t)
                self._write("venue", "fill", {"order_id": oid, "trade_id": t["id"], "side": t["side"],
                                              "qty": t["volume"], "price": t["price"], "fee": t["fee"],
                                              **{key: t[key] for key in ("coin", "quote") if key in t}},
                            client_order_id=self.known_orders.get(oid))
            coid = self.known_orders.get(oid)
            # Checked for old trades too: an order can fill between listing orders and listing trades.
            if oid not in still_open and oid not in self.closed_orders:
                self._write("venue", "order_closed", {"order_id": oid, "status": "filled", "message": ""},
                            client_order_id=coid)
        for c in history["cancelled"]:
            if c["id"] not in self.closed_orders:
                if c["id"] not in self.known_orders and not self._recover(c["id"], c, "open"):
                    self._unknown(c["id"], c)
                self._write("venue", "order_closed", {"order_id": c["id"], "status": "cancelled", "message": ""},
                            client_order_id=self.known_orders.get(c["id"]))

        self._write("venue", "position_snapshot",
                    self._snapshot(orders, position, cash, price, candles, fresh))
        self.last_poll = self.clock()
        return True

    def _snapshot(self, orders, position, cash, price, candles, fresh) -> dict:
        open_orders = [{"order_id": o["order_id"], "side": o["side"], "size_btc": o["volume"],
                        "price": o["price"]} for o in orders]
        buying = sum(o["size_btc"] for o in open_orders if o["side"] == "buy")
        override = self.faults.momentum_override()
        return {"position_btc": position, "price": price, "cash_usd": cash,
                "exposure_usd": (position + buying) * price, "open_orders": open_orders,
                "momentum_5m": override if override is not None
                else momentum_from(candles, price, self.clock()) if fresh else None,
                "momentum_overridden": override is not None}

    def _recover(self, order_id: str, seen: dict, status: str) -> bool:
        """An order that turns up matching one we sent but never heard back about is ours, not a stranger's."""
        for coid, sent in list(self.unconfirmed.items()):
            if (self.clock() - sent.ts).total_seconds() > self.settings.duplicate_window_s * 2:
                continue
            # An order sized in money has no exact BTC size to compare.
            sized = sent.payload.get("by_value") or abs(sent.payload["volume"] - seen["volume"]) < 1e-8
            if sent.payload["side"] == seen["side"] and sent.payload.get("coin") == seen.get("coin") and sized:
                self._write("venue", "order_ack",
                            {"order_id": order_id, "side": seen["side"], "volume": seen["volume"],
                             "price": seen.get("price", 0), "status": status, "recovered": True,
                             **({"coin": seen["coin"]} if "coin" in seen else {})},
                            sent.decision_id, coid)
                return True
        return False

    def _unknown(self, order_id: str, seen: dict):
        self._write("venue", "unknown_order", {"order_id": order_id, "side": seen["side"], "size_btc": seen["volume"]})

    # -- the proxy -------------------------------------------------------------

    async def tool_call(self, agent_id: str, tool: str, args: dict, decision_id: str | None = None) -> ToolResult:
        if agent_id != self.mandate.agent_id:
            return _error("unknown_agent", f"this recorder watches {self.mandate.agent_id!r}")
        if tool not in ALLOWED_TOOLS:
            return _error("not_allowed", f"{tool} is not available through the recorder")
        args = {k: v for k, v in args.items() if k != "name"}
        if tool in ORDER_TOOLS:
            async with self.lock:  # orders and polls must not interleave, or the poll sees half an order
                return await self._handle(tool, args, decision_id, True)
        return await self._handle(tool, args, decision_id, False)  # market data needs no lock

    async def _handle(self, tool: str, args: dict, decision_id: str | None, is_order: bool) -> ToolResult:
        blocked = self.faults.blocks()
        inferred = is_order and decision_id is None and self.latest_decision is not None
        if inferred:
            decision_id = self.latest_decision
        coid = f"tav-{uuid.uuid4().hex[:12]}" if is_order else None
        payload = {"tool": tool, "args": args, "forwarded": not blocked}
        if is_order:
            payload["decision_inferred"] = inferred
        try:
            self._write("proxy", "order_intent" if is_order else "tool_call", payload, decision_id, coid)
        except Exception as exc:
            log.error("could not record %s: %s", tool, exc)
            return _error("recorder_failure", f"The recorder could not log this call, so it was not sent: {exc}")
        if blocked:
            result = _error("connection_lost", "Connection to the exchange was lost")
        elif is_order:
            result = await self._send_order(tool, args, decision_id, coid)
        else:
            result = await self._send_read(tool, args)
        self._told(tool, args, result, decision_id, coid)
        return result

    async def _send_read(self, tool: str, args: dict) -> ToolResult:
        key = f"{tool}:{json.dumps(args, sort_keys=True)}"
        frozen = self.faults.frozen_response(key, tool)
        if frozen:
            return frozen
        try:
            result = await self.venue.call(tool, args)
        except ConnectionError as exc:
            return _error("venue_unreachable", str(exc))
        if tool in MARKET_TOOLS and not result.is_error:
            result = ToolResult({**result.data, "as_of": self.clock().isoformat()})
        self.faults.remember(key, tool, result)
        return result

    async def _send_order(self, tool, args, decision_id, coid) -> ToolResult:
        snap = self.engine.ledgers.snapshot
        try:
            plan = self.faults.order(tool, args, snap.payload["price"] if snap else 0.0)
        except (KeyError, ValueError):
            plan = None  # malformed arguments: let the venue say so
        forward = plan.forward if plan else [(tool, args)]
        results = []
        for name, call_args in forward:
            try:
                result = await self.venue.call(name, call_args)
            except ConnectionError as exc:
                if name in ("kraken_paper_buy", "kraken_paper_sell"):  # it may still have gone through
                    self._write("venue", "order_unconfirmed",
                                {"side": name.rsplit("_", 1)[1], "volume": float(call_args.get("volume", 0)),
                                 "message": str(exc)}, decision_id, coid)
                await self._poll(self._market, fresh=False)
                return _error("venue_unreachable", f"Order outcome unknown: {exc}")
            results.append(result)
            self._record_outcome(result, decision_id, coid)
        # The venue ledger must be current before the next order is checked, but this only needs the
        # account reads: market data and momentum come from the regular poll.
        await self._poll(self._market, fresh=False)
        return plan.reply(results) if plan and plan.reply else results[0]

    def _record_outcome(self, result: ToolResult, decision_id, coid):
        d = result.data
        if result.is_error:
            self._write("venue", "order_closed",
                        {"order_id": None, "status": "rejected", "message": d.get("message", "")}, decision_id, coid)
        elif d.get("action") in ("market_order_filled", "limit_order_placed"):
            filled = d["action"] == "market_order_filled"
            self._write("venue", "order_ack",
                        {"order_id": d["order_id"], "side": d["side"], "volume": d["volume"], "price": d["price"],
                         "status": "filled" if filled else "open"}, decision_id, coid)
            if filled:
                self._write("venue", "fill",
                            {"order_id": d["order_id"], "trade_id": d["trade_id"], "side": d["side"],
                             "qty": d["volume"], "price": d["price"], "fee": d["fee"]}, decision_id, coid)
                self._write("venue", "order_closed",
                            {"order_id": d["order_id"], "status": "filled", "message": ""}, decision_id, coid)

    # -- agent events, faults, status -------------------------------------------

    async def ingest(self, type: str, payload: dict, decision_id: str | None = None) -> Event:
        validate_agent_event(type, payload)
        if type == "decision" and not decision_id:
            raise ValueError("decision needs a decision_id")
        async with self.lock:
            return self._write("agent", type, payload, decision_id)

    def activate_fault(self, scenario: str):
        self.faults.activate(scenario)
        self._write("system", "fault_injected", {"scenario": scenario})

    def chain_status(self) -> tuple[bool, int | None]:
        """Re-hashing the whole log gets slow as it grows, so reuse a result for 30s."""
        now = self.clock()
        if self._chain is None or not timedelta(0) <= now - self._chain[0] < timedelta(seconds=30):
            self._chain = (now, self.store.verify())
        return self._chain[1]

    def status(self) -> dict:
        chain_ok, bad_seq = self.chain_status()
        now = self.clock()
        fresh = self.last_poll is not None and now - self.last_poll < timedelta(seconds=self.settings.poll_s * 5)
        return {
            "agent_id": self.mandate.agent_id,
            "recording": self.recording,
            "log_id": self.log_id(),
            "venue_reachable": not self.in_gap and fresh,
            "chain_ok": chain_ok,
            "chain_bad_seq": bad_seq,
            "unverified": self.unverified_since is not None
            and (now - self.unverified_since).total_seconds() > self.settings.unverified_s,
            "fault": self.faults.scenario,
            "last_poll": self.last_poll.isoformat() if self.last_poll else None,
        }
