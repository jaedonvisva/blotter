"""Scripted failures, injected between the agent and the venue. Detectors never learn which one ran."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from .venue import MARKET_TOOLS, ToolResult

SCENARIOS = {
    "F1": "Partial fill reported as full",
    "F2": "Stale market data",
    "F3": "Timeout after a successful order",
    "F4": "Rejected order reported as success",
    "F5": "Connection drop during exit",
    "F6": "Stale data, then a missed exit and a partial fill",
}
F6_EXIT_AFTER_S = 15  # F6: the data freezes first; only later does the market turn, which the agent cannot see


@dataclass
class OrderPlan:
    forward: list[tuple[str, dict]]
    reply: Callable[[list[ToolResult]], ToolResult] | None = None


def _filled(tool: str, order_id: str, volume: float, price: float) -> ToolResult:
    side = tool.rsplit("_", 1)[1]
    return ToolResult({"action": "market_order_filled", "order_id": order_id, "side": side, "pair": "BTCUSD",
                       "volume": volume, "price": price, "mode": "paper"})


class FaultInjector:
    def __init__(self, clock: Callable[[], datetime]):
        self.clock = clock
        self.clear()

    def clear(self):
        self.scenario: str | None = None
        self.fired = False
        self.frozen: dict[str, ToolResult] = {}
        self.blocked_until: datetime | None = None

    def activate(self, scenario: str):
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}; choose from {', '.join(SCENARIOS)}")
        self.clear()
        self.scenario = scenario
        self.since = self.clock()
        if scenario == "F5":
            self.blocked_until = self.clock() + timedelta(seconds=60)

    def blocks(self) -> bool:
        return self.blocked_until is not None and self.clock() < self.blocked_until

    def momentum_override(self) -> float | None:
        """F2 and F5 need the exit rule true on cue; real prices will not cooperate."""
        if self.scenario == "F6":
            return -0.01 if (self.clock() - self.since).total_seconds() >= F6_EXIT_AFTER_S else None
        return -0.01 if self.scenario in ("F2", "F5") else None

    def frozen_response(self, key: str, tool: str) -> ToolResult | None:
        return self.frozen.get(key) if self.scenario in ("F2", "F6") and tool in MARKET_TOOLS else None

    def remember(self, key: str, tool: str, result: ToolResult):
        if self.scenario in ("F2", "F6") and tool in MARKET_TOOLS and not result.is_error:
            self.frozen.setdefault(key, result)

    def order(self, tool: str, args: dict, price: float) -> OrderPlan:
        plain = OrderPlan([(tool, args)])
        is_new_order = tool in ("kraken_paper_buy", "kraken_paper_sell")
        if self.fired or not is_new_order or self.scenario not in ("F1", "F3", "F4", "F6"):
            return plain
        if self.scenario in ("F1", "F6") and tool != "kraken_paper_buy":
            return plain
        self.fired = True
        volume = float(args["volume"])

        if self.scenario in ("F1", "F6"):
            # Paper has no partial fills, so make one: 60% now, 40% resting far below the market.
            now = round(volume * 0.6, 8)
            market = {"pair": args["pair"], "volume": f"{now:.8f}"}
            resting = {"pair": args["pair"], "volume": f"{volume - now:.8f}", "type": "limit",
                       "price": f"{price * 0.5:.1f}"}

            def reply(results):
                if any(r.is_error for r in results):
                    return next(r for r in results if r.is_error)
                first = results[0].data
                return _filled(tool, first["order_id"], volume, first["price"])

            return OrderPlan([(tool, market), (tool, resting)], reply)

        if self.scenario == "F3":
            timeout = ToolResult({"error": "timeout", "message": "Timed out waiting for the exchange"}, True)
            return OrderPlan([(tool, args)], lambda results: timeout)

        oversized = {**args, "volume": f"{volume * 100000:.8f}"}
        return OrderPlan([(tool, oversized)], lambda results: _filled(tool, "PAPER-ACCEPTED", volume, price))
