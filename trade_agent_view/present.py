"""Turn events into the plain-language rows shown on the incident page."""
from __future__ import annotations

from .events import Event, parse_ts
from .incidents import Incident
from .ledgers import Ledgers

KIND = {"decision": "Decision", "belief": "Agent belief", "order_intent": "Intent", "order_ack": "Venue",
        "agent_told": "Reply",
        "fill": "Venue", "order_closed": "Venue", "unknown_order": "Venue", "order_unconfirmed": "Venue", "position_snapshot": "Venue",
        "claim": "Agent report", "agent_message": "Agent said", "run_started": "Run", "run_ended": "Run",
        "venue_gap": "Recorder", "venue_recovered": "Recorder", "recorder_started": "Recorder",
        "recorder_stalled": "Recorder"}


def usd(amount: float) -> str:
    return f"${amount:,.0f}"


class Describer:
    def __init__(self, events: list[Event]):
        self.price = next((e.payload["price"] for e in events if e.type == "position_snapshot"), 0.0)
        self.labels: dict[str, str] = {}
        self.intents: dict[str, Event] = {}
        for e in events:
            if e.type == "order_intent":
                self.labels.setdefault(e.client_order_id, f"A{len(self.labels) + 1}")
                self.intents[e.client_order_id] = e

    def label(self, coid: str | None) -> str:
        return self.labels.get(coid, "order")

    def open_orders(self, orders: list[dict]) -> str:
        if not orders:
            return "no open orders"
        return ", ".join(f"open {o['side']} {usd(o['size_btc'] * self.price)}" for o in orders)

    def kind(self, e: Event) -> str:
        return f"Alert ({e.payload['detector']})" if e.type == "alert" else KIND.get(e.type, e.type)

    def text(self, e: Event) -> str:
        p, name = e.payload, self.label(e.client_order_id)
        if e.type == "position_snapshot":
            self.price = p["price"]
            return f"Position {usd(p['position_btc'] * self.price)}, {self.open_orders(p['open_orders'])}"
        if e.type == "alert":
            return p["detail"]
        if e.type == "decision":
            size = p.get("size_btc") or 0
            amount = f" {usd(size * self.price)} BTC" if size else ""
            return f"{str(p['action']).capitalize()}{amount}: {p.get('why', '')}"
        if e.type == "belief":
            told = "Told (from the replies it got): " if p.get("inferred") else ""
            return f"{told}{'p' if told else 'P'}osition {usd(p['position_btc'] * self.price)}, " \
                   f"{self.open_orders(p['open_orders'])}"
        if e.type == "agent_told":
            what = p["tool"].replace("kraken_", "")
            order = p.get("order")
            if p["is_error"]:
                return f"Told the agent: {what} failed: {p.get('error', '')}"
            if order:
                return f"Told the agent: {what} {order['status']} {usd(order['volume'] * order['price'])} ({name})"
            return f"Told the agent: {what} answered"
        if e.type == "order_intent":
            args = p["args"]
            if "volume" not in args:
                return f"{p['tool'].replace('kraken_paper_', '').replace('_', ' ').capitalize()} ({name})"
            side = p["tool"].rsplit("_", 1)[1]
            amount = float(args["volume"]) * float(args.get("price") or self.price)
            blocked = "" if p["forwarded"] else " (blocked, never reached the exchange)"
            return f"{args.get('type', 'market').capitalize()} {side} {usd(amount)} ({name}){blocked}"
        if e.type == "order_ack":
            amount = usd(p["volume"] * self.price)
            asked = self.intents.get(e.client_order_id)
            share = p["volume"] / float(asked.payload["args"]["volume"]) if asked else 1
            if p["status"] == "filled":
                part = f"{share:.0%} filled" if share < 0.995 else "filled"
                return f"{name} {part} ({amount})"
            return f"{name}: {amount} still open at limit {usd(p['price'])}"
        if e.type == "fill":
            return f"{name} fill: {usd(p['qty'] * p['price'])} at {usd(p['price'])}"
        if e.type == "order_closed":
            reason = f": {p['message']}" if p.get("message") else ""
            return f"{name} {p['status']}{reason}"
        if e.type == "unknown_order":
            return f"Order {p['order_id']} appeared that the recorder never saw"
        if e.type == "claim":
            return (f"Says it holds {p['position_btc']:g} BTC, {p.get('open_buy_btc', 0):g} buying, "
                    f"{p.get('open_sell_btc', 0):g} selling")
        if e.type == "agent_message":
            return p["text"][:300]
        return {"run_started": "Run started", "run_ended": "Run ended",
                "order_unconfirmed": "No reply from the exchange: outcome unknown",
                "venue_gap": "Lost contact with the exchange", "venue_recovered": "Exchange contact restored",
                "recorder_started": "Recorder started",
                "recorder_stalled": "Recorder paused (machine asleep or stalled)"}.get(e.type, e.type)


def timeline_rows(incident: Incident) -> list[dict]:
    describer = Describer(incident.events)
    wanted = {e.event_id for e in incident.timeline}
    acked_filled = {e.payload["order_id"] for e in incident.events
                    if e.type == "order_ack" and e.payload["status"] == "filled"}
    rows = []
    for e in incident.events:
        if e.type == "position_snapshot":
            describer.price = e.payload["price"]
        if e.event_id not in wanted:
            continue
        # An immediate fill is already said by its acknowledgement.
        redundant = e.type in ("fill", "order_closed") and e.payload.get("order_id") in acked_filled \
            and e.payload.get("status", "filled") == "filled"
        if redundant:
            continue
        rows.append({"time": e.ts.strftime("%H:%M:%S"), "source": "alert" if e.type == "alert" else e.source,
                     "kind": describer.kind(e), "text": describer.text(e),
                     "divergence": e.event_id == incident.first_divergence.event_id})
    return rows


def ledger_columns(incident: Incident, all_events: list[Event]) -> list[dict]:
    """The three ledgers as they stood at the moment of first divergence."""
    upto = [e for e in all_events if e.seq <= incident.first_divergence.seq]
    state = Ledgers.build(upto)
    describer = Describer(incident.events)
    in_window = {e.event_id for e in incident.events}
    if state.snapshot:
        describer.price = state.snapshot.payload["price"]

    decision = [describer.text(e) for e in list(state.decisions.values())[-3:] if e.event_id in in_window]
    if state.belief:
        decision.append("Believes: " + describer.text(state.belief))
    intent = [describer.text(e) for e in state.intents.values() if e.event_id in in_window]
    venue = []
    for order in state.venue_orders.values():
        coid = order.get("client_order_id")
        if coid in describer.labels:
            size = usd(order["volume"] * describer.price) if "volume" in order else ""
            venue.append(f"{describer.label(coid)} {order.get('status', '')} {size}".strip())
    if state.snapshot:
        venue.append("Holds: " + describer.text(state.snapshot))
    return [{"title": "Decision ledger", "subtitle": "what the agent decided and believes", "rows": decision},
            {"title": "Intent ledger", "subtitle": "what it sent to the exchange", "rows": intent},
            {"title": "Venue ledger", "subtitle": "what the exchange confirms", "rows": venue}]


def gaps(events: list[Event]) -> list[str]:
    """Periods when nothing was watching. A quiet incident list means little without these."""
    out, lost = [], None
    clock = "%H:%M:%S"
    for e in events:
        if e.type == "venue_gap":
            lost = e.ts
        elif e.type in ("venue_recovered", "recorder_started") and lost:
            out.append(f"Exchange unreachable from {lost:{clock}} to {e.ts:{clock}} ({lost:%b %d})")
            lost = None
        if e.type == "recorder_stalled":
            began, ended = parse_ts(e.payload["from"]), parse_ts(e.payload["to"])
            out.append(f"Recorder was paused (machine asleep or stalled) from {began:{clock}} to {ended:{clock}} "
                       f"({began:%b %d})")
        if e.type == "recorder_started" and e.payload.get("previous_event_ts"):
            before = parse_ts(e.payload["previous_event_ts"])
            out.append(f"Recorder was not running from {before:{clock}} to {e.ts:{clock}} ({before:%b %d})")
    if lost:
        out.append(f"Exchange unreachable since {lost:{clock}} ({lost:%b %d}), still ongoing")
    return out
