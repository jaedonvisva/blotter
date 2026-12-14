"""What one unit of a coin is worth in the currency the limits are in, from Kraken's public prices."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from ..coins import SIGNS
from ..venue import Venue


class Prices:
    def __init__(self, venue: Venue, clock: Callable[[], datetime], currency: str, every: float):
        self.venue, self.clock, self.currency, self.every = venue, clock, currency, every
        self.known: dict[str, float | None] = {currency: 1.0}  # None: Kraken has no price for it
        self._asked: dict[str, tuple[datetime, float | None]] = {}

    async def _ticker(self, pair: str) -> float | None:
        """The last price of a pair, or None if Kraken has no such pair. Anything else wrong is an error."""
        then = self._asked.get(pair)
        if then and (self.clock() - then[0]).total_seconds() < self.every:
            return then[1]
        reply = await self.venue.call("kraken_ticker", {"pairs": [pair]})
        if reply.is_error:
            if "unknown asset pair" not in str(reply.data.get("message", "")).lower():
                raise ConnectionError(f"could not get the price of {pair}: {reply.data.get('message', reply.data)}")
            price = None
        else:
            price = float(next(v for v in reply.data.values() if isinstance(v, dict))["last_price"])
        self._asked[pair] = (self.clock(), price)
        return price

    async def _direct(self, name: str, other: str) -> float | None:
        """A pair either way round: Kraken lists USDCAD but not CADUSD."""
        price = await self._ticker(f"{name}{other}")
        if price is None and (name in SIGNS or other in SIGNS):
            inverse = await self._ticker(f"{other}{name}")
            price = 1 / inverse if inverse else None
        return price

    async def get(self, name: str) -> float | None:
        """Straight from Kraken's pair in your currency if it has one, else through US dollars."""
        if name == self.currency:
            return 1.0
        price = await self._direct(name, self.currency)
        if price is None and "USD" not in (name, self.currency):
            dollars, rate = await self._direct(name, "USD"), await self._direct("USD", self.currency)
            price = dollars * rate if dollars is not None and rate is not None else None
        self.known[name] = price
        return price
