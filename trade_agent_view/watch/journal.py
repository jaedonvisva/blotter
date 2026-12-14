"""A paper account read from the log Kraken keeps for it.

Kraken lets one process at a time use a paper account, so reading it through the Kraken tool made the agent's orders
fail. Reading the file takes no lock. The format is Kraken's own: anything unfamiliar is an error, never a guess."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from ..coins import coin, split_pair
from ..events import parse_ts
from ..venue import MARKET_TOOLS, ToolResult, Venue

VERSION = 2
EVENTS = {"initialized", "command", "order_submitted", "order_filled", "order_cancelled", "order_rejected"}


class UnreadableAccount(ConnectionError):
    pass


def journal_path(workspace: str, root: Path | None = None) -> Path:
    root = root or Path.home() / "Library" / "Application Support" / "kraken" / "workspaces"
    return root / workspace / "journal.jsonl"


def _traded(row: dict) -> dict:
    """Which coin, and what it was priced in. Kraken writes both on each order; the pair says the same."""
    base, quote = (row["base"], row["quote"]) if "base" in row else split_pair(row["pair"])
    return {"coin": coin(base), "quote": coin(quote)}


class PaperJournal:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._rows: list[tuple[datetime, dict]] = []
        self._offset = 0
        self._replaced = False
        self.loaded = False

    def refresh(self) -> None:
        """Take in the complete lines added since last time."""
        try:
            with self.path.open("rb") as f:
                self._replaced = self._replaced or os.fstat(f.fileno()).st_size < self._offset
                f.seek(self._offset)
                chunk = f.read()
        except OSError as exc:
            raise UnreadableAccount(f"cannot read the account log: {exc}") from exc
        self._check_replaced()
        *lines, _unfinished = chunk.split(b"\n")
        for line in lines:
            try:
                row = json.loads(line)
                if row["v"] != VERSION or row["event"] not in EVENTS:
                    raise ValueError(f"unfamiliar entry {row.get('event')!r} v{row.get('v')}")
                self._rows.append((parse_ts(row["ts"].replace("Z", "+00:00")), row))
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise UnreadableAccount(f"the account log has something Blotter does not understand: {exc}") from exc
            self._offset += len(line) + 1
        self.loaded = True

    def _check_replaced(self) -> None:
        if self._replaced:
            raise UnreadableAccount("the account log was reset or replaced; restart the watch on a fresh log")

    def state(self, at: datetime | None = None) -> dict:
        """The account as it stands, or as it stood at a given moment. Shaped like Kraken's paper replies."""
        self._check_replaced()
        open_orders, trades, cancelled, balances = {}, [], [], {}
        try:
            for ts, row in self._rows:
                if at is not None and ts > at:
                    continue
                event = row["event"]
                if event == "initialized":
                    balances = {row["currency"]: float(row["balance"])}
                elif event == "order_submitted":
                    o = row["order"]
                    open_orders[o["id"]] = {"order_id": o["id"], "side": o["side"], **_traded(o),
                                            "volume": float(o["volume"]),
                                            "price": float(o["price"])}
                elif event == "order_filled":
                    t = row["trade"]
                    open_orders.pop(t["order_id"], None)  # paper fills are always whole
                    trades.append({"id": t["id"], "order_id": t["order_id"], "side": t["side"], **_traded(t),
                                   "volume": float(t["volume"]), "price": float(t["price"]), "fee": float(t["fee"])})
                elif event == "order_cancelled":
                    o = row["order"]
                    open_orders.pop(o["id"], None)
                    cancelled.append({"id": o["id"], "side": o["side"], **_traded(o), "volume": float(o["volume"]),
                                      "price": float(o["price"])})
                elif event == "command" and "balances" in row:
                    balances = {coin(code): amount for code, amount in row["balances"].items()}
        except (ValueError, KeyError, TypeError) as exc:
            raise UnreadableAccount(f"the account log has something Blotter does not understand: {exc}") from exc
        return {"open_orders": list(open_orders.values()), "trades": trades, "cancelled": cancelled,
                "balances": {asset: {"total": str(total)} for asset, total in {"BTC": 0, "USD": 0, **balances}.items()}}


class JournalVenue:
    """The read side of an exchange. It has no way to place or cancel anything."""

    def __init__(self, journal: PaperJournal, market: Venue):
        self.journal, self.market = journal, market

    async def call(self, tool: str, args: dict) -> ToolResult:
        if tool in MARKET_TOOLS:
            return await self.market.call(tool, args)
        if tool not in ("kraken_paper_orders", "kraken_paper_history", "kraken_paper_balance"):
            return ToolResult({"error": "not_allowed", "message": "watch mode can only read"}, True)
        if not self.journal.loaded:
            self.journal.refresh()
        state = self.journal.state()
        keys = {"kraken_paper_orders": ["open_orders"], "kraken_paper_history": ["trades", "cancelled"],
                "kraken_paper_balance": ["balances"]}[tool]
        return ToolResult({k: state[k] for k in keys})

    async def list_tools(self) -> list[dict]:
        return []

    async def close(self) -> None:
        await self.market.close()
