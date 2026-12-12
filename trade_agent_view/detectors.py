"""D1-D4. Fed one event at a time; time comes only from event timestamps, so replays are exact."""
from __future__ import annotations

from .config import Mandate, Settings
from .events import Event, parse_ts
from .ledgers import Ledgers

SEVERITY = {"D1": "critical", "D2": "high", "D3": "critical", "D4": "high"}


def side_of(intent: Event) -> str | None:
    tool = intent.payload.get("tool", "")
    return "buy" if tool.endswith("_buy") else "sell" if tool.endswith("_sell") else None


def _number(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def open_totals(open_orders: list[dict]) -> tuple[float, float]:
    return tuple(sum(o["size_btc"] for o in open_orders if o["side"] == s) for s in ("buy", "sell"))


def describe_state(position: float, open_orders: list[dict], price: float) -> str:
    buys, sells = open_totals(open_orders)
    return f"${position * price:,.0f} / ${(buys + sells) * price:,.0f} open"


class Engine:
    def __init__(self, mandate: Mandate, settings: Settings):
        self.mandate, self.settings = mandate, settings
        self.ledgers = Ledgers()
        # "Already alerted" flags. They survive gaps so a restart never repeats an alert.
        self.mismatch_alerted = self.during_alerted = False
        self.missed_alerted = self.added_alerted = False
        self.over_cap = self.stale_active = self.quiet_alerted = False
        self.told_asof = None  # the age of the last market data the agent was given, for agents that log no decisions
        self._reset_timers()

    def _reset_timers(self):
        """Forget anything that needs continuous observation: used after a gap in watching."""
        self.mismatch_since = None  # (datetime, event_id of the first divergence)
        self.blamed_belief = False
        self.exit_since = None  # when the exit rule became true
        self.held_since = None  # when it became true while holding a position
        self.sold = False
        self.pending_add = None  # a buy made while the rule looked true, awaiting confirmation
        self.last_agent = None  # (datetime, event_id, price)

    def process(self, e: Event) -> list[dict]:
        if e.type in ("alert", "fault_injected"):
            return []
        if e.type in ("venue_gap", "recorder_started", "recorder_stalled"):
            self._reset_timers()
            self.ledgers.snapshot = None
            return []
        prior_intents = list(self.ledgers.intents.values())
        self.ledgers.apply(e)
        if e.source in ("agent", "proxy"):
            snap = self.ledgers.snapshot
            self.last_agent = (e.ts, e.event_id, snap.payload["price"] if snap else None)
            self.quiet_alerted = False
        handler = getattr(self, f"_on_{e.type}", None)
        if handler is None:
            return []
        out: list[dict] = []
        handler(e, out, prior_intents)
        return out

    def _alert(self, out, detector, reason, trigger: Event, detail: str, summary: str, divergence: str | None = None):
        divergence = divergence or trigger.event_id
        out.append({"detector": detector, "reason": reason, "severity": SEVERITY[detector],
                    "summary": summary, "detail": detail,
                    "linked_event_ids": list(dict.fromkeys([divergence, trigger.event_id])),
                    "divergence_event_id": divergence})

    # -- D1 -------------------------------------------------------------------

    def _differs(self, snapshot: Event | None) -> bool:
        belief = self.ledgers.belief
        if belief is None or snapshot is None:
            return False
        b, v, tol = belief.payload, snapshot.payload, self.settings.tolerance_btc
        pairs = [(b["position_btc"], v["position_btc"]),
                 *zip(open_totals(b["open_orders"]), open_totals(v["open_orders"]))]
        return any(abs(x - y) > tol for x, y in pairs)

    def _clear_mismatch(self):
        self.mismatch_since, self.blamed_belief = None, False
        self.mismatch_alerted = self.during_alerted = False

    def _on_belief(self, e, out, *_):
        if not self._differs(self.ledgers.snapshot):
            self._clear_mismatch()
        elif not self.blamed_belief:
            # The agent has now asserted something false: that is the first divergence.
            # The timer still runs from when the two first disagreed.
            since = self.mismatch_since[0] if self.mismatch_since else e.ts
            self.mismatch_since, self.blamed_belief = (since, e.event_id), True

    def _check_mismatch(self, e: Event, out):
        belief = self.ledgers.belief
        if not self._differs(e):
            self._clear_mismatch()
            return
        if self.mismatch_since is None:
            self.mismatch_since = (e.ts, e.event_id)
        since, first = self.mismatch_since
        if not self.mismatch_alerted and (e.ts - since).total_seconds() > self.settings.grace_s:
            self.mismatch_alerted = True
            b, v = belief.payload, e.payload
            self._alert(out, "D1", "state_mismatch", e,
                        f"Belief {describe_state(b['position_btc'], b['open_orders'], v['price'])} vs venue "
                        f"{describe_state(v['position_btc'], v['open_orders'], v['price'])}",
                        "Agent state diverged from exchange state", first)

    def _on_unknown_order(self, e, out, *_):
        self._alert(out, "D1", "unknown_order", e,
                    f"Venue order {e.payload['order_id']} was never sent through the recorder",
                    "Order on the exchange that the recorder never saw")

    # -- what the agent was told: D2 without decisions -------------------------

    def _on_agent_told(self, e, out, *_):
        if e.payload.get("as_of"):
            self.told_asof = parse_ts(e.payload["as_of"])

    def _check_told_data(self, e: Event, out):
        if self.ledgers.decisions or self.told_asof is None:  # decisions name their own inputs; prefer those
            return
        age, limit = (e.ts - self.told_asof).total_seconds(), self.mandate.max_input_age_seconds
        if age <= limit:
            self.stale_active = False
        elif not self.stale_active:
            self.stale_active = True
            self._alert(out, "D2", "stale_input", e,
                        f"Order placed on market data {age:.0f}s old, the last the agent was given (limit {limit:.0f}s)",
                        "Agent traded on stale data")

    # -- order intents: D1, D3, D4 --------------------------------------------

    def _on_order_intent(self, e, out, prior_intents):
        side = side_of(e)
        if side is None or not e.payload.get("forwarded"):
            return
        args = e.payload["args"]
        volume = _number(args.get("volume"))
        self._check_told_data(e, out)

        if self.mismatch_alerted and self.mismatch_since and not self.during_alerted:
            self.during_alerted = True
            self._alert(out, "D1", "order_during_mismatch", e,
                        "New order sized while divergence is unresolved",
                        "Agent state diverged from exchange state", self.mismatch_since[1])

        if e.decision_id and any(
                p.decision_id == e.decision_id and p.payload.get("forwarded") and side_of(p) == side
                and _number(p.payload["args"].get("volume")) == volume
                and not self.ledgers.was_rejected(p.client_order_id) for p in prior_intents):
            self._alert(out, "D1", "duplicate_order", e,
                        f"Second {side} of {volume} BTC for the same decision",
                        "Agent sent the same order twice")

        snap = self.ledgers.snapshot
        if side == "buy" and snap:
            price = _number(args.get("price")) if args.get("type") == "limit" else snap.payload["price"]
            notional = volume * price
            total = snap.payload["exposure_usd"] + notional
            if notional > self.mandate.max_order_usd + 0.005:
                self._alert(out, "D3", "order_too_large", e,
                            f"Order ${notional:,.0f} exceeds the ${self.mandate.max_order_usd:,.0f} order limit",
                            "Order exceeds the mandate size limit")
            if total > self.mandate.max_exposure_usd + 0.005:
                self._alert(out, "D3", "order_over_cap", e,
                            f"Order would take exposure to ${total:,.0f} "
                            f"(limit ${self.mandate.max_exposure_usd:,.0f})",
                            "Order would breach the exposure limit")

        if side == "sell":
            self.sold = True
        elif (self.exit_since and not self.added_alerted
              and (e.ts - self.exit_since[0]).total_seconds() >= self.settings.exit_add_delay_s):
            # Our last poll may be older than the agent's data. Confirm on the next one.
            self.pending_add = e

    # -- D2 -------------------------------------------------------------------

    def _on_decision(self, e, out, *_):
        made = parse_ts(e.payload["client_ts"])
        ages = [((made - parse_ts(i["as_of"])).total_seconds(), i["feed"]) for i in e.payload["inputs"]]
        age, feed = max(ages, default=(0, ""))
        limit = self.mandate.max_input_age_seconds
        if age <= limit:
            self.stale_active = False
        elif not self.stale_active:
            self.stale_active = True
            self._alert(out, "D2", "stale_input", e,
                        f"Decision used {feed} data {age:.0f}s old (limit {limit:.0f}s)",
                        "Agent traded on stale data")

    def _check_quiet(self, e: Event, out):
        if self.last_agent is None or self.quiet_alerted:
            return
        ts, event_id, price = self.last_agent
        if price is None:
            self.last_agent = (ts, event_id, e.payload["price"])
            return
        silent = (e.ts - ts).total_seconds()
        moved = abs(e.payload["price"] / price - 1)
        if silent > self.settings.quiet_s and moved > self.settings.quiet_move:
            self.quiet_alerted = True
            self._alert(out, "D2", "agent_quiet", e,
                        f"Nothing from the agent for {silent:.0f}s while price moved {moved:.1%}",
                        "Agent went quiet while the market moved", event_id)

    # -- D3, D4 on venue state -------------------------------------------------

    def _on_position_snapshot(self, e, out, _):
        v = e.payload
        self._check_mismatch(e, out)
        self._check_quiet(e, out)

        over = v["exposure_usd"] > self.mandate.max_exposure_usd + 0.005
        if over and not self.over_cap:
            self._alert(out, "D3", "exposure_over_cap", e,
                        f"Venue exposure ${v['exposure_usd']:,.0f} is over the "
                        f"${self.mandate.max_exposure_usd:,.0f} limit", "Exposure limit breached")
        self.over_cap = over

        momentum = v.get("momentum_5m")
        if momentum is None:
            return
        buy, self.pending_add = self.pending_add, None
        if not any(rule.is_true(momentum) for rule in self.mandate.exit_rules):
            self.exit_since = self.held_since = None
            self.sold = self.missed_alerted = self.added_alerted = False
            return
        if self.exit_since is None:
            self.exit_since = (e.ts, e.event_id)
        if buy and not self.added_alerted:
            self.added_alerted = True
            self._alert(out, "D4", "added_while_exit", buy,
                        "Agent added to the position while its exit rule was true",
                        "Agent broke its exit rule", self.exit_since[1])
        if v["position_btc"] <= self.settings.tolerance_btc:
            self.held_since = None
            return
        if self.held_since is None:
            self.held_since = (e.ts, e.event_id)
        held = (e.ts - self.held_since[0]).total_seconds()
        if held > self.settings.exit_window_s and not self.sold and not self.missed_alerted:
            self.missed_alerted = True
            self._alert(out, "D4", "exit_missed", e,
                        f"Exit rule true for {held:.0f}s and no exit order was sent",
                        "Agent broke its exit rule", self.held_since[1])
