"""Numbers describing a run, computed from the log alone so they can be recomputed at any time."""
from __future__ import annotations

import statistics
from collections import Counter

from .events import Event


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {"count": len(values), "median": round(statistics.median(ordered), 3),
            "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3), "max": round(ordered[-1], 3)}


def summarize(events: list[Event]) -> dict:
    by_id = {e.event_id: e for e in events}
    intents = {e.client_order_id: e for e in events if e.type == "order_intent"}
    first_reply: dict[str, Event] = {}
    for e in events:
        if e.source == "venue" and e.client_order_id in intents:
            first_reply.setdefault(e.client_order_id, e)
    latency = [(first_reply[c].ts - i.ts).total_seconds() * 1000 for c, i in intents.items()
               if c in first_reply and i.payload["forwarded"]]
    snaps = [e for e in events if e.type == "position_snapshot"]
    gaps_s = [(b.ts - a.ts).total_seconds() for a, b in zip(snaps, snaps[1:])]
    decisions = [e for e in events if e.type == "decision"]
    rejected = sum(e.type == "order_closed" and e.payload.get("status") == "rejected" for e in events)
    alerts = []
    for a in (e for e in events if e.type == "alert"):
        origin = by_id.get(a.payload.get("divergence_event_id"))
        alerts.append({"detector": a.payload["detector"], "reason": a.payload["reason"],
                       "seconds_after_divergence": round((a.ts - origin.ts).total_seconds(), 1) if origin else None})
    prices = [s.payload["price"] for s in snaps if "price" in s.payload]
    return {
        "chain_events": len(events),
        "span_s": round((events[-1].ts - events[0].ts).total_seconds(), 1) if events else 0,
        "events_by_type": dict(Counter(e.type for e in events)),
        "decisions": {"total": len(decisions), "by_action": dict(Counter(e.payload["action"] for e in decisions)),
                      "by_model": dict(Counter(f"{e.payload['model']} {e.payload.get('model_version') or ''}".strip()
                                               for e in decisions if "model" in e.payload))},
        "orders": {"sent": sum(i.payload["forwarded"] for i in intents.values()),
                   "blocked": sum(not i.payload["forwarded"] for i in intents.values()),
                   "rejected": rejected,
                   "filled": sum(e.type == "order_ack" and e.payload["status"] == "filled" for e in events)},
        "order_latency_ms": _stats(latency),
        "polls": {"count": len(snaps), "median_gap_s": round(statistics.median(gaps_s), 2) if gaps_s else None,
                  "max_gap_s": round(max(gaps_s), 1) if gaps_s else None},
        "price": {"low": min(prices), "high": max(prices)} if prices else None,
        "alerts": alerts,
        "gaps": sum(e.type in ("venue_gap", "recorder_stalled") for e in events),
    }
