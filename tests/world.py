"""A recorder wired to a fake venue and a clock the test controls."""
import asyncio
from datetime import timedelta

from trade_agent_view.config import Mandate, Settings
from trade_agent_view.core import RecorderCore
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import FakeVenue

from .helpers import T0


class World:
    def __init__(self, path, venue=None, agent_id="btc-momentum-01"):
        self.now = T0
        self.venue = venue or FakeVenue(clock=self.clock)
        self.venue.clock = self.clock
        self.path = path
        self.core = RecorderCore(SQLiteStore(path), self.venue, Mandate(agent_id=agent_id), Settings(), self.clock)
        self.run(self.core.start())
        self.run(self.core.poll_once())

    def clock(self):
        return self.now

    def run(self, coro):
        return asyncio.run(coro)

    def sleep(self, seconds):
        """Advance time one second at a time, polling the venue every 3s like the real service."""
        for _ in range(int(seconds)):
            self.now += timedelta(seconds=1)
            if int((self.now - T0).total_seconds()) % 3 == 0:
                self.run(self.core.poll_once())

    def call(self, tool, decision_id=None, **args):
        return self.run(self.core.tool_call(self.core.mandate.agent_id, tool, args, decision_id))

    def buy(self, volume=0.05, **kw):
        return self.call("kraken_paper_buy", pair="BTCUSD", volume=str(volume), **kw)

    def belief(self, position=0.0, open_orders=()):
        return self.run(self.core.ingest("belief", {
            "position_btc": position, "open_orders": list(open_orders), "client_ts": self.now.isoformat()}))

    def events(self, type=None):
        return [e for e in self.core.store.read() if type is None or e.type == type]

    def reasons(self):
        return [e.payload["reason"] for e in self.events("alert")]
