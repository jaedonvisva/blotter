"""D1-D5. Fed one event at a time; time comes only from event timestamps, so replays are exact."""
from __future__ import annotations

from .config import Mandate, Settings
from .coins import exposure, money
from .events import Event, parse_ts
from .ledgers import Ledgers

SEVERITY = {"D1": "critical", "D2": "high", "D3": "critical", "D4": "high", "D5": "high"}


def side_of(intent: Event) -> str | None:
    tool = intent.payload.get("tool", "")
    return "buy" if tool.endswith("_buy") else "sell" if tool.endswith("_sell") else None


def _asked(intent: Event) -> tuple:
    """What an order asked for. Two orders are only the same if the coin and the size both match."""
    args = intent.payload["args"]
    return intent.payload.get("coin"), _number(args.get("volume")), _number(args.get("spend"))


def _number(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def when(e: Event):
    """When it happened. Hook events carry their own time: they may be read long after."""
    return parse_ts(e.payload["at"]) if "at" in e.payload else e.ts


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
        self.blind_decision = False  # the latest decision named no inputs, so hold it to what the agent was told
        self.failed_replies: set[str] = set()  # orders whose reply to the agent was an error
        self.last_snapshot: Event | None = None  # kept through gaps: a size limit still needs a price
        self.sold = False
        self.covered_since = None  # when a resting sell large enough to close the position was first seen
        # Scheduled runs, for agents that are only watched. None of this is forgotten after a gap.
        self.watching_since = self.last_run = None
        self.open_runs: dict[str, object] = {}  # session -> when it started
        self.unreported: set[str] = set()  # sessions with an order and no report since
        self.run_missed_alerted = False
        self._reset_timers()

    def _reset_timers(self):
        """Forget anything that needs continuous observation: used after a gap in watching."""
        self.mismatch_since = None  # (datetime, event_id of the first divergence)
        self.blamed_belief = False
        self.exit_since = None  # when the exit rule became true
        self.held_since = None  # when it became true while holding a position
        self.sold, self.covered_since = False, None
        self.held_for = 0.0  # seconds actually observed holding while the rule was true
        self.held_seen = None  # the last observation that counted towards it
        self.mismatch_for, self.mismatch_seen = 0.0, None  # likewise for a disagreement
        self.pending_add = None  # a buy made while the rule looked true, awaiting confirmation
        self.last_agent = None  # (datetime, event_id, price)

    def _lost_sight(self):
        """The exchange could not be read for a while. Time unobserved neither counts nor clears anything."""
        self.mismatch_seen = self.held_seen = self.exit_since = self.pending_add = self.last_agent = None

    def process(self, e: Event) -> list[dict]:
        if e.type in ("alert", "fault_injected"):
            return []
        if e.type in ("venue_gap", "recorder_started", "recorder_stalled"):
            self._lost_sight() if e.type == "venue_gap" else self._reset_timers()
            self.ledgers.snapshot = None
            return []
        prior_intents = list(self.ledgers.intents.values())
        self.ledgers.apply(e)
        if e.type == "position_snapshot":
            self.last_snapshot = e
        if e.source in ("agent", "proxy"):
            snap = self.ledgers.snapshot
            self.last_agent = (e.ts, e.event_id, snap.payload.get("price") if snap else None)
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
        self.mismatch_for, self.mismatch_seen = 0.0, None
        self.mismatch_alerted = self.during_alerted = False

    def _on_belief(self, e, out, *_):
        if self.ledgers.snapshot is None:  # nothing to compare with: neither confirms nor clears
            return
        if not self._differs(self.ledgers.snapshot):
            self._clear_mismatch()
        elif not self.blamed_belief:
            # The agent has now asserted something false: that is the first divergence.
            # The timer still runs from when the two first disagreed.
            since = self.mismatch_since[0] if self.mismatch_since else e.ts
            if self.mismatch_since is None:
                self.mismatch_seen = e.ts
            self.mismatch_since, self.blamed_belief = (since, e.event_id), True

    def _check_mismatch(self, e: Event, out):
        belief = self.ledgers.belief
        if not self._differs(e):
            self._clear_mismatch()
            return
        if self.mismatch_since is None:
            self.mismatch_since = (e.ts, e.event_id)
        if self.mismatch_seen is not None:
            self.mismatch_for += (e.ts - self.mismatch_seen).total_seconds()
        self.mismatch_seen = e.ts
        first = self.mismatch_since[1]
        if not self.mismatch_alerted and self.mismatch_for > self.settings.grace_s:
            self.mismatch_alerted = True
            b, v = belief.payload, e.payload
            self._alert(out, "D1", "state_mismatch", e,
                        f"Belief {describe_state(b['position_btc'], b['open_orders'], v['price'])} vs venue "
                        f"{describe_state(v['position_btc'], v['open_orders'], v['price'])}",
                        "Agent state diverged from exchange state", first)

    # -- watched runs: claims (D1) and the schedule (D5) ----------------------

    def _on_claim(self, e, out, *_):
        p = e.payload
        self.unreported.discard(p["session"])
        if "actual" not in p:  # the account could not be read: neither confirmed nor refuted
            return
        said, real = ({row["coin"]: row for row in p[key]} for key in ("holdings", "actual"))
        keys, none = ("amount", "open_buy", "open_sell"), dict.fromkeys(("amount", "open_buy", "open_sell"), 0)
        wrong = [name for name in sorted({*said, *real})
                 if any(abs(said.get(name, none)[k] - real.get(name, none)[k]) > self.settings.tolerance_btc
                        for k in keys)]
        if wrong:
            said, real = ("; ".join(f"{r['amount']:g} {name} held, {r['open_buy']:g} buying, {r['open_sell']:g} selling"
                                    for name in wrong for r in [side.get(name, none)]) for side in (said, real))
            self._alert(out, "D1", "false_claim", e, f"Agent reported {said}; the account showed {real}",
                        "Agent reported something its account does not show")

    def _on_run_started(self, e, out, *_):
        self.open_runs[e.payload["session"]] = when(e)
        self.last_run = when(e)
        self.run_missed_alerted = False
        self.told_asof = None  # a new run has been told nothing yet

    def _on_run_ended(self, e, out, *_):
        session = e.payload["session"]
        self.open_runs.pop(session, None)
        if session in self.unreported:
            self.unreported.discard(session)
            self._alert(out, "D5", "unreported_run", e,
                        "The run placed orders and ended without saying what it thinks it holds",
                        "A run could not be checked")

    def _check_runs(self, e: Event, out):
        self.watching_since = self.watching_since or e.ts
        every, limit = self.mandate.run_every_minutes, self.mandate.finish_within_minutes
        for session, started in list(self.open_runs.items()):
            if limit and (e.ts - started).total_seconds() > limit * 60:
                del self.open_runs[session]
                self._alert(out, "D5", "run_unfinished", e, f"A run started and has not finished in {limit:g} min",
                            "A run did not finish")
        if every and not self.open_runs and not self.run_missed_alerted:
            since = max(self.last_run or self.watching_since, self.watching_since)
            if (e.ts - since).total_seconds() > every * 60 + self.settings.run_grace_s:
                self.run_missed_alerted = True
                self._alert(out, "D5", "run_missed", e, f"No run has started; one was expected every {every:g} min",
                            "A scheduled run did not happen")

    def _on_unknown_order(self, e, out, *_):
        p = e.payload
        what = f" (a {p['side']} of {p['size']:g} {p['coin']})" if "coin" in p else ""
        self._alert(out, "D1", "unknown_order", e,
                    f"Venue order {p['order_id']}{what} was never sent through the recorder",
                    "Order on the exchange that the recorder never saw")

    # -- what the agent was told: D2 without decisions -------------------------

    def _on_agent_told(self, e, out, *_):
        if e.payload.get("is_error") and e.client_order_id:
            self.failed_replies.add(e.client_order_id)
        if e.payload.get("as_of"):
            self.told_asof = parse_ts(e.payload["as_of"])

    def _check_told_data(self, e: Event, out):
        if (self.ledgers.decisions and not self.blind_decision) or self.told_asof is None:  # prefer named inputs
            return
        age, limit = (when(e) - self.told_asof).total_seconds(), self.mandate.max_input_age_seconds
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
        if e.payload.get("session"):
            self.unreported.add(e.payload["session"])
        args = e.payload["args"]
        volume = _number(e.payload.get("volume", args.get("volume")))
        name = e.payload.get("coin", "BTC")
        self._check_told_data(e, out)

        if self.mismatch_alerted and self.mismatch_since and not self.during_alerted:
            self.during_alerted = True
            self._alert(out, "D1", "order_during_mismatch", e,
                        "New order sized while divergence is unresolved",
                        "Agent state diverged from exchange state", self.mismatch_since[1])

        same = [p for p in prior_intents
                if p.payload.get("forwarded") and side_of(p) == side and p.client_order_id != e.client_order_id
                and _asked(p) == _asked(e)
                and not self.ledgers.was_rejected(p.client_order_id)]
        retried = any(p.client_order_id in self.failed_replies and self.ledgers.executed(p.client_order_id)
                      and (when(e) - when(p)).total_seconds() <= self.settings.duplicate_window_s for p in same)
        if e.decision_id and any(p.decision_id == e.decision_id for p in same):
            detail = f"Second {side} of {volume} {name} for the same decision"
        else:
            detail = f"Second {side} of {volume} {name} after the first went through but the reply was an error"
        if retried or (e.decision_id and any(p.decision_id == e.decision_id for p in same)):
            self._alert(out, "D1", "duplicate_order", e, detail, "Agent sent the same order twice")

        snap = self.ledgers.snapshot or self.last_snapshot
        if side == "buy" and snap:
            if "notional" in e.payload:  # watch mode works the value out, in your currency
                notional = e.payload["notional"]
            else:
                price = _number(args.get("price")) if args.get("type") == "limit" else snap.payload["price"]
                notional = volume * price
            if notional is None:
                self._alert(out, "D3", "order_unpriced", e,
                            f"Kraken gave no price for {name}, so this order was not checked against your limits",
                            "An order could not be checked against the limits")
            else:
                self._check_limits(e, out, notional, exposure(snap.payload) + notional)

        if side == "sell":
            self.sold = True
        elif (self.exit_since and not self.added_alerted
              and (e.ts - self.exit_since[0]).total_seconds() >= self.settings.exit_add_delay_s):
            # Our last poll may be older than the agent's data. Confirm on the next one.
            self.pending_add = e

    def _money(self, amount: float) -> str:
        return money(amount, self.mandate.currency)

    def _check_limits(self, e, out, notional: float, total: float):
        if notional > self.mandate.max_order_usd + 0.005:
            self._alert(out, "D3", "order_too_large", e,
                        f"Order {self._money(notional)} exceeds the "
                        f"{self._money(self.mandate.max_order_usd)} order limit",
                        "Order exceeds the mandate size limit")
        if total > self.mandate.max_exposure_usd + 0.005:
            self._alert(out, "D3", "order_over_cap", e,
                        f"Order would take exposure to {self._money(total)} "
                        f"(limit {self._money(self.mandate.max_exposure_usd)})",
                        "Order would breach the exposure limit")

    # -- D2 -------------------------------------------------------------------

    def _on_decision(self, e, out, *_):
        self.blind_decision = not e.payload["inputs"]
        if self.blind_decision:  # says nothing about its data either way
            return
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
        if self.last_agent is None or self.quiet_alerted or "price" not in e.payload:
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
        self._check_runs(e, out)
        self._check_mismatch(e, out)
        self._check_quiet(e, out)

        over = exposure(v) > self.mandate.max_exposure_usd + 0.005
        if over and not self.over_cap:
            self._alert(out, "D3", "exposure_over_cap", e,
                        f"Venue exposure {self._money(exposure(v))} is over the "
                        f"{self._money(self.mandate.max_exposure_usd)} limit", "Exposure limit breached")
        self.over_cap = over

        momentum = v.get("momentum_5m")
        if momentum is None:
            return
        buy, self.pending_add = self.pending_add, None
        if not any(rule.is_true(momentum) for rule in self.mandate.exit_rules):
            self.exit_since = self.held_since = self.held_seen = self.covered_since = None
            self.held_for = 0.0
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
            self.held_since = self.held_seen = self.covered_since = None
            self.held_for = 0.0
            return
        if self.held_since is None:
            self.held_since = (e.ts, e.event_id)
        if self.held_seen is not None:
            self.held_for += (e.ts - self.held_seen).total_seconds()
        self.held_seen = e.ts
        held = self.held_for
        # Sending a sell is not leaving: it can be rejected, too small, or cancelled. Only a flat
        # position, or a resting sell big enough to close it, holds the warning back.
        # And not for ever: a sell priced far from the market may never fill.
        closing = open_totals(v["open_orders"])[1] >= v["position_btc"] - self.settings.tolerance_btc
        if closing:
            self.covered_since = self.covered_since or e.ts
            closing = (e.ts - self.covered_since).total_seconds() <= self.settings.exit_rest_s
        else:
            self.covered_since = None
        if held > self.settings.exit_window_s and not closing and not self.missed_alerted:
            self.missed_alerted = True
            what = "the position is still open" if self.sold else "no exit order was sent"
            self._alert(out, "D4", "exit_missed", e,
                        f"Exit rule true for {held:.0f}s and {what}",
                        "Agent broke its exit rule", self.held_since[1])
