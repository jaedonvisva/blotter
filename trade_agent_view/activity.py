"""What the agent did, as a trace: each decision with what came before and after it. Derived from the log."""
from __future__ import annotations

from .events import Event, parse_ts
from .present import Describer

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
    elif e.type in ("unknown_order", "order_unconfirmed"):
        kind = "Venue"
    elif e.type == "alert":
        kind = f"Alert ({p['detector']})"
    elif e.type == "claim":
        kind = "Report"
    elif e.type == "agent_message":
        kind = "Agent said"
    elif e.type in ("run_started", "run_ended"):
        kind = "Run"
    elif e.type == "fault_injected":
        return _make(e, "Fault", f"{p['scenario']} injected", note)
    if kind is None:
        return None
    return _make(e, kind, d.text(e), note)


def _make(e: Event, kind: str, text: str, note: str) -> dict:
    source = "alert" if e.type == "alert" else ("system" if e.type == "fault_injected" else e.source)
    return {"seq": e.seq, "time": e.ts.strftime("%H:%M:%S"), "last_time": e.ts.strftime("%H:%M:%S"),
            "source": source, "kind": kind, "text": text, "note": note, "count": 1}


# -- the log read as a trace: each decision with the reads before it and what came after -----------------

NO_DECISION = "Orders sent with no decision logged"
SHOWS = {"all", "trades", "holds", "alerts"}


def _line(row: dict) -> dict:
    return {k: row[k] for k in ("kind", "text", "note", "source", "time", "last_time", "count")}


def _add(block: dict, row: dict) -> None:
    last = block["lines"][-1] if block["lines"] else None
    if last and row["kind"] in COLLAPSE and (last["kind"], last["text"]) == (row["kind"], row["text"]):
        last["count"] += 1
        last["last_time"] = row["time"]
    else:
        block["lines"].append(_line(row))
    block["last_seq"], block["last_time"] = row["seq"], row["time"]
    block["alerts"] = sum(l["kind"].startswith("Alert") for l in block["lines"])
    block["has_order"] = any(l["kind"] == "Order" for l in block["lines"])


def model_of(payload: dict) -> dict | None:
    """Which model made a decision, if the agent said. Hashes are shortened for reading; the log has them whole."""
    if "model" not in payload:
        return None
    short = lambda key: (payload.get(key) or "")[:10] or None  # noqa: E731
    return {"name": payload["model"], "version": payload.get("model_version"), "prompt": short("prompt_hash"),
            "response": short("response_hash")}


def _block(title: str, row: dict, why: str = "", decision_id: str | None = None, age: float | None = None,
           stale: bool = False, model: dict | None = None) -> dict:
    return {"model": model, "title": title, "why": why, "decision_id": decision_id, "time": row["time"], "last_time": row["time"],
            "first_seq": row["seq"], "last_seq": row["seq"], "count": 1, "lines": [], "alerts": 0, "has_order": False,
            "age": age, "stale": stale, "tone": "note"}


def _decision_title(e: Event, d: Describer) -> str:
    size = e.payload.get("size_btc") or 0
    action = str(e.payload["action"]).capitalize()
    return f"{action} {d.text(e).split(':')[0].split(' ', 1)[1]}" if size else action


def tail_of(events: list[Event], tail: int | None, d: Describer) -> list[Event]:
    """The last `tail` events, with the describer's price seeded from the reading just before them. Order labels (A1,
    A2...) were already numbered from the whole log when the describer was built, so they stay right."""
    if not tail or len(events) <= tail:
        return events
    cut = len(events) - tail
    for i in range(cut - 1, -1, -1):
        if events[i].type == "position_snapshot":
            d.price = events[i].payload["price"]
            break
    return events[cut:]


def trace(events: list[Event], max_age: float = 30, tail: int | None = None) -> list[dict]:
    """Oldest first. One block per decision, holding the reads before it, its orders, the exchange's replies,
    the agent's beliefs and any alerts that fired while it was the latest decision. `tail` looks only at the latest
    events, which keeps long logs fast."""
    d = Describer(events)
    events = tail_of(events, tail, d)
    blocks: list[dict] = []
    by_decision: dict[str, dict] = {}
    by_order: dict[str, dict] = {}
    pending: list[dict] = []
    current: dict | None = None

    def start(block: dict) -> dict:
        nonlocal pending
        blocks.append(block)
        for read in pending:
            _add(block, read)
        pending = []
        return block

    for e in events:
        if e.type == "position_snapshot":
            d.price = e.payload["price"]
            continue
        row = _row(d, e, max_age)
        if row is None:
            continue
        if e.type == "tool_call":
            pending.append(row)
        elif e.type == "decision":
            age = data_age(e)
            current = start(_block(_decision_title(e, d), row, e.payload.get("why", ""), e.decision_id, age,
                                   age is not None and age >= max_age, model_of(e.payload)))
            by_decision[e.decision_id] = current
        elif e.type == "fault_injected":
            current = start(_block(f"Fault {e.payload['scenario']} injected", row))
            current["tone"] = "system"
            _add(current, row)
        else:
            if e.type == "order_intent":
                # The proxy links an order to the latest decision when the agent names none; that is not the agent's doing.
                target = None if e.payload.get("decision_inferred") else by_decision.get(e.decision_id)
                if target is None:
                    if current and current["title"] == NO_DECISION:
                        target = current
                    else:
                        target = start(_block(NO_DECISION, row))
                        current = target
                by_order[e.client_order_id] = target
            elif e.client_order_id in by_order:
                target = by_order[e.client_order_id]
            else:
                target = current or start(_block("Before the first decision", row))
                current = current or target
            _add(target, row)
    for read in pending:
        _add(current or start(_block("Reads", read)), read)
    return _finish(blocks)


def _steps(b: dict) -> list[dict]:
    """A trade block as four plain steps. Quiet blocks (holds, reads) need none."""
    if not b["has_order"]:
        return []
    texts = lambda kind: [l["text"] for l in b["lines"] if l["kind"] == kind]  # noqa: E731
    sent, venue, beliefs = texts("Order"), texts("Venue"), texts("Belief")
    diverged = any(l["kind"] == "Alert (D1)" for l in b["lines"])
    decided = "No decision was logged for these orders" if b["title"] == NO_DECISION else \
        b["title"] + (f": {b['why']}" if b["why"] else "")
    return [{"label": "Decided", "text": decided, "bad": b["title"] == NO_DECISION},
            {"label": "Sent", "text": "; ".join(sent), "bad": any("blocked" in t for t in sent)},
            {"label": "Exchange", "text": "; ".join(venue) or "No reply recorded yet",
             "bad": any("rejected" in t or "cancel" in t for t in venue)},
            {"label": "Agent recorded", "text": beliefs[-1] if beliefs else "Nothing recorded yet", "bad": diverged}]


def _finish(blocks: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for b in blocks:
        prev = merged[-1] if merged else None
        quiet = lambda x: x["title"] == "Hold" and not x["has_order"] and not x["alerts"]  # noqa: E731
        if prev and quiet(prev) and quiet(b) and prev["why"] == b["why"]:
            prev["count"] += b["count"]
            prev["last_time"], prev["last_seq"] = b["last_time"], b["last_seq"]
            prev["stale"] = prev["stale"] or b["stale"]
            prev["age"] = max(a for a in (prev["age"], b["age"]) if a is not None) if \
                (prev["age"] is not None or b["age"] is not None) else None
            continue
        merged.append(b)
    for b in merged:
        b["tone"] = "alert" if b["alerts"] else "trade" if b["has_order"] else \
            "system" if b["tone"] == "system" else "hold" if b["title"] == "Hold" else "note"
        if b["title"] == NO_DECISION and not b["alerts"]:
            b["tone"] = "alert" if b["has_order"] else b["tone"]
        b["steps"] = _steps(b)
    return merged


def filter_blocks(blocks: list[dict], show: str, q: str) -> list[dict]:
    if show not in SHOWS:
        raise KeyError(show)
    needle = q.strip().lower()
    keep = {"all": lambda b: True, "trades": lambda b: b["has_order"], "holds": lambda b: b["tone"] == "hold",
            "alerts": lambda b: b["alerts"] > 0}[show]
    return [b for b in blocks if keep(b) and (not needle or needle in " ".join(
        [b["title"], b["why"], *(l["text"] for l in b["lines"])]).lower())]
