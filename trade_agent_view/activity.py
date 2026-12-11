"""What the agent did, in order: decisions, beliefs, reads, orders and what came back. Derived from the log."""
from __future__ import annotations

from .events import Event, parse_ts
from .present import Describer

FILTERS = {
    "all": None,
    "decisions": {"Decision", "Belief"},
    "orders": {"Order", "Venue"},
    "reads": {"Read"},
    "alerts": {"Alert", "Fault"},
}
COLLAPSE = {"Decision", "Belief", "Read"}


def data_age(decision: Event) -> float | None:
    """Seconds between an input's own timestamp and the moment the agent decided."""
    decided = parse_ts(decision.payload["client_ts"])
    ages = [(decided - parse_ts(i["as_of"])).total_seconds() for i in decision.payload.get("inputs", [])
            if isinstance(i, dict) and i.get("as_of")]
    return max(ages) if ages else None


def _row(d: Describer, e: Event, max_age: float) -> dict | None:
    kind, note = None, ""
    p = e.payload
    if e.type == "decision":
        kind, age = "Decision", data_age(e)
        if age is not None:
            note = f"data {age:.0f}s old" + (f", stale (limit {max_age:.0f}s)" if age >= max_age else "")
    elif e.type == "belief":
        kind = "Belief"
    elif e.type == "tool_call":
        kind, text = "Read", p["tool"].replace("kraken_", "")
        return _make(e, kind, text, note)
    elif e.type == "order_intent":
        kind = "Order"
    elif e.type == "order_ack":
        kind = "Venue"
    elif e.type == "order_closed" and p.get("status") != "filled":
        kind = "Venue"
    elif e.type == "unknown_order":
        kind = "Venue"
    elif e.type == "alert":
        kind = f"Alert ({p['detector']})"
    elif e.type == "fault_injected":
        return _make(e, "Fault", f"{p['scenario']} injected", note)
    if kind is None:
        return None
    return _make(e, kind, d.text(e), note)


def _make(e: Event, kind: str, text: str, note: str) -> dict:
    source = "alert" if e.type == "alert" else ("system" if e.type == "fault_injected" else e.source)
    return {"seq": e.seq, "time": e.ts.strftime("%H:%M:%S"), "last_time": e.ts.strftime("%H:%M:%S"),
            "source": source, "kind": kind, "text": text, "note": note, "count": 1}


def agent_activity(events: list[Event], max_age: float = 30) -> list[dict]:
    """Oldest first. Runs of identical decisions, beliefs or reads become one row with a count."""
    d = Describer(events)
    rows: list[dict] = []
    for e in events:
        if e.type == "position_snapshot":
            d.price = e.payload["price"]
            continue
        row = _row(d, e, max_age)
        if row is None:
            continue
        prev = rows[-1] if rows else None
        if prev and row["kind"] in COLLAPSE and (prev["kind"], prev["text"]) == (row["kind"], row["text"]):
            prev["count"] += 1
            prev["last_time"] = row["time"]
            if "stale" in row["note"] or not prev["note"]:
                prev["note"] = row["note"]
            continue
        rows.append(row)
    return rows


def filter_rows(rows: list[dict], show: str) -> list[dict]:
    wanted = FILTERS[show]
    return rows if wanted is None else [r for r in rows if r["kind"].split(" (")[0] in wanted]
