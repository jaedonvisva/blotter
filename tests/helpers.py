"""Build event streams by hand, with times as seconds after T0."""
from datetime import datetime, timedelta, timezone

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.detectors import Engine
from trade_agent_view.events import Event

T0 = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


def at(s):
    return (T0 + timedelta(seconds=s)).isoformat()


class Log:
    def __init__(self, mandate=None, settings=None):
        self.engine = Engine(mandate or Mandate(), settings or Settings())
        self.events: list[Event] = []
        self.alerts: list[dict] = []

    def add(self, s, type, payload=None, source=None, decision_id=None, coid=None):
        source = source or {"decision": "agent", "belief": "agent", "heartbeat": "agent",
                            "order_intent": "proxy", "tool_call": "proxy", "venue_gap": "system",
                            "venue_recovered": "system", "recorder_started": "system",
                            "fault_injected": "system"}.get(type, "venue")
        seq = len(self.events) + 1
        e = Event(f"e{seq}", seq, "a1", T0 + timedelta(seconds=s), source, type, decision_id, coid,
                  payload or {}, "", "")
        self.events.append(e)
        new = self.engine.process(e)
        self.alerts += new
        return e

    def snap(self, s, position=0.0, price=50000.0, open_orders=(), momentum=0.002):
        buys = sum(o["size_btc"] for o in open_orders if o["side"] == "buy")
        return self.add(s, "position_snapshot", {
            "position_btc": position, "price": price, "cash_usd": 100000,
            "exposure_usd": (position + buys) * price, "open_orders": list(open_orders),
            "momentum_5m": momentum, "momentum_overridden": False})

    def belief(self, s, position=0.0, open_orders=()):
        return self.add(s, "belief", {"position_btc": position, "open_orders": list(open_orders),
                                      "client_ts": at(s)})

    def decision(self, s, input_as_of=None, did="d1"):
        return self.add(s, "decision", {
            "action": "buy", "size_btc": 0.05, "why": "test", "client_ts": at(s),
            "inputs": [{"feed": "kraken", "price": 50000, "as_of": at(s if input_as_of is None else input_as_of)}],
        }, decision_id=did)

    def order(self, s, side="buy", volume=0.05, did="d1", coid=None, forwarded=True, **args):
        return self.add(s, "order_intent", {
            "tool": f"kraken_paper_{side}", "forwarded": forwarded,
            "args": {"pair": "BTCUSD", "volume": str(volume), **args},
        }, decision_id=did, coid=coid or f"c{len(self.events)}")

    def reasons(self):
        return [a["reason"] for a in self.alerts]
