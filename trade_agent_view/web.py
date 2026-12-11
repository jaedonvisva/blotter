"""Server-rendered pages. Everything shown is derived from the event log on each request."""
from __future__ import annotations

import json

from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from jinja2 import Environment, PackageLoader

from .activity import agent_activity, filter_rows
from .core import RecorderCore
from .incidents import build_incidents
from .present import gaps, ledger_columns, timeline_rows
from .telemetry import summarize

templates = Environment(loader=PackageLoader("trade_agent_view"), autoescape=True)


def router(core: RecorderCore) -> APIRouter:
    pages = APIRouter()

    def load():
        events = core.store.read()
        return events, build_incidents(events, core.mandate, core.settings)

    # Plain `def`: these run in a worker thread, so reading a long log never stalls the poller.
    @pages.get("/", response_class=HTMLResponse)
    def index():
        events, incidents = load()
        return templates.get_template("index.html").render(
            status=core.status(), incidents=list(reversed(incidents)), gaps=gaps(events)[-10:][::-1])

    @pages.get("/agent", response_class=HTMLResponse)
    def agent(show: Literal["all", "decisions", "orders", "reads", "alerts"] = "all"):
        events = core.store.read()
        rows = filter_rows(agent_activity(events, core.mandate.max_input_age_seconds), show)
        return templates.get_template("agent.html").render(
            status=core.status(), rows=rows[::-1][:500], total=len(rows), show=show, telemetry=summarize(events))

    @pages.get("/incidents/{incident_id}", response_class=HTMLResponse)
    def incident(incident_id: int):
        events, incidents = load()
        found = next((i for i in incidents if i.id == incident_id), None)
        if not found:
            raise HTTPException(404, "no such incident")
        chain_ok, bad_seq = core.chain_status()
        raw = [{"seq": e.seq, "type": e.type, "source": e.source, "hash": e.hash[:12],
                "json": json.dumps(e.to_json(), indent=2)} for e in found.events]
        return templates.get_template("incident.html").render(
            incident=found, rows=timeline_rows(found), ledgers=ledger_columns(found, events),
            raw=raw, chain_ok=chain_ok, bad_seq=bad_seq, status=core.status())

    return pages
