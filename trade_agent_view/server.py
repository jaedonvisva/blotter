"""Local HTTP service: SDK endpoints, the MCP proxy, and the web pages."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from mcp import types
from mcp.server.lowlevel import Server
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .core import RecorderCore
from .telemetry import summarize
from .web import router as web_router

log = logging.getLogger("trade_agent_view")
LOCAL_HOSTS = ["127.0.0.1", "localhost"]


class EventIn(BaseModel):
    agent_id: str
    type: str
    payload: dict
    decision_id: str | None = None


class ToolIn(BaseModel):
    agent_id: str
    tool: str
    args: dict = {}
    decision_id: str | None = None


class FaultIn(BaseModel):
    scenario: str | None


def _mcp_server(core: RecorderCore) -> Server:
    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=[types.Tool.model_validate(t) for t in await core.venue.list_tools()])

    async def call_tool(ctx, params):
        result = await core.tool_call(core.mandate.agent_id, params.name, params.arguments or {})
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(result.data))],
                                    structured_content=result.data, is_error=result.is_error)

    return Server("trade-agent-view", on_list_tools=list_tools, on_call_tool=call_tool)


async def _poll_forever(core: RecorderCore):
    while True:
        try:
            await core.poll_once()
        except Exception:  # keep watching; core.status() shows that recording or polling stopped
            log.exception("poll failed")
        await asyncio.sleep(core.settings.poll_s)


def create_app(core: RecorderCore, poll: bool = True) -> FastAPI:
    mcp_app = _mcp_server(core).streamable_http_app(stateless_http=True, json_response=True)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_app.router.lifespan_context(mcp_app):
            task = None
            if poll:
                await core.start()
                task = asyncio.create_task(_poll_forever(core))
            try:
                yield
            finally:
                if task:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                    await core.venue.close()

    app = FastAPI(title="trade-agent-view", lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Stops a web page in the user's browser from driving the recorder.
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
            return JSONResponse({"detail": "cross-origin requests are not allowed"}, status_code=403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    @app.post("/api/events")
    async def events(body: EventIn):
        if body.agent_id != core.mandate.agent_id:
            raise HTTPException(422, f"this recorder watches {core.mandate.agent_id!r}")
        try:
            event = await core.ingest(body.type, body.payload, body.decision_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"event_id": event.event_id}

    @app.post("/api/tool")
    async def tool(body: ToolIn):
        result = await core.tool_call(body.agent_id, body.tool, body.args, body.decision_id)
        return {"data": result.data, "is_error": result.is_error}

    @app.get("/api/tools")
    async def tools():
        return {"tools": await core.venue.list_tools()}

    @app.post("/api/fault")
    async def fault(body: FaultIn):
        if body.scenario is None:
            core.faults.clear()
        else:
            try:
                core.activate_fault(body.scenario)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"fault": core.faults.scenario}

    @app.get("/api/status")
    def status():
        return core.status()

    @app.get("/api/telemetry")
    def telemetry():
        return summarize(core.store.read())

    app.include_router(web_router(core))
    app.router.routes.extend(mcp_app.routes)
    return app
