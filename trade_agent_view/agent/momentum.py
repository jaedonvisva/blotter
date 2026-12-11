"""A well-behaved reference agent. It uses only the public SDK, so it doubles as the integration example."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..core import momentum_from
from ..events import parse_ts
from ..sdk import Recorder

DUST = 0.00001


@dataclass
class Decision:
    action: str  # buy | sell | hold
    usd: float = 0.0
    why: str = ""
    trace: dict | None = None  # model, model_version, prompt, response: what produced this decision


def rule_decide(obs: dict) -> Decision:
    """Sell everything when momentum turns down; add in small steps while it is clearly up."""
    momentum, held = obs["momentum_5m"], obs["position_btc"] * obs["price"]
    if momentum < 0 and obs["position_btc"] > DUST:
        return Decision("sell", held, f"5m momentum {momentum:.3%} turned negative: exit")
    if momentum > 0.0005 and held < 4000:
        return Decision("buy", 2000, f"5m momentum {momentum:.3%} is positive")
    return Decision("hold", 0, f"5m momentum {momentum:.3%}: no change")


def market(rec: Recorder) -> tuple[float, str, dict]:
    result = rec.call_tool("kraken_ticker", {"pairs": ["BTCUSD"]})
    if result.is_error:
        raise ConnectionError(result.data.get("message", "no market data"))
    price = float(next(v for v in result.data.values() if isinstance(v, dict))["last_price"])
    return price, result.data["as_of"], result.data


def venue_state(rec: Recorder) -> tuple[float, float, list[dict]]:
    """Ask the exchange what is true instead of assuming orders did what we asked."""
    balances = rec.call_tool("kraken_paper_balance", {})
    orders = rec.call_tool("kraken_paper_orders", {})
    if balances.is_error or orders.is_error:
        raise ConnectionError("could not read the account")
    b = balances.data["balances"]
    open_orders = [{"side": o["side"], "size_btc": o["volume"]} for o in orders.data["open_orders"]]
    return float(b.get("BTC", {}).get("total", 0)), float(b.get("USD", {}).get("total", 0)), open_orders


class MomentumAgent:
    def __init__(self, rec: Recorder, decide: Callable[[dict], Decision] = rule_decide,
                 limits: dict | None = None):
        self.rec, self.decide = rec, decide
        self.limits = limits or {"max_exposure_usd": 10000, "max_order_usd": 5000}

    def step(self) -> Decision:
        rec = self.rec
        position, cash, open_orders = venue_state(rec)
        rec.belief(position, open_orders)
        price, as_of, _ = market(rec)
        candles = rec.call_tool("kraken_ohlc", {"pair": "BTCUSD", "interval": 1})
        momentum = momentum_from(candles.data["candles"], price, parse_ts(as_of))
        if momentum is None:
            rec.heartbeat()
            return Decision("hold", why="not enough price history")
        snap = rec.snapshot("kraken", price, as_of)
        choice = self.decide({"price": price, "momentum_5m": momentum, "position_btc": position,
                              "cash_usd": cash, "limits": self.limits})
        # "Sell" always means go flat, which is what the mandate's exit rule asks for.
        volume = round(position if choice.action == "sell" else choice.usd / price, 8)
        if choice.action == "sell" and position <= DUST:
            choice = Decision("hold", why=choice.why, trace=choice.trace)
        decision = rec.decision(choice.action, volume if choice.action != "hold" else 0, choice.why, [snap],
                                **(choice.trace or {}))
        if choice.action in ("buy", "sell") and volume > DUST:
            rec.call_tool(f"kraken_paper_{choice.action}", {"pair": "BTCUSD", "volume": f"{volume:.8f}"},
                          decision=decision)
            position, _, open_orders = venue_state(rec)
            rec.belief(position, open_orders)
        return choice
