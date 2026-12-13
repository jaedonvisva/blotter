"""Regressions found reviewing the finished branch."""
import asyncio
import stat

import pytest
from fastapi.testclient import TestClient

from trade_agent_view.sdk import Recorder
from trade_agent_view.server import create_app
from trade_agent_view.venue import KrakenVenue

from .helpers import Log
from .world import World


@pytest.fixture
def w(tmp_path):
    return World(tmp_path / "e.db")


def test_limit_that_fills_between_two_reads_still_gets_closed(w):
    w.buy(0.01, type="limit", price="49000")
    original = w.venue.call
    raced = []

    async def fill_after_orders_are_listed(tool, args):
        result = await original(tool, args)
        if tool == "kraken_paper_orders" and not raced:
            raced.append(1)
            w.venue.price = 48000
        return result

    w.venue.call = fill_after_orders_are_listed
    w.sleep(9)
    assert [e.payload["status"] for e in w.events("order_closed")] == ["filled"]
    assert len(w.events("fill")) == 1


def test_belief_times_in_other_timezones_are_compared_as_times():
    log = Log()
    log.snap(0, position=0.05)
    log.add(1, "belief", {"position_btc": 0.2, "open_orders": [], "client_ts": "2026-12-11T10:00:01+00:00"})
    # Two seconds later, written as UTC-5: sorts earlier as text.
    log.add(3, "belief", {"position_btc": 0.05, "open_orders": [], "client_ts": "2026-12-11T05:00:03-05:00"})
    log.snap(20, position=0.05)
    assert log.reasons() == []


def test_non_numeric_decision_size_is_refused(w):
    with pytest.raises(ValueError):
        w.run(w.core.ingest("decision", {"action": "buy", "size_btc": "lots", "inputs": [],
                                         "client_ts": w.now.isoformat()}, "d1"))


def test_half_written_queue_line_does_not_crash_the_agent(w, tmp_path):
    queue = tmp_path / "q.jsonl"
    queued = '{"agent_id": "btc-momentum-01", "type": "heartbeat", "payload": {}, "queued_at": "%s"}' % w.now.isoformat()
    queue.write_text(queued + '\n{"agent_id": "btc-')
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as client:
        Recorder("btc-momentum-01", client=client, queue_path=queue, clock=w.clock).heartbeat()
    assert len(w.events("heartbeat")) == 2 and not queue.exists()


def test_unexpected_venue_response_is_recorded_as_a_gap(w):
    original = w.venue.call

    async def changed_shape(tool, args):
        result = await original(tool, args)
        if tool == "kraken_paper_balance":
            result.data = {"balances": None}
        return result

    w.venue.call = changed_shape
    w.sleep(6)
    assert len(w.events("venue_gap")) == 1


def test_gaps_in_watching_are_shown_on_the_front_page(tmp_path):
    w = World(tmp_path / "e.db")
    w.venue.down = True
    w.sleep(30)
    w.venue.down = False
    w.sleep(6)
    w.now = w.now.replace(hour=11)  # recorder off for a while, then restarted
    again = World(tmp_path / "e.db", venue=w.venue)
    with TestClient(create_app(again.core, poll=False), base_url="http://127.0.0.1") as c:
        page = c.get("/").text
    assert "Gaps in watching" in page
    assert "Exchange unreachable from 10:00:03 to 10:00:33" in page
    assert "Recorder was not running from 10:00:36" in page


def test_kraken_server_that_never_answers_is_a_connection_error(tmp_path):
    binary = tmp_path / "hang"
    binary.write_text("#!/bin/sh\nexec sleep 5\n")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)

    async def go():
        venue = KrakenVenue(str(binary), "x", timeout=0.3)
        try:
            await venue.call("kraken_ticker", {})
        finally:
            await venue.close()

    with pytest.raises(ConnectionError):
        asyncio.run(go())


def test_machine_sleeping_is_recorded_as_a_gap_and_resets_the_timers(w):
    w.belief(0.5)            # wrong: the venue holds nothing
    w.sleep(6)
    w.now += __import__("datetime").timedelta(minutes=6)   # lid closed: no polls, no events
    w.sleep(3)
    stalls = w.events("recorder_stalled")
    assert len(stalls) == 1 and stalls[0].payload["seconds"] == pytest.approx(363, abs=4)
    assert w.reasons() == []  # the mismatch timer restarted instead of counting the sleep as time
    w.sleep(15)
    assert w.reasons() == ["state_mismatch"]  # and a real, continuing mismatch is still caught


def test_short_delays_are_not_called_stalls(w):
    w.sleep(60)
    assert w.events("recorder_stalled") == []


def test_stall_shows_on_the_front_page(w):
    w.now += __import__("datetime").timedelta(minutes=6)
    w.sleep(3)
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        page = c.get("/").text
    assert "Gaps in watching" in page and "Recorder was paused (machine asleep or stalled)" in page
