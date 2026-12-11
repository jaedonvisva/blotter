import re

from fastapi.testclient import TestClient

from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app

from .world import World


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_empty_recorder_shows_status_and_no_incidents(tmp_path):
    w = World(tmp_path / "e.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        page = text(c.get("/").text)
        assert c.get("/incidents/999").status_code == 404
    assert "Recording" in page and "Exchange reachable" in page and "Log intact" in page
    assert "No incidents" in page


def test_f1_incident_page_has_all_five_sections_in_order(tmp_path):
    w = World(tmp_path / "e.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        rec = Recorder("btc-momentum-01", client=c, queue_path=tmp_path / "q", clock=w.clock)
        run_scenario(rec, "F1", w.sleep, w.core.activate_fault)
        index = c.get("/").text
        link = re.search(r'href="(/incidents/\d+)"', index).group(1)
        html = c.get(link).text
    page = text(html)
    order = [html.index(f'id="{s}"') for s in ("header", "timeline", "ledgers", "cause", "raw")]
    assert order == sorted(order)
    for expected in [
        "Critical", "btc-momentum-01", "Agent state diverged from exchange state",
        "Buy $4,900", "60% filled", "still open", "no open orders", "first divergence",
        "Alert (D1)", "New order sized while divergence is unresolved",
        "Incorrect order-state reconciliation",
        "Reconcile against venue-confirmed fills before sizing new orders",
        "Decision ledger", "Intent ledger", "Venue ledger", "Hash chain verified",
    ]:
        assert expected in page, expected
    highlighted = re.search(r'<tr class="[^"]*divergence">(.*?)</tr>', html, re.S).group(1)
    assert "Agent belief" in text(highlighted) and "no open orders" in text(highlighted)


def test_agent_supplied_text_is_escaped(tmp_path):
    w = World(tmp_path / "e.db")
    w.run(w.core.ingest("decision", {"action": "buy", "size_btc": 0.01, "why": "<script>alert(1)</script>",
                                     "inputs": [], "client_ts": w.now.isoformat()}, "d1"))
    w.belief(0.5)
    w.sleep(20)
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        link = re.search(r'href="(/incidents/\d+)"', c.get("/").text).group(1)
        html = c.get(link).text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_tampered_log_is_reported(tmp_path):
    import sqlite3
    w = World(tmp_path / "e.db")
    db = sqlite3.connect(tmp_path / "e.db")
    db.execute("DROP TRIGGER events_no_update")
    db.execute("UPDATE events SET agent_id='x' WHERE seq=2")
    db.commit()
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        assert "Log tampered at event 2" in text(c.get("/").text)
