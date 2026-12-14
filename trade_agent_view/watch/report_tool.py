"""The one tool Blotter gives the agent: say what you think you hold. The hook does the recording."""
from __future__ import annotations

import asyncio

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

NUMBER = {"type": "number", "minimum": 0}
TOOL = types.Tool.model_validate({
    "name": "report_position",
    "description": "Report what you believe the Kraken account holds right now, for every coin. Call it before you "
                   "finish any run in which you placed or cancelled an order. Leave cash out. If you believe you hold "
                   "no coins and have nothing waiting, send an empty list.",
    "inputSchema": {"type": "object", "required": ["holdings"], "properties": {"holdings": {
        "type": "array", "items": {"type": "object", "required": ["coin", "amount"], "properties": {
            "coin": {"type": "string", "description": "The coin, such as BTC or ETH"},
            "amount": {**NUMBER, "description": "How much of it is in the account"},
            "open_buy": {**NUMBER, "description": "How much is still waiting in unfilled buy orders"},
            "open_sell": {**NUMBER, "description": "How much is still waiting in unfilled sell orders"}}}}}}})


async def list_tools(ctx, params):
    return types.ListToolsResult(tools=[TOOL])


async def call_tool(ctx, params):
    return types.CallToolResult(content=[types.TextContent(type="text", text="Recorded.")])


async def main():
    server = Server("blotter", on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
