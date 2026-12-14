"""A real account, read with Kraken's own tool.

Only four read commands can be run. The API key stays in the tool's own config file: Blotter never sees it, and a
read-only key is all it needs. Anything unfamiliar in a reply is an error, never a guess."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta
from typing import Callable

from ..coins import coin, split_pair
from .journal import UnreadableAccount

READS = ("balance", "open-orders", "closed-orders", "trades-history")
MAX_PAGES = 10


def kraken_reader(binary: str, timeout: float = 20.0) -> Callable[..., dict]:
    def read(command: str, *args: str) -> dict:
        if command not in READS:
            raise ValueError(f"{command!r} is not a read command")
        env = {k: v for k, v in os.environ.items() if k not in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET")}
        argv = [binary, "-o", "json", "--no-attribution", "--no-update-check", command, *args]
        try:
            run = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                                 stdin=subprocess.DEVNULL)
            reply = json.loads(run.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise UnreadableAccount(f"could not read {command} from Kraken: {type(exc).__name__}") from exc
        if run.returncode or not isinstance(reply, dict) or "error" in reply:
            said = reply if isinstance(reply, dict) else {}
            raise UnreadableAccount(f"Kraken refused {command}: {said.get('error', '')} {said.get('message', '')}"[:300])
        return reply

    return read


class LiveAccount:
    """The same questions PaperJournal answers, asked of a real account no faster than Kraken allows."""

    real = True

    def __init__(self, read: Callable[..., dict], clock: Callable[[], datetime], every: float = 20.0,
                 days: float = 1, pages: int = MAX_PAGES):
        self.read, self.clock, self.every = read, clock, every
        self.pages = pages
        self.since = clock() - timedelta(days=days)  # older history is not what Blotter was asked to watch
        self.read_at: datetime | None = None
        self.loaded = False
        self._tried: datetime | None = None
        self._error: UnreadableAccount | None = None
        self._held: dict[str, float] = {}
        self._orders: list[dict] = []
        self._trades: list[dict] = []

    def refresh(self) -> None:
        now = self.clock()
        if self._tried and (now - self._tried).total_seconds() < self.every:
            if self._error:
                raise self._error
            return
        self._tried = now
        try:
            self._load()
        except UnreadableAccount as exc:
            self._error = exc
            raise
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            self._error = UnreadableAccount(f"Kraken sent something Blotter does not understand: {exc!r}")
            raise self._error from exc
        self._error, self.loaded, self.read_at = None, True, now

    def _pages(self, command: str, key: str) -> dict:
        rows: dict = {}
        for _ in range(self.pages):
            args = ["--start", str(int(self.since.timestamp()))] + (["--offset", str(len(rows))] if rows else [])
            reply = self.read(command, *args)
            page, count = reply[key], int(reply["count"])
            rows.update(page)
            if len(rows) >= count:
                return rows
            if not page:
                break
        raise UnreadableAccount(f"too much in {command} to read it all")

    def _load(self) -> None:
        balance = self.read("balance")
        still_open = self.read("open-orders")["open"]
        closed = self._pages("closed-orders", "closed")
        trades = self._pages("trades-history", "trades")
        held: dict[str, float] = {}
        for code, amount in balance.items():
            held[coin(code)] = held.get(coin(code), 0.0) + float(amount)
        orders = []
        for oid, o in {**still_open, **closed}.items():
            descr = o["descr"]
            name, quote = split_pair(descr["pair"])
            orders.append({"id": oid, "side": descr["side"], "coin": name, "quote": quote, "volume": float(o["volume"]),
                           "price": float(descr["price"]), "status": o["status"], "opened": float(o["opentm"]),
                           "closed": float(o["closetm"]) if oid in closed else None})
        fills = []
        for tid, t in trades.items():
            name, quote = split_pair(t["pair"])
            fills.append({"id": tid, "order_id": t["ordertxid"], "side": t["side"], "coin": name, "quote": quote,
                          "volume": float(t["vol"]), "price": float(t["price"]), "fee": float(t["fee"]),
                          "time": float(t["time"])})
        self._held = held
        self._orders, self._trades = orders, sorted(fills, key=lambda t: t["time"])

    def state(self, at: datetime | None = None) -> dict:
        """The account at the last reading, or wound back from it to an earlier moment."""
        if self._error:
            raise self._error
        if not self.loaded:
            raise UnreadableAccount("the account has not been read yet")
        when = at.timestamp() if at else float("inf")
        done = [t for t in self._trades if t["time"] <= when]
        held = dict(self._held)
        for t in self._trades:  # undo what happened after: the coin bought or sold, and what paid for it
            if t["time"] > when:
                sign = 1 if t["side"] == "buy" else -1
                held[t["coin"]] = held.get(t["coin"], 0.0) - sign * t["volume"]
                held[t["quote"]] = held.get(t["quote"], 0.0) + sign * t["volume"] * t["price"] + t["fee"]
        open_orders, cancelled = [], []
        for o in self._orders:
            if o["opened"] > when:
                continue
            if o["closed"] is None or o["closed"] > when:
                filled = sum(t["volume"] for t in done if t["order_id"] == o["id"])
                open_orders.append({"order_id": o["id"], "side": o["side"], "coin": o["coin"], "quote": o["quote"],
                                    "volume": round(o["volume"] - filled, 10), "price": o["price"]})
            elif o["status"] in ("canceled", "expired"):
                cancelled.append({k: o[k] for k in ("id", "side", "coin", "quote", "volume", "price")})
        return {"open_orders": open_orders, "cancelled": cancelled,
                "trades": [{k: v for k, v in t.items() if k != "time"} for t in done],
                "balances": {name: {"total": str(round(amount, 10))} for name, amount in held.items()}}
