"""What the overview and agent pages are built from: grouped log traces, agent cards, day strip, exposure chart."""
import pytest
from fastapi.testclient import TestClient

from trade_agent_view.activity import filter_blocks, trace
from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.fleetview import agent_card, day_strip, exposure_chart
from trade_agent_view.incidents import build_incidents
from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app

from .world import World


def played(tmp_path, scenario, agent_id="alpha"):
    w = World(tmp_path / f"{agent_id}.db", agent_id=agent_id)
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        rec = Recorder(agent_id, client=c, queue_path=tmp_path / f"q{agent_id}", clock=w.clock)
        run_scenario(rec, scenario, w.sleep, w.core.activate_fault)
    return w


def test_trace_groups_each_decision_with_what_followed_it(tmp_path):
    blocks = trace(played(tmp_path, "F1").events())
    trades = [b for b in blocks if b["has_order"]]
    assert [b["title"].split(":")[0] for b in trades] == ["Buy $4,900 BTC", "Buy $4,800 BTC"]
    first = trades[0]
    kinds = [line["kind"] for line in first["lines"]]
    assert "Order" in kinds and "Venue" in kinds and "Belief" in kinds
    assert any(line["kind"] == "Alert (D1)" for line in first["lines"]) and first["tone"] == "alert"
    assert first["why"].startswith("momentum up")
    assert trades[1]["alerts"] == 1  # "order sized while divergence is unresolved"
    assert [b["first_seq"] for b in blocks] == sorted(b["first_seq"] for b in blocks)


def test_a_long_run_of_identical_holds_becomes_one_block_and_flags_stale_data(tmp_path):
    blocks = trace(played(tmp_path, "F2").events())
    holds = [b for b in blocks if b["tone"] in ("hold", "alert") and b["count"] > 1]
    assert holds and max(b["count"] for b in holds) >= 10
    assert any(b["stale"] for b in blocks)


def test_orders_with_no_decision_are_called_out(tmp_path):
    blocks = trace(played(tmp_path, "F5").events())
    orphans = [b for b in blocks if b["title"] == "Orders sent with no decision logged"]
    assert len(orphans) == 1
    sells = [line for line in orphans[0]["lines"] if line["kind"] == "Order"]
    assert len(sells) >= 3 and all("blocked" in line["text"] for line in sells)


def test_filters_by_kind_and_text(tmp_path):
    blocks = trace(played(tmp_path, "F1").events())
    assert all(b["has_order"] for b in filter_blocks(blocks, "trades", ""))
    assert all(b["alerts"] for b in filter_blocks(blocks, "alerts", ""))
    assert filter_blocks(blocks, "all", "$4,800") and not filter_blocks(blocks, "all", "nonexistent-text")
    assert len(filter_blocks(blocks, "all", "")) == len(blocks)
    with pytest.raises(KeyError):
        filter_blocks(blocks, "nonsense", "")


def card(w):
    events = w.events()
    return agent_card(w.core, events, build_incidents(events, w.core.mandate, w.core.settings))


def test_card_for_an_agent_with_an_active_incident(tmp_path):
    w = played(tmp_path, "F1")
    c = card(w)
    assert c["id"] == "alpha" and c["state"] == "alerting"
    assert c["orders_sent"] == 2 and c["alerts"] >= 2 and c["incidents"] >= 1
    assert c["position_usd"] > 5000 and c["exposure_cap"] == 10000
    assert {d["kind"] for d in c["dots"]} <= {"decision", "order", "alert"} and c["dots"]
    assert any(d["kind"] == "alert" for d in c["dots"]) and len(c["dots"]) <= 60
    assert c["incident_link"].startswith("/agents/alpha/incidents/")


def test_card_states(tmp_path):
    quiet = World(tmp_path / "q.db", agent_id="quiet")
    quiet.sleep(20)
    assert card(quiet)["state"] == "waiting"  # polled, but the agent has never said anything
    talker = World(tmp_path / "t.db", agent_id="talker")
    talker.belief(0.0)
    talker.sleep(20)
    assert card(talker)["state"] == "ok"
    talker.sleep(90)  # the agent goes quiet for longer than quiet_s
    assert card(talker)["state"] == "silent"
    talker.core.in_gap = True
    assert card(talker)["state"] == "down"


def test_day_strip_ends_at_the_latest_day_and_marks_alert_days(tmp_path):
    events = played(tmp_path, "F1").events()
    days = day_strip(events, count=13)
    assert len(days) == 13 and days[-1]["date"] == "2026-12-11" and days[-1]["alerts"] >= 2
    assert days[0]["date"] == "2026-11-29" and days[0]["alerts"] == 0
    assert days[-1]["weekday"] == "Fri" and days[-1]["day"] == "11"


def test_exposure_chart_draws_the_agents_exposure_against_its_cap(tmp_path):
    w = played(tmp_path, "F1")
    chart = exposure_chart({"alpha": w.events()}, {"alpha": 10000}, "2026-12-11")
    assert chart["line"].startswith("M") and chart["area"].endswith("Z")
    assert 0 < chart["cap_y"] < chart["floor_y"]
    assert len(chart["x_labels"]) == 5 and chart["x_labels"][0]["text"] < chart["x_labels"][-1]["text"]
    assert chart["alert_marks"] and chart["order_marks"]
    assert chart["y_labels"][0]["text"] == "$0"


def test_exposure_chart_with_no_data_that_day(tmp_path):
    w = played(tmp_path, "F1")
    assert exposure_chart({"alpha": w.events()}, {"alpha": 10000}, "2026-12-01") is None


@pytest.mark.parametrize("agent_id, initials", [
    ("btc-momentum-01", "M1"), ("btc-momentum-02", "M2"), ("btc-careful-03", "C3"),
    ("alpha", "AL"), ("my_agent", "MA"), ("x", "X"),
])
def test_initials_tell_similar_agent_ids_apart(tmp_path, agent_id, initials):
    w = World(tmp_path / "i.db", agent_id=agent_id)
    assert agent_card(w.core, w.events(), [])["initials"] == initials


# -- live view -------------------------------------------------------------------------------------------------

def test_live_data_sends_only_the_points_where_exposure_changed(tmp_path):
    from trade_agent_view.fleetview import live_data

    w = played(tmp_path, "F1")
    ev = w.events()
    data = live_data({"alpha": ev}, {"alpha": 10000}, now=ev[-1].ts, window_s=900)
    a = data["agents"][0]
    snaps = [e for e in ev if e.type == "position_snapshot"]
    assert a["id"] == "alpha" and a["cap"] == 10000 and a["initials"] == "AL"
    assert 2 <= len(a["points"]) < len(snaps)  # unchanged polls are dropped
    assert all(len(p) == 2 and p[0] > 1e12 for p in a["points"])  # [epoch ms, dollars]
    assert a["points"][-1][0] == int(snaps[-1].ts.timestamp() * 1000)  # but the latest reading always goes
    assert len(a["orders"]) == 2 and len(a["alerts"]) >= 2
    assert data["window_s"] == 900 and data["now_ms"] == int(ev[-1].ts.timestamp() * 1000)
    import json
    json.dumps(data)


def test_live_data_window_clips_old_history_but_keeps_the_value_it_started_from(tmp_path):
    from datetime import timedelta
    from trade_agent_view.fleetview import live_data

    ev = played(tmp_path, "F1").events()
    late = ev[-1].ts + timedelta(minutes=30)
    a = live_data({"alpha": ev}, {"alpha": 10000}, now=late, window_s=60)["agents"][0]
    assert a["orders"] == [] and a["alerts"] == []
    assert len(a["points"]) == 1 and a["points"][0][1] > 5000  # still holding what it held


def test_live_feed_lists_what_matters_newest_first(tmp_path):
    from trade_agent_view.fleetview import live_feed

    a = played(tmp_path, "F1", "alpha")
    (tmp_path / "x").mkdir()
    b = played(tmp_path / "x", "F4", "beta")
    items = live_feed({"alpha": a.events(), "beta": b.events()}, limit=40)
    kinds = {i["kind"].split(" (")[0] for i in items}
    assert kinds <= {"Decision", "Order", "Venue", "Alert", "Fault"}
    assert {"alpha", "beta"} == {i["agent"] for i in items}
    assert len({i["key"] for i in items}) == len(items)
    keys = [(i["sort"]) for i in items]
    assert keys == sorted(keys, reverse=True)
    assert not any(i["text"].startswith("Hold") for i in items)
    assert len(live_feed({"alpha": a.events()}, limit=3)) == 3
