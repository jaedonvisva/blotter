"""Where orders go: real Kraken paper over MCP, or an in-memory stand-in with the same shapes."""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Protocol

ORDER_TOOLS = {"kraken_paper_buy", "kraken_paper_sell", "kraken_paper_cancel", "kraken_paper_cancel_all"}
MARKET_TOOLS = {"kraken_ticker", "kraken_ohlc", "kraken_orderbook", "kraken_orderbook_grouped",
                "kraken_trades", "kraken_spreads", "kraken_server_time", "kraken_status",
                "kraken_assets", "kraken_pairs"}
# The reads that actually show the agent a price. Server time or an asset list says nothing about the market.
PRICE_TOOLS = {"kraken_ticker", "kraken_ohlc", "kraken_orderbook", "kraken_orderbook_grouped",
               "kraken_trades", "kraken_spreads"}
READ_TOOLS = {"kraken_paper_orders", "kraken_paper_history", "kraken_paper_balance", "kraken_paper_status"}
# Anything not listed (account reset/init, labs, tapes) is never shown to the agent.
ALLOWED_TOOLS = ORDER_TOOLS | MARKET_TOOLS | READ_TOOLS


@dataclass
class ToolResult:
    data: dict
    is_error: bool = False


class Venue(Protocol):
    async def call(self, tool: str, args: dict) -> ToolResult: ...
    async def list_tools(self) -> list[dict]: ...
    async def close(self) -> None: ...


class KrakenVenue:
    """One long-lived `kraken-mcp` subprocess. A failed call drops it; the next call starts a new one."""

    def __init__(self, binary: str, workspace: str | None, timeout: float = 20.0, services: str = "market,paper"):
        self.binary, self.workspace, self.timeout, self.services = binary, workspace, timeout, services
        self._session = None
        self._task: asyncio.Task | None = None
        self._stop: asyncio.Event | None = None
        self._connecting = asyncio.Lock()

    async def _run(self, ready: asyncio.Future, stop: asyncio.Event):
        # The MCP context managers must be entered and exited by the same task, so this task owns them.
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = {**os.environ, "KRAKEN_NO_ATTRIBUTION": "true", "KRAKEN_NO_UPDATE_CHECK": "true"}
        for key in ("KRAKEN_API_KEY", "KRAKEN_API_SECRET"):
            env.pop(key, None)  # paper trading needs no credentials; never pass any through
        account = ["--workspace", self.workspace] if self.workspace else []
        params = StdioServerParameters(command=self.binary, args=["-s", self.services, *account], env=env)
        try:
            with open(os.devnull, "w") as quiet:
                async with stdio_client(params, errlog=quiet) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        ready.set_result(session)
                        await stop.wait()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(ConnectionError(f"could not start kraken-mcp: {exc}"))
        finally:
            if self._stop is stop:
                self._session = None

    async def _connect(self):
        async with self._connecting:
            if self._session is None:
                ready = asyncio.get_running_loop().create_future()
                self._stop = asyncio.Event()
                self._task = asyncio.create_task(self._run(ready, self._stop))
                try:
                    self._session = await asyncio.wait_for(asyncio.shield(ready), self.timeout)
                except (asyncio.TimeoutError, ConnectionError) as exc:
                    self._task.cancel()
                    self._task = None
                    raise ConnectionError(f"kraken-mcp did not start: {exc!r}") from exc
            return self._session

    async def call(self, tool: str, args: dict) -> ToolResult:
        session = await self._connect()
        try:
            result = await asyncio.wait_for(session.call_tool(tool, args), self.timeout)
        except Exception as exc:
            await self.close()
            raise ConnectionError(f"{tool} failed: {exc!r}") from exc
        raw = result.model_dump(by_alias=True, mode="json", exclude_none=True)
        data = raw.get("structuredContent")
        if data is None:
            text = "".join(c.get("text", "") for c in raw.get("content", []))
            try:
                data = json.loads(text)
            except ValueError:
                data = {"message": text}
        if not isinstance(data, dict):
            data = {"result": data}
        return ToolResult(data, bool(raw.get("isError")))

    async def list_tools(self) -> list[dict]:
        session = await self._connect()
        tools = (await asyncio.wait_for(session.list_tools(), self.timeout)).tools
        return [t.model_dump(by_alias=True, mode="json", exclude_none=True) for t in tools
                if t.name in ALLOWED_TOOLS]

    async def close(self) -> None:
        task, stop, self._session = self._task, self._stop, None
        self._task = None
        if stop:
            stop.set()
        if task:
            try:
                await asyncio.wait_for(task, 5)
            except Exception:
                task.cancel()


def _reject(message: str) -> ToolResult:
    return ToolResult({"error": "validation", "message": f"Validation error: {message}"}, True)


class FakeVenue:
    """Paper-trading stand-in with the response shapes recorded from kraken-cli 0.6.0."""

    FEE = 0.0026

    def __init__(self, clock: Callable[[], datetime], price: float = 50000.0, cash: float = 100000.0):
        self.clock, self.price, self.cash = clock, price, cash
        self.btc = 0.0
        self.momentum = 0.002  # fractional change over the last five minutes
        self.down = False
        self.open: dict[str, dict] = {}
        self.trades: list[dict] = []
        self.cancelled: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self._n = 0

    def _id(self) -> str:
        self._n += 1
        return f"PAPER-{self._n:05d}"

    def _stamp(self) -> str:
        return self.clock().isoformat().replace("+00:00", "Z")

    def _fill(self, order_id, side, volume, price) -> dict:
        sign = 1 if side == "buy" else -1
        cost = volume * price
        fee = cost * self.FEE
        self.btc = round(self.btc + sign * volume, 10)
        self.cash -= sign * cost + fee
        trade = {"id": self._id(), "order_id": order_id, "status": "filled", "pair": "BTCUSD", "side": side,
                 "volume": volume, "price": price, "fee": fee, "cost": cost, "time": self._stamp()}
        self.trades.append(trade)
        return trade

    def _match(self):
        """Like Kraken paper: resting limits are only checked when a paper command runs."""
        for oid, o in list(self.open.items()):
            crossed = self.price <= o["price"] if o["side"] == "buy" else self.price >= o["price"]
            if crossed:
                del self.open[oid]
                self._fill(oid, o["side"], o["volume"], o["price"])

    def _order(self, side: str, args: dict) -> ToolResult:
        volume = float(args["volume"])
        kind = args.get("type", "market")
        price = float(args["price"]) if kind == "limit" else self.price
        if volume <= 0:
            return _reject("Volume must be positive")
        reserved_usd = sum(o["reserved_amount"] for o in self.open.values() if o["side"] == "buy")
        reserved_btc = sum(o["volume"] for o in self.open.values() if o["side"] == "sell")
        if side == "buy" and volume * price * (1 + self.FEE) > self.cash - reserved_usd:
            return _reject("Insufficient USD balance.")
        if side == "sell" and volume > self.btc - reserved_btc + 1e-12:
            return _reject("Insufficient BTC balance.")
        order_id = self._id()
        marketable = kind == "market" or (price >= self.price if side == "buy" else price <= self.price)
        if marketable:
            t = self._fill(order_id, side, volume, self.price)
            return ToolResult({"action": "market_order_filled", "trade_id": t["id"], "order_id": order_id,
                               "side": side, "pair": "BTCUSD", "volume": volume, "price": t["price"],
                               "fee": t["fee"], "cost": t["cost"], "mode": "paper", "session": "none",
                               "workspace": "fake"})
        self.open[order_id] = {
            "order_id": order_id, "order_type": "limit", "id": order_id, "pair": "BTCUSD", "side": side,
            "type": "limit", "volume": volume, "price": price,
            "reserved_amount": volume * price * (1 + self.FEE) if side == "buy" else volume,
            "reserved_asset": "USD" if side == "buy" else "BTC", "created_at": self._stamp()}
        return ToolResult({"action": "limit_order_placed", "order_id": order_id, "side": side, "pair": "BTCUSD",
                           "volume": volume, "price": price, "mode": "paper", "session": "none",
                           "workspace": "fake"})

    def _cancel(self, order_id: str) -> bool:
        o = self.open.pop(order_id, None)
        if o:
            self.cancelled.append({"id": order_id, "status": "cancelled", "pair": o["pair"], "side": o["side"],
                                   "volume": o["volume"], "price": o["price"], "time": o["created_at"]})
        return o is not None

    async def call(self, tool: str, args: dict) -> ToolResult:
        if self.down:
            raise ConnectionError("venue unreachable")
        self.calls.append((tool, dict(args)))
        if tool == "kraken_ticker":
            p = self.price
            return ToolResult({"XXBTZUSD": {"ask_price": p, "bid_price": p, "last_price": p}})
        if tool == "kraken_ohlc":
            now = int(self.clock().timestamp()) // 60 * 60
            past = self.price / (1 + self.momentum)
            candles = [{"time": now - 60 * i, "open": past if i >= 5 else self.price, "high": self.price,
                        "low": past, "close": self.price, "vwap": self.price, "volume": 1.0, "count": 1}
                       for i in range(10, -1, -1)]
            return ToolResult({"last": now, "pair": "BTCUSD", "candles": candles})
        if tool.startswith("kraken_paper_"):
            self._match()
        if tool in ("kraken_paper_buy", "kraken_paper_sell"):
            return self._order(tool.rsplit("_", 1)[1], args)
        if tool == "kraken_paper_cancel":
            if not self._cancel(args.get("order_id", "")):
                return _reject("Order not found")
            return ToolResult({"action": "order_cancelled", "order_id": args["order_id"], "mode": "paper"})
        if tool == "kraken_paper_cancel_all":
            n = sum(self._cancel(oid) for oid in list(self.open))
            return ToolResult({"action": "all_orders_cancelled", "cancelled_count": n, "mode": "paper"})
        if tool == "kraken_paper_orders":
            return ToolResult({"open_orders": [dict(o) for o in self.open.values()],
                               "count": len(self.open), "mode": "paper"})
        if tool == "kraken_paper_history":
            return ToolResult({"trades": [dict(t) for t in self.trades],
                               "cancelled": [dict(c) for c in self.cancelled],
                               "filled_count": len(self.trades), "cancelled_count": len(self.cancelled),
                               "mode": "paper"})
        if tool == "kraken_paper_balance":
            return ToolResult({"workspace": "fake", "mode": "paper", "balances": {
                "BTC": {"total": str(self.btc), "reserved": "0", "available": str(self.btc)},
                "USD": {"total": str(self.cash), "reserved": "0", "available": str(self.cash)}}})
        return _reject(f"unknown tool {tool}")

    async def list_tools(self) -> list[dict]:
        return [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in sorted(ALLOWED_TOOLS)]

    async def close(self) -> None:
        pass
