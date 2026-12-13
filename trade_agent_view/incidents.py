"""Group alerts into incidents and name the root cause from the first divergence. A pure function of the log."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from .config import Mandate, Settings
from .detectors import open_totals
from .events import Event
from .ledgers import Ledgers

LOOKBACK = timedelta(seconds=120)
TIMELINE_TYPES = {"decision", "belief", "order_intent", "order_ack", "fill", "order_closed", "alert",
                  "unknown_order", "order_unconfirmed", "venue_gap", "venue_recovered", "recorder_started", "recorder_stalled"}

UNCLASSIFIED = ("Unclassified", "No known pattern matched; check the timeline")


@dataclass
class Incident:
    id: int
    agent_id: str
    severity: str
    summary: str
    alerts: list[Event]
    first_divergence: Event
    root_cause: str
    suggested_fix: str
    timeline: list[Event]
    events: list[Event]  # everything in the window, for the raw view

    @property
    def started(self):
        return self.first_divergence.ts


def _overstated(alert: Event, events: list[Event], tolerance: float) -> bool:
    """When the alert fired, did the agent think it held (or had working) more than the venue confirms?"""
    state = Ledgers.build([e for e in events if e.seq < alert.seq])
    if not state.belief or not state.snapshot:
        return False
    b, v = state.belief.payload, state.snapshot.payload
    # Filled position first: an order believed filled but still open is overstated.
    return (b["position_btc"] > v["position_btc"] + tolerance
            or open_totals(b["open_orders"])[0] > open_totals(v["open_orders"])[0] + tolerance)


def _root_cause(alerts: list[Event], window: list[Event], events: list[Event], tolerance: float):
    """First matching rule wins; the order is from the design."""
    def first(*reasons, where=lambda a: True):
        return next((a for a in alerts if a.payload["reason"] in reasons and where(a)), None)

    overstated = first("state_mismatch", where=lambda a: _overstated(a, events, tolerance))
    if overstated and any(e.type == "order_closed" and e.payload["status"] == "rejected"
                          and e.seq < overstated.seq for e in window):
        return overstated, "Unhandled order rejection", "Handle reject status before updating internal state"
    if a := first("duplicate_order"):
        return (a, "Unsafe retry (missing idempotency)",
                "Reuse client_order_id on retry; check open orders before resending")
    if a := first("stale_input"):
        return a, "Stale market data", "Reject decisions on inputs older than the mandate limit"
    if overstated:
        return (overstated, "Incorrect order-state reconciliation",
                "Reconcile against venue-confirmed fills before sizing new orders")
    if a := first("exit_missed", "added_while_exit"):
        return a, "Strategy non-adherence", "Evaluate exit rules before any new entry"
    return alerts[0], *UNCLASSIFIED


def _timeline(window: list[Event], start, divergence: Event) -> list[Event]:
    out, last_belief = [], None
    for e in window:
        if e.event_id != divergence.event_id:
            if e.type not in TIMELINE_TYPES or e.ts < start:
                continue
            if e.type == "belief":
                state = (e.payload["position_btc"], str(e.payload["open_orders"]))
                if state == last_belief:
                    continue
        if e.type == "belief":
            last_belief = (e.payload["position_btc"], str(e.payload["open_orders"]))
        out.append(e)
    return out


def build_incidents(events: list[Event], mandate: Mandate, settings: Settings) -> list[Incident]:
    groups: list[list[Event]] = []
    for e in events:
        if e.type != "alert":
            continue
        if groups and (e.ts - groups[-1][-1].ts).total_seconds() <= settings.incident_window_s:
            groups[-1].append(e)
        else:
            groups.append([e])

    by_id = {e.event_id: e for e in events}
    incidents, previous_end = [], 0
    for alerts in groups:
        end = alerts[-1].seq
        divergences = [by_id[a.payload["divergence_event_id"]] for a in alerts]
        earliest = min([alerts[0], *divergences], key=lambda e: e.seq)
        window = [e for e in events
                  if previous_end < e.seq <= end and e.ts >= earliest.ts - LOOKBACK]
        alert, cause, fix = _root_cause(alerts, window, events, settings.tolerance_btc)
        divergence = by_id[alert.payload["divergence_event_id"]]
        if divergence not in window:
            window = sorted([divergence, *window], key=lambda e: e.seq)
        start = min(divergence.ts, earliest.ts) - timedelta(seconds=60)
        incidents.append(Incident(
            id=alerts[0].seq,
            agent_id=alerts[0].agent_id,
            severity="critical" if any(a.payload["severity"] == "critical" for a in alerts) else "high",
            summary=alert.payload["summary"],
            alerts=alerts,
            first_divergence=divergence,
            root_cause=cause,
            suggested_fix=fix,
            timeline=_timeline(window, start, divergence),
            events=window,
        ))
        previous_end = end
    return incidents
