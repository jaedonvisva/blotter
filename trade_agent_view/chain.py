"""The failures in an incident, in the order the recorder saw them, so one that led to another can be followed.

The order is when each was recorded. It shows sequence, not proof that one caused the next."""
from __future__ import annotations

from .events import Event
from .incidents import Incident
from .present import Describer

STAGE = {
    "stale_input": "Stale data", "agent_quiet": "Agent went quiet", "exit_missed": "Missed exit",
    "added_while_exit": "Bought against the exit rule", "order_too_large": "Over-limit order",
    "order_over_cap": "Over-limit order", "exposure_over_cap": "Exposure over the cap",
    "duplicate_order": "Duplicate order", "unknown_order": "Unknown order", "state_mismatch": "Divergence",
    "order_during_mismatch": "Ordered while diverged",
}


def _partial_fills(incident: Incident, events: list[Event]) -> list[tuple[Event, str]]:
    d = Describer(events)
    window = {e.event_id for e in incident.events}
    found = []
    for e in events:
        if e.type == "position_snapshot":
            d.see(e.payload)
        if e.event_id not in window or e.type != "order_ack" or e.payload["status"] != "filled":
            continue
        asked = d.intents.get(e.client_order_id)
        if not asked:
            continue
        share = e.payload["volume"] / float(asked.payload.get("volume") or asked.payload["args"].get("volume") or e.payload["volume"] or 1)
        if share < 0.995:
            found.append((e, f"{d.label(e.client_order_id)} {share:.0%} filled ({d.worth(e.payload['volume'], e.payload.get('coin'))}); "
                             "the rest was left open on the exchange"))
    return found


def build_chain(incident: Incident, events: list[Event]) -> list[dict]:
    """One step per kind of failure (its first occurrence), oldest first. Empty unless there are at least two."""
    steps = [(a, STAGE.get(a.payload["reason"], a.payload["summary"]), a.payload["detail"]) for a in incident.alerts]
    steps += [(e, "Partial fill", text) for e, text in _partial_fills(incident, events)]
    seen, chain = set(), []
    for event, stage, detail in sorted(steps, key=lambda s: s[0].seq):
        if stage not in seen:
            seen.add(stage)
            chain.append((event, stage, detail))
    if len(chain) < 2:
        return []
    start = chain[0][0].ts
    return [{"stage": stage, "time": e.ts.strftime("%H:%M:%S"), "detail": detail, "seq": e.seq,
             "offset": "start" if i == 0 else f"+{(e.ts - start).total_seconds():.0f}s"}
            for i, (e, stage, detail) in enumerate(chain)]
