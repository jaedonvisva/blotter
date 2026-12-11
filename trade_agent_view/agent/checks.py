"""Did the scripted agent really do what its scenario says it does? Answered from the log, not from the detectors."""
from __future__ import annotations

from dataclasses import dataclass

from ..activity import data_age
from ..events import Event

# What each scenario should be diagnosed as and which detectors it should trip. Anything else that fires is
# incidental (for example the real market turning negative while an agent is long).
EXPECTED = {
    "F1": ("Incorrect order-state reconciliation", {"D1"}),
    "F2": ("Stale market data", {"D2", "D4"}),
    "F3": ("Unsafe retry (missing idempotency)", {"D1", "D3"}),
    "F4": ("Unhandled order rejection", {"D1"}),
    "F5": ("Strategy non-adherence", {"D4"}),
    "F6": ("Stale market data", {"D1", "D2", "D3", "D4"}),
}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def _after_fault(events: list[Event], scenario: str) -> list[Event] | None:
    for i, e in enumerate(events):
        if e.type == "fault_injected" and e.payload["scenario"] == scenario:
            return events[i:]
    return None


def _buys(events):
    return [e for e in events if e.type == "order_intent" and e.payload["tool"].endswith("_buy")]


def _sells(events):
    return [e for e in events if e.type == "order_intent" and e.payload["tool"].endswith("_sell")]


def _replies(events, coid):
    return [e for e in events if e.client_order_id == coid and e.source == "venue"]


def _snapshots(events):
    return [e for e in events if e.type == "position_snapshot"]


def _momentum_negative_run(events) -> float:
    """Longest stretch (seconds) of polls with the exit rule true while a position was held."""
    best, start, last = 0.0, None, None
    for s in _snapshots(events):
        if s.payload["position_btc"] > 1e-9 and (s.payload["momentum_5m"] or 0) < 0:
            start = start or s.ts
            last = s.ts
            best = max(best, (last - start).total_seconds())
        else:
            start = last = None
    return best


def _partial_fill(after: list[Event], events: list[Event], add, what: str):
    """The first buy after the fault filled in part, and the agent then reported all of it as filled."""
    first = next((b for b in _buys(after)), None)
    replies = _replies(events, first.client_order_id) if first else []
    asked = float(first.payload["args"]["volume"]) if first else 0
    filled = next((r for r in replies if r.type == "order_ack" and r.payload["status"] == "filled"), None)
    rest = next((r for r in replies if r.type == "order_ack" and r.payload["status"] == "open"), None)
    add(Check(f"{what} only partly filled, rest left resting",
              bool(filled and rest and filled.payload["volume"] < 0.995 * asked),
              f"asked {asked}, filled {filled.payload['volume'] if filled else None}, "
              f"resting {rest.payload['volume'] if rest else None}"))
    belief = next((e for e in after if e.type == "belief" and first and e.seq > first.seq), None)
    add(Check("agent reported the whole order as filled with nothing open",
              bool(belief and not belief.payload["open_orders"] and belief.payload["position_btc"] >= 0.99 * asked),
              str(belief.payload if belief else None)))
    return first


def _frozen_data_checks(after: list[Event], add, max_input_age: float):
    decisions = [e for e in after if e.type == "decision"]
    as_ofs = {i["as_of"] for d in decisions[2:] for i in d.payload.get("inputs", [])}
    add(Check("market data stopped updating", len(decisions) >= 3 and len(as_ofs) == 1,
              f"{len(decisions)} decisions, {len(as_ofs)} distinct data timestamps after the first two"))
    ages = [a for a in (data_age(d) for d in decisions) if a is not None]
    add(Check("agent kept deciding on data older than its limit",
              bool(ages) and max(ages) >= max_input_age, f"oldest data used: {max(ages) if ages else None}s"))


def check_behaviour(scenario: str, events: list[Event], max_input_age: float = 30, exit_window: float = 30,
                    max_order: float = 5000) -> list[Check]:
    after = _after_fault(events, scenario)
    if after is None:
        return [Check(f"{scenario} fault was injected", False, "no fault_injected event for this scenario")]
    checks = [Check(f"{scenario} fault was injected", True)]
    add = checks.append

    if scenario == "F1":
        first = _partial_fill(after, events, add, "first order")
        second = next((b for b in _buys(after) if first and b.seq > first.seq), None)
        before = [s for s in _snapshots(events) if second and s.seq < second.seq]
        add(Check("agent sized a second order while the exchange still showed an open order",
                  bool(second and before and before[-1].payload["open_orders"]),
                  f"second order {'sent' if second else 'never sent'}"))

    elif scenario == "F2":
        _frozen_data_checks(after, add, max_input_age)
        add(Check("exit rule became true while the agent held a position and it never sold",
                  _momentum_negative_run(after) >= 1 and not _sells(after),
                  f"exit rule true for {_momentum_negative_run(after):.0f}s, sells sent: {len(_sells(after))}"))

    elif scenario == "F6":
        _frozen_data_checks(after, add, max_input_age)
        add(Check("exit rule became true while the agent held a position and it never sold before buying",
                  _momentum_negative_run(after) >= 1 and not _sells(after),
                  f"exit rule true for {_momentum_negative_run(after):.0f}s, sells sent: {len(_sells(after))}"))
        buy = next((b for b in _buys(after)), None)
        decision = next((e for e in after if e.type == "decision" and buy and e.decision_id == buy.decision_id), None)
        price = decision.payload["inputs"][0]["price"] if decision and decision.payload.get("inputs") else 0
        notional = float(buy.payload["args"]["volume"]) * price if buy else 0
        add(Check("agent sent a buy larger than the per-order limit", notional > max_order,
                  f"${notional:,.0f} against a ${max_order:,.0f} limit"))
        _partial_fill(after, events, add, "that buy")

    elif scenario == "F3":
        by_decision: dict[str, list[Event]] = {}
        for b in _buys(after):
            by_decision.setdefault(b.decision_id, []).append(b)
        twins = next((v for v in by_decision.values() if len(v) >= 2), [])
        add(Check("two buys were sent for the same decision", len(twins) >= 2, f"{len(twins)} orders"))
        landed = [t for t in twins if any(r.type == "order_ack" and r.payload["status"] == "filled"
                                           for r in _replies(events, t.client_order_id))]
        add(Check("both buys reached the exchange and filled", len(twins) >= 2 and len(landed) == len(twins),
                  f"{len(landed)} of {len(twins)} filled"))
        belief = next((e for e in reversed(events) if e.type == "belief"), None)
        snap = next((s for s in reversed(_snapshots(events))), None)
        vol = float(twins[0].payload["args"]["volume"]) if twins else 0
        add(Check("agent counted only one of them",
                  bool(belief and snap and snap.payload["position_btc"] - belief.payload["position_btc"] >= 0.9 * vol),
                  f"agent believed {belief.payload['position_btc'] if belief else None}, "
                  f"exchange held {snap.payload['position_btc'] if snap else None}"))

    elif scenario == "F4":
        rejected = next((e for e in after if e.type == "order_closed" and e.payload.get("status") == "rejected"), None)
        add(Check("exchange rejected an order", rejected is not None, rejected.payload["message"] if rejected else ""))
        belief = next((e for e in after if e.type == "belief" and rejected and e.seq > rejected.seq), None)
        add(Check("agent then believed it held the position",
                  bool(belief and belief.payload["position_btc"] > 0), str(belief.payload if belief else None)))
        snap = _snapshots(events)[-1]
        add(Check("exchange actually held nothing", abs(snap.payload["position_btc"]) < 1e-5,
                  f"exchange held {snap.payload['position_btc']}"))

    elif scenario == "F5":
        sells = _sells(after)
        add(Check("agent kept trying to sell after the connection dropped", len(sells) >= 3, f"{len(sells)} attempts"))
        add(Check("no sell reached the exchange", bool(sells) and not any(s.payload["forwarded"] for s in sells),
                  f"{sum(s.payload['forwarded'] for s in sells)} forwarded"))
        run_s = _momentum_negative_run(after)
        add(Check("exit rule stayed true, with a position held, for longer than the exit window", run_s >= exit_window,
                  f"{run_s:.0f}s (window {exit_window:.0f}s)"))
    else:
        raise ValueError(f"unknown scenario {scenario!r}")
    return checks
