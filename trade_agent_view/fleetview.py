"""What the overview and agent pages show: per-agent cards, the day strip and the exposure chart."""
from __future__ import annotations

import math

from bisect import bisect_left, bisect_right
from collections import deque
from datetime import date, datetime, timedelta, timezone

from .core import RecorderCore
from .activity import _row, tail_of
from .coins import SIGNS, held_value
from .events import Event
from .present import Describer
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
    # An MCP-only agent logs nothing itself: its calls through the proxy are its sign of life.
    last_agent = next((e for e in reversed(events) if e.source in ("agent", "proxy")), None)
    last_snap = next((e for e in reversed(events) if e.type == "position_snapshot"), None)
    active = [i for i in incidents if (now - i.alerts[-1].ts).total_seconds() <= core.settings.incident_window_s]
    if not (status["recording"] and status["venue_reachable"] and status["chain_ok"]):
        state = "down"
    elif active:
        state = "alerting"
    elif last_agent is None:
        state = "waiting"
    elif (now - last_agent.ts).total_seconds() > core.settings.quiet_s:
        state = "silent"
    else:
        state = "ok"
    problem = ("Not recording" if not status["recording"]
               else f"Log tampered at event {status['chain_bad_seq']}" if not status["chain_ok"]
               else "Exchange unreachable: not watching" if not status["venue_reachable"]
               else f"No word from the agent since {last_agent.ts:%H:%M:%S}" if state == "silent"
               else "Waiting for the agent's first event" if state == "waiting" else None)
    recent: deque = deque(maxlen=60)
    total = orders = alerts = 0
    for e in events:  # one pass: counts, and the latest sixty marks for the dots
        t = e.type
        if t == "decision":
            recent.append("decision")
        elif t == "order_intent":
            recent.append("order")
            orders += e.payload["forwarded"]
        elif t == "alert":
            recent.append("alert")
            alerts += 1
        else:
            continue
        total += 1
    pulse = max((e.seq for e in events if e.source in ("agent", "proxy") or e.type == "alert"), default=0)
    last = last_snap.payload if last_snap else None
    return {
        "id": core.mandate.agent_id, "state": state, "problem": problem, "fault": status["fault"],
        "orders_sent": orders, "alerts": alerts, "incidents": len(incidents),
        "incident_link": f"/agents/{core.mandate.agent_id}/incidents/{incidents[-1].id}" if incidents else None,
        "position_usd": held_value(last) if last else 0.0, "currency": core.mandate.currency,
        "exposure_cap": core.mandate.max_exposure_usd, "dots": [{"kind": k} for k in recent], "dots_total": total, "pulse": pulse,
        "last_seen": last_agent.ts.strftime("%H:%M:%S") if last_agent else None,
        "initials": initials(core.mandate.agent_id),
    }


def _span(events: list[Event], start: datetime, end: datetime) -> tuple[int, int]:
    return bisect_left(events, start, key=lambda e: e.ts), bisect_left(events, end, key=lambda e: e.ts)


def day_strip(logs: list[list[Event]], count: int = 13, today: date | None = None) -> list[dict]:
    """One tile per day for the latest `count` days. `logs` are per-agent event lists, each in time order."""
    latest = max((log[-1].ts for log in logs if log), default=None)
    end = latest.astimezone(timezone.utc).date() if latest else (today or datetime.now(timezone.utc).date())
    out = []
    for i in range(count):
        d = end - timedelta(days=count - 1 - i)
        start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        events = alerts = 0
        for log in logs:
            lo, hi = _span(log, start, start + timedelta(days=1))
            events += hi - lo
            alerts += sum(e.type == "alert" for e in log[lo:hi])
        out.append({"date": d.isoformat(), "day": f"{d.day:02d}", "weekday": d.strftime("%a"), "events": events,
                    "alerts": alerts})
    return out


def _money(v: float, currency: str = "USD") -> str:
    sign = SIGNS.get(currency, f"{currency} ")
    return f"{sign}{v / 1000:g}k" if v >= 1000 else f"{sign}{v:g}"


def _nice_top(v: float) -> float:
    """The first of 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 (times a power of ten) at or above v."""
    if v <= 0:
        return 10
    power = 10 ** math.floor(math.log10(v))
    return next(m * power for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if m * power >= v - 1e-9)


def _scale(high: float, cap: float) -> float:
    """Scale to the line; the cap joins the scale only when the line comes near it, so a small position is not flat."""
    if high > 0 and cap > high * 1.6:
        return _nice_top(high * 1.18)
    return _nice_top(max(high, cap) * 1.1) if max(high, cap) > 0 else 10


def exposure_chart(events_by_agent: dict[str, list[Event]], caps: dict[str, float], day: str,
                   currency: str = "USD") -> dict | None:
    """Total position value across the chosen agents on one UTC day, stepped like the log, against their combined cap."""
    d0 = date.fromisoformat(day)
    start = datetime(d0.year, d0.month, d0.day, tzinfo=timezone.utc)
    sliced = {}
    for agent, events in events_by_agent.items():
        lo, hi = _span(events, start, start + timedelta(days=1))
        sliced[agent] = events[lo:hi]
    series: dict[str, list[tuple[datetime, float]]] = {}
    for agent, events in sliced.items():
        pts = [(e.ts, held_value(e.payload)) for e in events
               if e.type == "position_snapshot"]
        if pts:
            series[agent] = pts
    if not series:
        return None
    every = [e for ev in sliced.values() for e in ev]
    t0 = min(ts for pts in series.values() for ts, _ in pts)
    t1 = max(e.ts for e in every)
    if t1 <= t0:
        t1 = t0 + timedelta(seconds=60)
    span = (t1 - t0).total_seconds()

    def x_of(ts: datetime) -> float:
        return round(LEFT + (ts - t0).total_seconds() / span * (RIGHT - LEFT), 1)

    totals = [0.0] * (BUCKETS + 1)
    for pts in series.values():  # forward-fill each agent's readings onto the buckets, one pass each
        j = 0
        for i in range(BUCKETS + 1):
            at = t0 + timedelta(seconds=span * i / BUCKETS)
            while j + 1 < len(pts) and pts[j + 1][0] <= at:
                j += 1
            totals[i] += pts[j][1]
    cap = sum(caps[a] for a in series)
    top = _scale(max(totals), cap)

    def y_of(v: float) -> float:
        return round(FLOOR - v / top * (FLOOR - TOP), 1)

    xs = [x_of(t0 + timedelta(seconds=span * i / BUCKETS)) for i in range(BUCKETS + 1)]
    line = f"M{xs[0]},{y_of(totals[0])}" + "".join(f" H{xs[i]} V{y_of(totals[i])}" for i in range(1, len(xs)))
    stamp = "%H:%M:%S" if span < 600 else "%H:%M"
    pad = lambda f: (t0 + timedelta(seconds=span * f)).strftime(stamp)  # noqa: E731
    return {
        "line": line, "area": f"{line} V{FLOOR} H{xs[0]} Z",
        "cap_y": y_of(cap) if cap <= top else None, "top_y": TOP, "floor_y": FLOOR, "left": LEFT, "right": RIGHT,
        "y_labels": [{"y": y_of(v), "text": _money(v, currency)} for v in (0, top / 2, top)],
        "x_labels": [{"x": round(LEFT + f * (RIGHT - LEFT), 1), "text": pad(f)} for f in (0, .25, .5, .75, 1)],
        "alert_marks": [x_of(e.ts) for e in every if e.type == "alert"],
        "order_marks": [x_of(e.ts) for e in every if e.type == "order_intent" and e.payload["forwarded"]],
        "cap_label": _money(cap, currency), "width": W, "height": H,
    }


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def live_data(events_by_agent: dict[str, list[Event]], caps: dict[str, float], now: datetime,
              window_s: int = 900, currency: str = "USD") -> dict:
    """What the scrolling live chart draws: for each agent, exposure only where it changed, plus orders and alerts."""
    cut = now - timedelta(seconds=window_s)
    agents = []
    for index, (agent_id, events) in enumerate(events_by_agent.items()):
        lo, hi = _span(events, cut, now + timedelta(microseconds=1))
        inside_events = events[lo:hi]
        inside = [(e.ts, held_value(e.payload))
                  for e in inside_events if e.type == "position_snapshot"]
        before = next(((e.ts, held_value(e.payload)) for e in reversed(events[:lo])
                       if e.type == "position_snapshot"), None)
        snaps = ([before] if before else []) + inside
        kept: list[list] = []
        for ts, usd in snaps:
            usd = round(usd, 2)
            if not kept or kept[-1][1] != usd:
                kept.append([_ms(ts), usd])
        if inside and kept and kept[-1][0] != _ms(inside[-1][0]):
            kept.append([_ms(inside[-1][0]), kept[-1][1]])  # the newest reading, so the line reaches the present

        def held(at: datetime) -> float:
            i = bisect_right(snaps, at, key=lambda s: s[0])
            return snaps[i - 1][1] if i else 0.0

        agents.append({
            "id": agent_id, "initials": initials(agent_id), "index": index, "cap": caps[agent_id], "points": kept,
            "orders": [[_ms(e.ts), round(held(e.ts), 2)] for e in inside_events
                       if e.type == "order_intent" and e.payload["forwarded"]],
            "alerts": [_ms(e.ts) for e in inside_events if e.type == "alert"],
        })
    return {"now_ms": _ms(now), "window_s": window_s, "agents": agents, "sign": SIGNS.get(currency, f"{currency} ")}


FEED_KINDS = {"Decision", "Order", "Venue", "Fault"}


def live_feed(events_by_agent: dict[str, list[Event]], limit: int = 14, scan: int = 4000) -> list[dict]:
    """The latest things that happened across all agents, newest first. Holds, reads and beliefs are left out.
    Only the latest `scan` events of each agent are looked at."""
    items = []
    for agent_id, events in events_by_agent.items():
        d = Describer(events)
        for e in tail_of(events, scan, d):
            if e.type == "position_snapshot":
                d.see(e.payload)
                continue
            if e.type == "decision" and e.payload.get("action") == "hold":
                continue
            row = _row(d, e, 30)
            if row is None or (row["kind"].split(" (")[0] not in FEED_KINDS and e.type != "alert"):
                continue
            tone = "alert" if e.type == "alert" else {"Decision": "agent", "Order": "proxy", "Venue": "venue"}.get(
                row["kind"], "system")
            items.append({"key": f"{agent_id}:{e.seq}", "agent": agent_id, "initials": initials(agent_id),
                          "time": row["time"], "kind": row["kind"], "text": row["text"], "tone": tone,
                          "sort": [e.ts.isoformat(), e.seq, agent_id]})
    items.sort(key=lambda i: i["sort"], reverse=True)
    return items[:limit]
