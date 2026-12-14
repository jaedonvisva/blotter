"""The immediate answer to "what is this agent doing right now?", in plain words. Derived from the log."""
from __future__ import annotations

from datetime import datetime

from .activity import _decision_title, data_age, model_of
from .coins import held_value
from .config import Mandate
from .events import Event
from .present import Describer


def ago(now: datetime, then: datetime) -> str:
    s = max(0, int((now - then).total_seconds()))
    return f"{s}s ago" if s < 90 else f"{s // 60}m ago" if s < 5400 else f"{s // 3600}h ago"


def _model_text(payload: dict) -> str | None:
    m = model_of(payload)
    return f"{m['name']} {m['version']}".strip() if m and m["version"] else (m["name"] if m else None)


def _latest(events: list[Event], *types: str, source: str | None = None) -> Event | None:
    return next((e for e in reversed(events) if e.type in types and source in (None, e.source)), None)


def now_panel(events: list[Event], mandate: Mandate, now: datetime, card: dict) -> dict:
    snap, belief = _latest(events, "position_snapshot"), _latest(events, "belief")
    decision, alert = _latest(events, "decision"), _latest(events, "alert")
    d = Describer(events)
    if snap:
        d.see(snap.payload)
    held = held_value(snap.payload) if snap else 0.0
    exchange = {"position": d.position(snap.payload), "orders": d.open_orders(snap.payload["open_orders"])} if snap else None
    agent = ({"position": d.money(abs(belief.payload["position_btc"] * d.price)),
              "orders": d.open_orders(belief.payload["open_orders"])} if belief and snap else None)
    match = None
    if agent and exchange:
        match = (abs(belief.payload["position_btc"] - snap.payload["position_btc"]) * d.price < 1
                 and len(belief.payload["open_orders"]) == len(snap.payload["open_orders"]))
    last = None
    if decision:
        age = data_age(decision)
        last = {"title": _decision_title(decision, d), "why": decision.payload.get("why", ""),
                "ago": ago(now, decision.ts), "stale": age is not None and age >= mandate.max_input_age_seconds,
                "data_age": age, "model": _model_text(decision.payload)}

    if card["state"] == "alerting" and alert:
        reason = alert.payload.get("reason", "")
        if match is False:
            said = "was told it holds" if belief.payload.get("inferred") else "believes"
            headline = f"The agent {said} {agent['position']} ({agent['orders']}), but the exchange shows " \
                       f"{exchange['position']} ({exchange['orders']})."
        elif last and last["stale"]:
            headline = f"The agent is deciding on market data that is {last['data_age']:.0f}s old " \
                       f"(its limit is {mandate.max_input_age_seconds:.0f}s)."
        else:
            headline = alert.payload["detail"]
        tone = "alert"
    elif card["problem"]:
        headline, tone = card["problem"], "alert" if card["state"] == "down" else "quiet"
    else:
        holding = f"Holding {exchange['position']}" if exchange and held >= 1 else "Not holding anything"
        headline = f"{holding}." + (f" Last decision {last['ago']}: {last['title'].lower()}." if last else "")
        tone = "ok"
    return {"headline": headline, "tone": tone, "agent": agent, "exchange": exchange, "match": match,
            "told": bool(belief and belief.payload.get("inferred")), "last_decision": last, "price": d.money(d.price) if snap and d.price else None}
