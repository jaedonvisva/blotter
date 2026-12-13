"""The three views of the log: what the agent decided and believes, what it sent, what the venue confirms."""
from __future__ import annotations

from .events import Event, parse_ts


class Ledgers:
    def __init__(self):
        self.decisions: dict[str, Event] = {}
        self.belief: Event | None = None
        self.intents: dict[str, Event] = {}
        self.venue_orders: dict[str, dict] = {}
        self.snapshot: Event | None = None

    @classmethod
    def build(cls, events: list[Event]) -> "Ledgers":
        ledgers = cls()
        for e in events:
            ledgers.apply(e)
        return ledgers

    def apply(self, e: Event) -> None:
        p = e.payload
        if e.type == "decision":
            self.decisions[e.decision_id] = e
        elif e.type == "belief":
            # A belief resent after an outage must not replace a newer one.
            if self.belief is None or parse_ts(p["client_ts"]) >= parse_ts(self.belief.payload["client_ts"]):
                self.belief = e
        elif e.type == "order_intent":
            self.intents[e.client_order_id] = e
        elif e.type == "order_ack":
            self.venue_orders[p["order_id"]] = {**p, "client_order_id": e.client_order_id, "filled": 0.0}
        elif e.type == "fill":
            order = self.venue_orders.get(p["order_id"])
            if order:
                order["filled"] += p["qty"]
        elif e.type == "order_closed":
            key = p.get("order_id") or f"rejected:{e.client_order_id}"
            order = self.venue_orders.setdefault(key, {"order_id": key, "client_order_id": e.client_order_id,
                                                       "filled": 0.0})
            order["status"] = p["status"]
        elif e.type == "position_snapshot":
            self.snapshot = e

    def executed(self, client_order_id: str) -> bool:
        """The exchange took this order: it filled, or it is resting there."""
        return any(o.get("client_order_id") == client_order_id and o.get("status") in ("filled", "open")
                   for o in self.venue_orders.values())

    def was_rejected(self, client_order_id: str) -> bool:
        o = self.venue_orders.get(f"rejected:{client_order_id}")
        return bool(o and o.get("status") == "rejected")
