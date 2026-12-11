"""Server-rendered pages. Everything shown is derived from the event logs on each request."""
from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse
from jinja2 import Environment, PackageLoader

from .activity import filter_blocks, trace
from .core import RecorderCore
from .fleetview import agent_card, day_strip, exposure_chart, live_data, live_feed
from .incidents import build_incidents
from .present import gaps, ledger_columns, timeline_rows

templates = Environment(loader=PackageLoader("trade_agent_view"), autoescape=True)
Day = Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")]
SHOW = Literal["all", "trades", "holds", "alerts"]
BLOCK_LIMIT = 150


def router(fleet: dict[str, RecorderCore]) -> APIRouter:
    pages = APIRouter()

    def load() -> dict:
        data = {}
        for agent_id, core in fleet.items():
            events = core.store.read()
            incidents = build_incidents(events, core.mandate, core.settings)
            data[agent_id] = {"core": core, "events": events, "incidents": incidents,
                              "card": agent_card(core, events, incidents)}
        return data

    def shell(data: dict, page: str, current: str | None = None) -> dict:
        cards = [d["card"] for d in data.values()]
        healthy = sum(c["state"] not in ("alerting", "silent", "down") for c in cards)
        return {"page": page, "current": current, "nav": cards, "healthy": healthy, "total": len(cards),
                "open_incidents": sum(c["state"] == "alerting" for c in cards)}

    def incident_rows(data: dict, only: str | None = None) -> list[dict]:
        rows = [{"agent": a, "id": i.id, "severity": i.severity, "summary": i.summary, "root_cause": i.root_cause,
                 "started": i.started, "alerts": len(i.alerts), "link": f"/agents/{a}/incidents/{i.id}"}
                for a, d in data.items() if only in (None, a) for i in d["incidents"]]
        return sorted(rows, key=lambda r: r["started"], reverse=True)

    def live(data: dict, only: str | None = None) -> dict:
        chosen = {a: d for a, d in data.items() if only in (None, a)}
        now = max(d["core"].clock() for d in chosen.values())
        return live_data({a: d["events"] for a, d in chosen.items()},
                         {a: d["core"].mandate.max_exposure_usd for a, d in chosen.items()}, now)

    def pick_day(events: list, day: str | None) -> tuple[list[dict], str]:
        days = day_strip(events)
        return days, day or days[-1]["date"]

    # Plain `def`: these run in a worker thread, so reading a long log never stalls the poller.
    @pages.get("/", response_class=HTMLResponse)
    def overview(day: Day = None):
        data = load()
        every = [e for d in data.values() for e in d["events"]]
        days, selected = pick_day(every, day)
        cards = [d["card"] for d in data.values()]
        chart = exposure_chart({a: d["events"] for a, d in data.items()},
                               {a: d["core"].mandate.max_exposure_usd for a, d in data.items()}, selected)
        return templates.get_template("overview.html").render(
            **shell(data, "overview"), cards=cards, days=days, day=selected, chart=chart,
            live=live(data), feed=live_feed({a: d["events"] for a, d in data.items()}),
            attention=incident_rows(data)[:6], quiet=[c for c in cards if c["problem"]],
            totals={"position": sum(c["position_usd"] for c in cards), "cap": sum(c["exposure_cap"] for c in cards),
                    "orders": sum(c["orders_sent"] for c in cards), "alerts": sum(c["alerts"] for c in cards)},
            gaps=list(dict.fromkeys(g for d in data.values() for g in gaps(d["events"])[-3:]))[:6])

    @pages.get("/incidents", response_class=HTMLResponse)
    def incident_list():
        data = load()
        return templates.get_template("incidents.html").render(**shell(data, "incidents"),
                                                                rows=incident_rows(data))

    @pages.get("/agents/{agent_id}", response_class=HTMLResponse)
    def agent(agent_id: str, show: SHOW = "all", q: Annotated[str, Query(max_length=100)] = "", day: Day = None):
        data = load()
        if agent_id not in data:
            raise HTTPException(404, "no such agent")
        d = data[agent_id]
        core, events = d["core"], d["events"]
        days, selected = pick_day(events, day)
        blocks = filter_blocks(trace(events, core.mandate.max_input_age_seconds), show, q)[::-1]
        m = core.mandate
        return templates.get_template("agent.html").render(
            **shell(data, "agent", agent_id), card=d["card"], days=days, day=selected, live=live(data, agent_id),
            chart=exposure_chart({agent_id: events}, {agent_id: m.max_exposure_usd}, selected),
            blocks=blocks[:BLOCK_LIMIT], matched=len(blocks), show=show, q=q,
            incidents=incident_rows(data, agent_id),
            mandate={"exposure": m.max_exposure_usd, "order": m.max_order_usd, "age": m.max_input_age_seconds,
                     "instruments": ", ".join(m.instruments),
                     "exits": [f"{r.signal} {r.condition} \u2192 {r.action}" for r in m.exit_rules]},
            gaps=gaps(events)[-5:][::-1])

    @pages.get("/agents/{agent_id}/incidents/{incident_id}", response_class=HTMLResponse)
    def incident(agent_id: str, incident_id: int):
        data = load()
        if agent_id not in data:
            raise HTTPException(404, "no such agent")
        d = data[agent_id]
        found = next((i for i in d["incidents"] if i.id == incident_id), None)
        if not found:
            raise HTTPException(404, "no such incident")
        chain_ok, bad_seq = d["core"].chain_status()
        raw = [{"seq": e.seq, "type": e.type, "source": e.source, "hash": e.hash[:12],
                "json": json.dumps(e.to_json(), indent=2)} for e in found.events]
        return templates.get_template("incident.html").render(
            **shell(data, "agent", agent_id), incident=found, rows=timeline_rows(found),
            ledgers=ledger_columns(found, d["events"]), raw=raw, chain_ok=chain_ok, bad_seq=bad_seq)

    return pages
