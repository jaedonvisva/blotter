import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app

from .world import World


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def web(*worlds):
    return TestClient(create_app([w.core for w in worlds], poll=False), base_url="http://127.0.0.1")


def play(c, w, tmp_path, scenario, agent_id=None):
    agent_id = agent_id or w.core.mandate.agent_id
    rec = Recorder(agent_id, client=c, queue_path=tmp_path / f"q-{agent_id}", clock=w.clock)
    run_scenario(rec, scenario, w.sleep, w.core.activate_fault)


@pytest.fixture
def fleet(tmp_path):
    return World(tmp_path / "a.db", agent_id="alpha"), World(tmp_path / "b.db", agent_id="beta")


def test_empty_recorder_waits_for_the_first_event(tmp_path):
    w = World(tmp_path / "e.db")
    with web(w) as c:
        page = text(c.get("/").text)
        assert c.get("/incidents").status_code == 200
        assert c.get("/agents/nobody").status_code == 404
        assert c.get("/agents/btc-momentum-01/incidents/999").status_code == 404
    assert "1 of 1 agent healthy" in page and "first event" in page
    assert "Nothing needs attention" in page and "btc-momentum-01" in page


def test_overview_shows_every_agent_and_who_needs_attention(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        b.belief(0.0)
        b.sleep(20)
        html = c.get("/").text
    page = text(html)
    assert 'href="/agents/alpha"' in html and 'href="/agents/beta"' in html
    assert "1 of 2 agents healthy" in page
    assert "Agent state diverged from exchange state" in page  # the attention list
    assert re.search(r'href="/agents/alpha/incidents/\d+"', html)
    assert "Alerting" in page and "Healthy" in page


def test_overview_day_selection(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        today = text(c.get("/?day=2026-12-11").text)
        other = text(c.get("/?day=2026-12-01").text)
        bad = c.get("/?day=garbage")
    assert "No activity on this day" not in today and "No activity on this day" in other
    assert bad.status_code == 422


def test_agent_page_reads_the_log_as_one_block_per_decision(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        html = c.get("/agents/alpha").text
        trades = text(c.get("/agents/alpha?show=trades").text)
        alerts = text(c.get("/agents/alpha?show=alerts").text)
        found = text(c.get("/agents/alpha?q=unreconciled").text)
        nothing = text(c.get("/agents/alpha?q=zzzz-not-there").text)
        bad = c.get("/agents/alpha?show=nonsense")
        other = text(c.get("/agents/beta").text)
    page = text(html)
    for expected in ["Buy $4,900 BTC", "momentum up: open a long", "Market buy $4,900", "60% filled", "Alert (D1)",
                     "Buy $4,800 BTC", "Mandate", "$10,000", "Log"]:
        assert expected in page, expected
    assert "Buy $4,900 BTC" in trades and "Position $0" not in trades
    assert "Alert (D1)" in alerts
    assert "Buy $4,800 BTC" in found and "Buy $4,900 BTC" not in found
    assert "Nothing in the log matches" in nothing
    assert bad.status_code == 422
    assert "Buy $4,900" not in other and "Nothing from the agent yet" in other


def test_incident_page_has_all_five_sections_in_order(fleet, tmp_path):
    a, _ = fleet
    with web(a) as c:
        play(c, a, tmp_path, "F1")
        link = re.search(r'href="(/agents/alpha/incidents/\d+)"', c.get("/").text).group(1)
        html = c.get(link).text
    page = text(html)
    order = [html.index(f'id="{s}"') for s in ("header", "timeline", "ledgers", "cause", "raw")]
    assert order == sorted(order)
    for expected in [
        "Critical", "alpha", "Agent state diverged from exchange state",
        "Buy $4,900", "60% filled", "still open", "no open orders", "first divergence",
        "Alert (D1)", "New order sized while divergence is unresolved",
        "Incorrect order-state reconciliation",
        "Reconcile against venue-confirmed fills before sizing new orders",
        "Decision ledger", "Intent ledger", "Venue ledger", "Hash chain verified",
    ]:
        assert expected in page, expected
    highlighted = re.search(r'<tr class="[^"]*divergence">(.*?)</tr>', html, re.S).group(1)
    assert "Agent belief" in text(highlighted) and "no open orders" in text(highlighted)


def test_incident_list_spans_all_agents(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        play(c, b, tmp_path, "F4")
        page = text(c.get("/incidents").text)
    assert "alpha" in page and "beta" in page
    assert "Incorrect order-state reconciliation" in page and "Unhandled order rejection" in page


def test_agent_supplied_text_is_escaped(tmp_path):
    w = World(tmp_path / "e.db")
    w.run(w.core.ingest("decision", {"action": "buy", "size_btc": 0.01, "why": "<script>alert(1)</script>",
                                     "inputs": [], "client_ts": w.now.isoformat()}, "d1"))
    w.belief(0.5)
    w.sleep(20)
    with web(w) as c:
        link = re.search(r'href="(/agents/[^"/]+/incidents/\d+)"', c.get("/").text).group(1)
        pages = [c.get(link).text, c.get("/agents/btc-momentum-01").text, c.get("/").text]
    for html in pages:
        assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in pages[0] and "&lt;script&gt;" in pages[1]


def test_tampered_log_is_reported(tmp_path):
    w = World(tmp_path / "e.db")
    db = sqlite3.connect(tmp_path / "e.db")
    db.execute("DROP TRIGGER events_no_update")
    db.execute("UPDATE events SET agent_id='x' WHERE seq=2")
    db.commit()
    with web(w) as c:
        home, agent = text(c.get("/").text), text(c.get("/agents/btc-momentum-01").text)
    assert "Log tampered at event 2" in home and "Log tampered at event 2" in agent


def test_a_gap_that_hit_every_agent_is_listed_once(tmp_path):
    for name in ("a", "b"):
        w = World(tmp_path / f"{name}.db", agent_id=name)
        w.sleep(10)
    again = [World(tmp_path / f"{name}.db", agent_id=name) for name in ("a", "b")]
    with web(*again) as c:
        page = text(c.get("/").text)
    assert page.count("Recorder was not running from") == 1


def live_payload(html):
    import json
    return json.loads(re.search(r'<script type="application/json" id="live-data">(.*?)</script>', html, re.S).group(1))


def test_pages_update_in_place_instead_of_reloading(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        pages = {path: c.get(path).text for path in ("/", "/agents/alpha", "/incidents")}
    for path, html in pages.items():
        assert 'http-equiv="refresh"' not in html, path
        assert 'data-region="chrome-top"' in html and 'data-region="chrome-rail"' in html, path
    over, agent = pages["/"], pages["/agents/alpha"]
    for html in (over, agent):
        assert 'id="livechart"' in html
    data = live_payload(over)
    assert {x["id"] for x in data["agents"]} == {"alpha", "beta"} and data["window_s"] == 900
    assert [x["id"] for x in live_payload(agent)["agents"]] == ["alpha"]
    assert 'data-region="feed"' in over and 'data-region="cards"' in over and 'data-region="blocks"' in agent
    assert re.search(r'data-key="alpha:\d+"', over) and re.search(r'data-key="block:\d+"', agent)


def test_live_feed_on_the_overview_names_the_agent_and_what_it_did(fleet, tmp_path):
    a, b = fleet
    with web(a, b) as c:
        play(c, a, tmp_path, "F1")
        feed = text(re.search(r'data-region="feed"(.*?)</section>', c.get("/").text, re.S).group(1))
    assert "alpha" in feed and "Market buy $4,900" in feed and "Alert (D1)" in feed


def test_live_polling_script_is_only_on_pages_that_have_live_regions(fleet):
    a, _ = fleet
    with web(a) as c:
        assert "EventSource" not in c.get("/").text
        assert "data-region" in c.get("/").text and "livePoll" in c.get("/").text


def test_log_search_covers_recent_events_by_default_and_all_history_on_request(fleet, tmp_path, monkeypatch):
    import trade_agent_view.web as web_module
    a, _ = fleet
    with web(a) as c:
        play(c, a, tmp_path, "F1")
        monkeypatch.setattr(web_module, "RECENT_EVENTS", 20)
        recent = text(c.get("/agents/alpha?q=Buy").text)
        everything = text(c.get("/agents/alpha?q=Buy&scope=all").text)
        bad = c.get("/agents/alpha?scope=nonsense")
        html_all = c.get("/agents/alpha?scope=all").text
        html_recent = c.get("/agents/alpha").text
    assert "Buy $4,800 BTC" in recent and "Buy $4,900 BTC" not in recent
    assert "Buy $4,900 BTC" in everything and "Buy $4,800 BTC" in everything
    assert "the last 20 events" in recent and "Search all history" in recent
    assert "all history" in everything.lower()
    assert bad.status_code == 422
    assert 'data-poll="15000"' in html_all and 'data-poll="1500"' in html_recent
