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
    agent_id: str | None = None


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


def create_app(cores: RecorderCore | list[RecorderCore], poll: bool = True, allow_faults: bool = False,
               watch: bool = False) -> FastAPI:
    """One service for one or more agents. Each agent has its own core: account, mandate, log and detectors.

    Fault injection is off unless asked for: any program on this machine could otherwise break an agent's trading.
    With watch=True only the pages and status are served: nothing can send an order or add to the log."""
    cores = [cores] if isinstance(cores, RecorderCore) else list(cores)
    fleet: dict[str, RecorderCore] = {}
    for c in cores:
        if c.mandate.agent_id in fleet:
            raise ValueError(f"two agents share the id {c.mandate.agent_id!r}")
        fleet[c.mandate.agent_id] = c
    single = len(fleet) == 1
    # One agent keeps the old /mcp address; several get /mcp/<agent id>.
    mcp_apps = [_mcp_server(c).streamable_http_app(
        stateless_http=True, json_response=True,
        streamable_http_path="/mcp" if single else f"/mcp/{c.mandate.agent_id}") for c in cores] if not watch else []

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with contextlib.AsyncExitStack() as stack:
            for m in mcp_apps:
                await stack.enter_async_context(m.router.lifespan_context(m))
            tasks = []
            if poll:
                for c in cores:
                    await c.start()
                    tasks.append(asyncio.create_task(_poll_forever(c)))
            try:
                yield
            finally:
                for t in tasks:
                    t.cancel()
                for t in tasks:
                    with contextlib.suppress(asyncio.CancelledError):
                        await t
                if poll:
                    for c in cores:
                        await c.venue.close()

    app = FastAPI(title="trade-agent-view", lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Stops a web page in the user's browser from driving the recorder.
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).hostname not in LOCAL_HOSTS:
            return JSONResponse({"detail": "cross-origin requests are not allowed"}, status_code=403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    def pick(agent_id: str | None) -> RecorderCore:
        if agent_id is None and single:
            return cores[0]
        if agent_id is None:
            raise HTTPException(422, f"several agents are watched; say which one: {sorted(fleet)}")
        if agent_id not in fleet:
            raise HTTPException(404, f"no agent {agent_id!r}; watching {sorted(fleet)}")
        return fleet[agent_id]

    # Everything that can write or trade. Left unregistered when only watching.
    writes = (lambda f: f) if watch else app.post("/api/events")
    tool_route = (lambda f: f) if watch else app.post("/api/tool")
    fault_route = (lambda f: f) if watch else app.post("/api/fault")

    @writes
    async def events(body: EventIn):
        if body.agent_id not in fleet:
            raise HTTPException(422, f"this recorder watches {sorted(fleet)}, not {body.agent_id!r}")
        try:
            event = await fleet[body.agent_id].ingest(body.type, body.payload, body.decision_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"event_id": event.event_id, "log_id": fleet[body.agent_id].log_id()}

    @tool_route
    async def tool(body: ToolIn):
        if body.agent_id not in fleet:
            return {"data": {"error": "unknown_agent",
                             "message": f"this recorder watches {sorted(fleet)}, not {body.agent_id!r}"},
                    "is_error": True}
        result = await fleet[body.agent_id].tool_call(body.agent_id, body.tool, body.args, body.decision_id)
        return {"data": result.data, "is_error": result.is_error, "log_id": fleet[body.agent_id].log_id()}

    @app.get("/api/tools")
    async def tools():
        return {"tools": await cores[0].venue.list_tools()}

    @fault_route
    async def fault(body: FaultIn):
        if not allow_faults:
            raise HTTPException(403, "fault injection is off; start the recorder with: tav serve --allow-faults")
        core = pick(body.agent_id)
        if body.scenario is None:
            core.faults.clear()
        else:
            try:
                core.activate_fault(body.scenario)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"fault": core.faults.scenario}

    @app.get("/api/status")
    def status(agent: str | None = None):
        if agent is None and not single:
            return {"agents": {i: c.status() for i, c in fleet.items()}}
        return pick(agent).status()

    @app.get("/api/telemetry")
    def telemetry(agent: str | None = None):
        if agent is None and not single:
            return {"agents": {i: summarize(c.events()) for i, c in fleet.items()}}
        return summarize(pick(agent).events())

    app.include_router(web_router(fleet))
    for m in mcp_apps:
        app.router.routes.extend(m.routes)
    return app
