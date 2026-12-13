"""The one tool Blotter gives the agent: say what you think you hold. The hook does the recording."""
from __future__ import annotations

import asyncio

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

NUMBER = {"type": "number", "minimum": 0}
TOOL = types.Tool.model_validate({
    "name": "report_position",
    "description": "Report what you believe the Kraken account holds right now, in BTC. Call it before you finish "
                   "any run in which you placed or cancelled an order.",
    "inputSchema": {"type": "object", "required": ["position_btc"], "properties": {
        "position_btc": {**NUMBER, "description": "Total BTC in the account"},
        "open_buy_btc": {**NUMBER, "description": "BTC still waiting in unfilled buy orders (0 if none)"},
        "open_sell_btc": {**NUMBER, "description": "BTC still waiting in unfilled sell orders (0 if none)"}}}})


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
