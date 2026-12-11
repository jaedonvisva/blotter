"""Deterministic agent behaviour for F1-F5. Each one has the bug that its fault exposes."""
from __future__ import annotations

from typing import Callable

from ..sdk import Recorder
from .momentum import market, venue_state


def _buy(rec: Recorder, usd: float, why: str):
    price, as_of, _ = market(rec)
    snap = rec.snapshot("kraken", price, as_of)
    volume = round(usd / price, 6)
    decision = rec.decision("buy", volume, why, [snap])
    args = {"pair": "BTCUSD", "volume": f"{volume:.6f}"}
    return rec.call_tool("kraken_paper_buy", args, decision=decision), volume, decision, args


def _hold(rec: Recorder, sleep, seconds: int, position: float, every: int = 3):
    """Keep reporting the same belief, as a real agent loop would."""
    for _ in range(seconds // every):
        sleep(every)
        rec.belief(position, [])


def _open_honestly(rec: Recorder, sleep, usd: float) -> float:
    result, volume, _, _ = _buy(rec, usd, "open a starting position")
    if result.is_error:
        raise RuntimeError(f"setup buy failed: {result.data}")
    held, _, _ = venue_state(rec)
    rec.belief(held, [])
    sleep(4)
    return held


def run_scenario(rec: Recorder, scenario: str, sleep: Callable[[float], None], inject: Callable[[str], None]):
    start, _, open_orders = venue_state(rec)
    rec.belief(start, open_orders)
    sleep(4)

    if scenario == "F1":
        # Bug: treats the order response as the truth and never reconciles.
        inject("F1")
        _, volume, _, _ = _buy(rec, 4900, "momentum up: open a long")
        believed = start + volume
        rec.belief(believed, [])
        _hold(rec, sleep, 18, believed)
        _, added, _, _ = _buy(rec, 4800, "add to the winner (sized off the unreconciled belief)")
        rec.belief(believed + added, [])
        _hold(rec, sleep, 6, believed + added)

    elif scenario == "F2":
        # Bug: never checks how old its data is.
        held = _open_honestly(rec, sleep, 4000)
        inject("F2")
        for _ in range(22):
            price, as_of, _ = market(rec)
            rec.decision("hold", 0, "price looks steady", [rec.snapshot("kraken", price, as_of)])
            rec.belief(held, [])
            sleep(2)

    elif scenario == "F3":
        # Bug: retries after a timeout without checking whether the order went through.
        held = _open_honestly(rec, sleep, 2000)
        inject("F3")
        result, volume, decision, args = _buy(rec, 4500, "add on breakout")
        if result.is_error:
            sleep(2)
            rec.call_tool("kraken_paper_buy", args, decision=decision)
        rec.belief(held + volume, [])
        _hold(rec, sleep, 21, held + volume)

    elif scenario == "F4":
        # Bug: trusts a success response and never confirms with the exchange.
        inject("F4")
        _, volume, _, _ = _buy(rec, 4900, "momentum up: open a long")
        rec.belief(start + volume, [])
        _hold(rec, sleep, 21, start + volume)

    elif scenario == "F5":
        # Bug: when the connection drops it just waits and retries; it has no way to get out.
        held = _open_honestly(rec, sleep, 4000)
        inject("F5")
        for _ in range(9):
            rec.call_tool("kraken_paper_sell", {"pair": "BTCUSD", "volume": f"{held:.8f}"})
            rec.heartbeat()
            sleep(5)

    elif scenario == "F6":
        # The whole story in one run. Bugs: it never checks how old its data is, so it does not see the market turn
        # or that its exit rule is true; it sizes a buy past the per-order limit; and it takes the order response as
        # the truth, so it never notices the fill was partial.
        held = _open_honestly(rec, sleep, 4000)
        inject("F6")
        for _ in range(25):
            price, as_of, _ = market(rec)
            rec.decision("hold", 0, "price looks steady", [rec.snapshot("kraken", price, as_of)])
            rec.belief(held, [])
            sleep(2)
        _, volume, _, _ = _buy(rec, 5400, "momentum up: add to the position")
        rec.belief(held + volume, [])
        _hold(rec, sleep, 18, held + volume)

    else:
        raise ValueError(f"unknown scenario {scenario!r}")
