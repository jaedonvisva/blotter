"""What the overview and agent pages show: per-agent cards, the day strip and the exposure chart."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from .core import RecorderCore
from .events import Event
from .incidents import Incident

W, H = 1000, 260
LEFT, RIGHT, TOP, FLOOR = 56, 990, 14, 230
BUCKETS = 240


def initials(agent_id: str) -> str:
    """Two characters that tell similar ids apart: btc-momentum-01 -> M1, alpha -> AL."""
    parts = [p for p in agent_id.replace("_", "-").split("-") if p]
    if len(parts) >= 3 and parts[-1].isdigit():
        return (parts[-2][0] + str(int(parts[-1])))[:3].upper()
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (parts[0][:2] if parts else "?").upper()


def agent_card(core: RecorderCore, events: list[Event], incidents: list[Incident]) -> dict:
    status = core.status()
    now = core.clock()
    agent_events = [e for e in events if e.source == "agent"]
    snaps = [e for e in events if e.type == "position_snapshot"]
    active = [i for i in incidents if (now - i.alerts[-1].ts).total_seconds() <= core.settings.incident_window_s]
    if not (status["recording"] and status["venue_reachable"] and status["chain_ok"]):
        state = "down"
    elif active:
        state = "alerting"
    elif not agent_events:
        state = "waiting"
    elif (now - agent_events[-1].ts).total_seconds() > core.settings.quiet_s:
        state = "silent"
    else:
        state = "ok"
    problem = ("Not recording" if not status["recording"]
               else f"Log tampered at event {status['chain_bad_seq']}" if not status["chain_ok"]
               else "Exchange unreachable: not watching" if not status["venue_reachable"]
               else f"No word from the agent since {agent_events[-1].ts:%H:%M:%S}" if state == "silent"
               else "Waiting for the agent's first event" if state == "waiting" else None)
    dots = [{"kind": "alert" if e.type == "alert" else "order" if e.type == "order_intent" else "decision"}
            for e in events if e.type in ("decision", "order_intent", "alert")][-60:]
    last = snaps[-1].payload if snaps else None
    return {
        "id": core.mandate.agent_id, "state": state, "problem": problem, "fault": status["fault"],
        "orders_sent": sum(e.type == "order_intent" and e.payload["forwarded"] for e in events),
        "alerts": sum(e.type == "alert" for e in events), "incidents": len(incidents),
        "incident_link": f"/agents/{core.mandate.agent_id}/incidents/{incidents[-1].id}" if incidents else None,
        "position_usd": abs(last["position_btc"] * last["price"]) if last else 0.0,
        "exposure_cap": core.mandate.max_exposure_usd, "dots": dots,
        "last_seen": agent_events[-1].ts.strftime("%H:%M:%S") if agent_events else None,
        "initials": initials(core.mandate.agent_id),
    }


def day_strip(events: list[Event], count: int = 13, today: date | None = None) -> list[dict]:
    latest = max((e.ts for e in events), default=None)
    end = latest.astimezone(timezone.utc).date() if latest else (today or datetime.now(timezone.utc).date())
    days = [end - timedelta(days=count - 1 - i) for i in range(count)]
    per = {d: [0, 0] for d in days}
    for e in events:
        d = e.ts.astimezone(timezone.utc).date()
        if d in per:
            per[d][0] += 1
            per[d][1] += e.type == "alert"
    return [{"date": d.isoformat(), "day": f"{d.day:02d}", "weekday": d.strftime("%a"), "events": per[d][0],
             "alerts": per[d][1]} for d in days]


def _money(v: float) -> str:
    return f"${v / 1000:g}k" if v >= 1000 else f"${v:g}"


def _nice_top(v: float) -> float:
    for step in (1000, 2000, 2500, 5000, 10000, 20000, 25000, 50000, 100000, 250000, 500000, 1000000):
        if v <= step * 1.0 and step >= v:
            return step
    return v


def exposure_chart(events_by_agent: dict[str, list[Event]], caps: dict[str, float], day: str) -> dict | None:
    """Total position value across the chosen agents on one UTC day, stepped like the log, against their combined cap."""
    def on_day(e: Event) -> bool:
        return e.ts.astimezone(timezone.utc).date().isoformat() == day

    series: dict[str, list[tuple[datetime, float]]] = {}
    for agent, events in events_by_agent.items():
        pts = [(e.ts, abs(e.payload["position_btc"] * e.payload["price"])) for e in events
               if e.type == "position_snapshot" and on_day(e)]
        if pts:
            series[agent] = pts
    if not series:
        return None
    every = [e for ev in events_by_agent.values() for e in ev if on_day(e)]
    t0 = min(ts for pts in series.values() for ts, _ in pts)
    t1 = max(e.ts for e in every)
    if t1 <= t0:
        t1 = t0 + timedelta(seconds=60)
    span = (t1 - t0).total_seconds()

    def x_of(ts: datetime) -> float:
        return round(LEFT + (ts - t0).total_seconds() / span * (RIGHT - LEFT), 1)

    totals = []
    for i in range(BUCKETS + 1):
        at = t0 + timedelta(seconds=span * i / BUCKETS)
        total = 0.0
        for pts in series.values():
            seen = [v for ts, v in pts if ts <= at]
            total += seen[-1] if seen else pts[0][1]
        totals.append(total)
    cap = sum(caps[a] for a in series)
    top = _nice_top(max(cap, max(totals)) * 1.1)

    def y_of(v: float) -> float:
        return round(FLOOR - v / top * (FLOOR - TOP), 1)

    xs = [x_of(t0 + timedelta(seconds=span * i / BUCKETS)) for i in range(BUCKETS + 1)]
    line = f"M{xs[0]},{y_of(totals[0])}" + "".join(f" H{xs[i]} V{y_of(totals[i])}" for i in range(1, len(xs)))
    stamp = "%H:%M:%S" if span < 600 else "%H:%M"
    pad = lambda f: (t0 + timedelta(seconds=span * f)).strftime(stamp)  # noqa: E731
    return {
        "line": line, "area": f"{line} V{FLOOR} H{xs[0]} Z",
        "cap_y": y_of(cap), "floor_y": FLOOR, "left": LEFT, "right": RIGHT,
        "y_labels": [{"y": y_of(v), "text": _money(v)} for v in (0, top / 2, top)],
        "x_labels": [{"x": round(LEFT + f * (RIGHT - LEFT), 1), "text": pad(f)} for f in (0, .25, .5, .75, 1)],
        "alert_marks": [x_of(e.ts) for e in every if e.type == "alert"],
        "order_marks": [x_of(e.ts) for e in every if e.type == "order_intent" and e.payload["forwarded"]],
        "cap_label": _money(cap), "width": W, "height": H,
    }
