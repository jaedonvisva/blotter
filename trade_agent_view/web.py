"""Server-rendered pages. Everything shown is derived from the event logs on each request."""
from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse
from jinja2 import Environment, PackageLoader

from .coins import money

from .activity import filter_blocks, trace
from .chain import build_chain
from .core import RecorderCore
from .fleetview import agent_card, day_strip, exposure_chart, live_data, live_feed
from .nowview import now_panel
from .present import Describer, gaps, ledger_columns, timeline_rows

templates = Environment(loader=PackageLoader("trade_agent_view"), autoescape=True)
templates.globals["money"] = money
Day = Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")]
SHOW = Literal["all", "trades", "holds", "alerts"]
SCOPE = Literal["recent", "all"]
RAW_SOURCE = Literal["all", "agent", "proxy", "venue", "system", "alert"]
BLOCK_LIMIT = 150
RECENT_EVENTS = 6000  # how far back the log view reads unless asked for all history


def router(fleet: dict[str, RecorderCore]) -> APIRouter:
    pages = APIRouter()

    def load() -> dict:
        data = {}
        for agent_id, core in fleet.items():
            events = core.events()
            incidents = core.incidents()
            data[agent_id] = {"core": core, "events": events, "incidents": incidents,
                              "card": agent_card(core, events, incidents)}
        return data

    def shell(data: dict, page: str, current: str | None = None) -> dict:
        cards = [d["card"] for d in data.values()]
        healthy = sum(c["state"] not in ("alerting", "silent", "down") for c in cards)
        real = any(getattr(getattr(d["core"].venue, "journal", None), "real", False) for d in data.values())
        return {"page": page, "current": current, "nav": cards, "healthy": healthy, "total": len(cards), "real": real,
                "open_incidents": sum(c["state"] == "alerting" for c in cards)}

    def incident_rows(data: dict, only: str | None = None) -> list[dict]:
        rows = [{"agent": a, "id": i.id, "severity": i.severity, "summary": i.summary, "root_cause": i.root_cause,
                 "started": i.started, "alerts": len(i.alerts), "link": f"/agents/{a}/incidents/{i.id}"}
                for a, d in data.items() if only in (None, a) for i in d["incidents"]]
        return sorted(rows, key=lambda r: r["started"], reverse=True)

    def currency_of(data: dict) -> str:
        return next((d["core"].mandate.currency for d in data.values()), "USD")

    def live(data: dict, only: str | None = None) -> dict:
        chosen = {a: d for a, d in data.items() if only in (None, a)}
        now = max(d["core"].clock() for d in chosen.values())
        return live_data({a: d["events"] for a, d in chosen.items()},
                         {a: d["core"].mandate.max_exposure_usd for a, d in chosen.items()}, now,
                         currency=currency_of(chosen))

    def pick_day(logs: list[list], day: str | None) -> tuple[list[dict], str]:
        days = day_strip(logs)
        return days, day or days[-1]["date"]

    # Plain `def`: these run in a worker thread, so reading a long log never stalls the poller.
    @pages.get("/", response_class=HTMLResponse)
    def overview(day: Day = None):
        data = load()
        days, selected = pick_day([d["events"] for d in data.values()], day)
        cards = [d["card"] for d in data.values()]
        chart = exposure_chart({a: d["events"] for a, d in data.items()},
                               {a: d["core"].mandate.max_exposure_usd for a, d in data.items()}, selected,
                               currency_of(data))
        return templates.get_template("overview.html").render(
            **shell(data, "overview"), cards=cards, days=days, day=selected, chart=chart,
            live=live(data), feed=live_feed({a: d["events"] for a, d in data.items()}),
            attention=incident_rows(data)[:6], quiet=[c for c in cards if c["problem"]],
            currency=currency_of(data),
            totals={"position": sum(c["position_usd"] for c in cards), "cap": sum(c["exposure_cap"] for c in cards),
                    "orders": sum(c["orders_sent"] for c in cards), "alerts": sum(c["alerts"] for c in cards)},
            gaps=list(dict.fromkeys(g for d in data.values() for g in gaps(d["events"])[-3:]))[:6])

    @pages.get("/incidents", response_class=HTMLResponse)
    def incident_list():
        data = load()
        return templates.get_template("incidents.html").render(**shell(data, "incidents"),
                                                                rows=incident_rows(data))

    @pages.get("/agents/{agent_id}", response_class=HTMLResponse)
    def agent(agent_id: str, show: SHOW = "all", q: Annotated[str, Query(max_length=100)] = "", day: Day = None,
              scope: SCOPE = "recent"):
        data = load()
        if agent_id not in data:
            raise HTTPException(404, "no such agent")
        d = data[agent_id]
        core, events = d["core"], d["events"]
        days, selected = pick_day([events], day)
        recent = scope == "recent" and len(events) > RECENT_EVENTS
        blocks = filter_blocks(trace(events, core.mandate.max_input_age_seconds, RECENT_EVENTS if recent else None),
                               show, q)[::-1]
        m = core.mandate
        return templates.get_template("agent.html").render(
            **shell(data, "agent", agent_id), card=d["card"], now=now_panel(events, m, core.clock(), d["card"]),
            days=days, day=selected, live=live(data, agent_id),
            chart=exposure_chart({agent_id: events}, {agent_id: m.max_exposure_usd}, selected, m.currency),
            blocks=blocks[:BLOCK_LIMIT], matched=len(blocks), show=show, q=q, scope=scope, recent=recent,
            recent_events=RECENT_EVENTS, poll_ms=15000 if scope == "all" else 1500,
            incidents=incident_rows(data, agent_id),
            mandate={"exposure": m.max_exposure_usd, "order": m.max_order_usd, "age": m.max_input_age_seconds,
                     "instruments": "every coin" if hasattr(core.venue, "journal") else ", ".join(m.instruments),
                     "exits": [f"{r.signal} {r.condition} \u2192 {r.action}" for r in m.exit_rules]},
            gaps=gaps(events)[-5:][::-1])

    def summary(d: Describer, e) -> str:
        """One line for the raw log, covering the types the activity views leave out."""
        p = e.payload
        if e.type == "tool_call":
            return p["tool"].replace("kraken_", "") + ("" if p.get("forwarded", True) else " (blocked)")
        if e.type == "market_snapshot":
            return f"{p['feed']} price ${p['price']:,.0f}"
        if e.type == "fault_injected":
            return f"{p['scenario']} injected"
        if e.type in ("mandate_set", "heartbeat"):
            return e.type.replace("_", " ")
        return d.text(e)

    @pages.get("/agents/{agent_id}/raw", response_class=HTMLResponse)
    def raw(agent_id: str, source: RAW_SOURCE = "all", before: Annotated[int | None, Query(ge=1)] = None,
            limit: Annotated[int, Query(ge=1, le=500)] = 200):
        data = load()
        if agent_id not in data:
            raise HTTPException(404, "no such agent")
        d = data[agent_id]
        events = d["events"]
        wanted = [e for e in events if (before is None or e.seq < before)
                  and (source == "all" or (e.type == "alert" if source == "alert" else e.source == source))]
        page = wanted[-limit:][::-1]
        describer = Describer(events)
        rows = []
        price_at = {}  # the price each event was read at, so dollar amounts are right even for old rows
        for e in events:
            if e.type == "position_snapshot":
                describer.see(e.payload)
            price_at[e.seq] = (describer.price, dict(describer.prices))
        for e in page:
            describer.price, describer.prices = price_at[e.seq]
            rows.append({"seq": e.seq, "time": e.ts.strftime("%H:%M:%S"), "source": e.source, "type": e.type,
                         "text": summary(describer, e), "alert": e.type == "alert", "hash": e.hash[:12],
                         "json": json.dumps(e.to_json(), indent=2)})
        older = page[-1].seq if len(wanted) > len(page) else None
        return templates.get_template("raw.html").render(
            **shell(data, "agent", agent_id), card=d["card"], rows=rows, source=source, older=older, limit=limit,
            event_total=len(events), shown=len(rows))

    @pages.get("/agents/{agent_id}/raw.jsonl", response_class=PlainTextResponse)
    def raw_download(agent_id: str):
        if agent_id not in fleet:
            raise HTTPException(404, "no such agent")
        return "\n".join(json.dumps(e.to_json(), sort_keys=True) for e in fleet[agent_id].events()) + "\n"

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
            chain=build_chain(found, d["events"]),
            ledgers=ledger_columns(found, d["events"]), raw=raw, chain_ok=chain_ok, bad_seq=bad_seq)

    return pages
