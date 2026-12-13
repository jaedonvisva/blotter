"""Cases where a warning used to stay silent, or said something false."""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from trade_agent_view.sdk import Recorder, RecorderUnavailable
from trade_agent_view.server import create_app
from trade_agent_view.venue import FakeVenue, ToolResult

from .helpers import Log, at
from .world import World

AGENT = "btc-momentum-01"


def _executed(log, coid):
    log.add(2, "order_ack", {"order_id": coid + "-v", "side": "buy", "volume": 0.05, "price": 50000, "status": "filled"},
            coid=coid)


def _told(log, s, coid, is_error):
    log.add(s, "agent_told", {"tool": "kraken_paper_buy", "is_error": is_error}, source="proxy", coid=coid)


# -- duplicates ---------------------------------------------------------------

@pytest.mark.parametrize("first,second", [(None, None), ("d1", "d2")])
def test_resending_an_order_that_went_through_after_an_error_reply_is_a_duplicate(first, second):
    log = Log()
    log.snap(0)
    log.order(1, did=first, coid="a")
    _executed(log, "a")
    _told(log, 3, "a", is_error=True)
    log.order(5, did=second, coid="b")
    assert "duplicate_order" in log.reasons()


def test_the_same_order_twice_after_a_success_reply_is_not_called_a_retry():
    log = Log()
    log.snap(0)
    log.order(1, did=None, coid="a")
    _executed(log, "a")
    _told(log, 3, "a", is_error=False)
    log.order(5, did=None, coid="b")
    assert log.reasons() == []


def test_retrying_an_order_that_never_reached_the_exchange_is_not_a_duplicate():
    log = Log()
    log.snap(0)
    log.order(1, did=None, coid="a")
    _told(log, 3, "a", is_error=True)  # nothing was executed
    log.order(5, did=None, coid="b")
    assert log.reasons() == []


# -- old data -----------------------------------------------------------------

class TellsTime(FakeVenue):
    async def call(self, tool, args):
        if tool == "kraken_server_time":
            return ToolResult({"unixtime": int(self.clock().timestamp())})
        return await super().call(tool, args)

@pytest.mark.parametrize("tool,args", [("kraken_server_time", {}), ("kraken_ticker", {"pairs": ["ETHUSD"]})])
def test_a_call_with_no_btc_price_does_not_refresh_the_data_age(tmp_path, tool, args):
    w = World(tmp_path / "e.db", venue=TellsTime(clock=None))
    w.call("kraken_ticker", pairs=["BTCUSD"])
    w.sleep(99)
    w.call(tool, **args)
    w.sleep(1)
    w.buy(0.01)
    assert w.reasons() == ["stale_input"]


def test_a_decision_that_lists_no_inputs_is_held_to_the_data_the_agent_was_given():
    log = Log()
    log.snap(0)
    log.add(0, "agent_told", {"tool": "kraken_ticker", "is_error": False, "as_of": at(0)}, source="proxy")
    log.add(100, "decision", {"action": "buy", "size_btc": .05, "why": "x", "client_ts": at(100), "inputs": []},
            decision_id="d1")
    log.order(101)
    assert log.reasons() == ["stale_input"]


# -- gaps in watching ---------------------------------------------------------

def test_an_oversized_order_right_after_a_gap_is_still_flagged():
    log = Log()
    log.snap(0)
    log.add(1, "venue_gap", {})
    log.order(2, volume=1.0)
    assert "order_too_large" in log.reasons()


def _gappy(log, rounds, **snap):
    for k in range(rounds):
        for s in (0, 3, 6):
            log.snap(k * 9 + s, **snap)
        log.add(k * 9 + 8, "venue_gap", {})


def test_frequent_gaps_do_not_hide_a_wrong_position():
    log = Log()
    log.belief(0, position=0.05)
    _gappy(log, 3, position=0.0)
    assert log.reasons() == ["state_mismatch"]


def test_frequent_gaps_do_not_hide_a_missed_exit():
    log = Log()
    _gappy(log, 7, position=0.05, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]


def test_a_sell_resting_too_long_stops_holding_the_exit_warning():
    log = Log()
    resting = [{"order_id": "o1", "side": "sell", "size_btc": 0.05}]
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(3, side="sell", volume=0.05)
    for s in range(3, 121, 3):
        log.snap(s, position=0.05, momentum=-0.01, open_orders=resting)
    assert log.reasons() == []
    log.snap(126, position=0.05, momentum=-0.01, open_orders=resting)
    assert log.reasons() == ["exit_missed"]


# -- an order whose reply was lost ---------------------------------------------

class LosesReplies(FakeVenue):
    """The exchange accepts the order; the answer never arrives."""

    async def call(self, tool, args):
        result = await super().call(tool, args)
        if tool == "kraken_paper_buy":
            raise ConnectionError("timed out")
        return result


def test_an_order_whose_reply_was_lost_is_not_reported_as_one_the_recorder_never_saw(tmp_path):
    w = World(tmp_path / "e.db", venue=LosesReplies(clock=None))
    assert w.buy(0.01).is_error
    w.sleep(12)
    assert "unknown_order" not in w.reasons()
    intent = w.events("order_intent")[0]
    ack = w.events("order_ack")[0]
    assert ack.client_order_id == intent.client_order_id and ack.payload["recovered"] is True
    assert w.buy(0.01).is_error
    assert "duplicate_order" in w.reasons()


# -- the SDK's outage queue ----------------------------------------------------

def _down():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    return httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://127.0.0.1")


def _client(w):
    return TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1")


def _sdk(w, client, tmp_path):
    return Recorder(AGENT, client=client, queue_path=tmp_path / "queue.jsonl", clock=w.clock)


def _agent_events(w):
    return [e.type for e in w.events() if e.source == "agent"]


def test_events_queued_for_one_log_are_not_replayed_into_another(tmp_path):
    first, second = World(tmp_path / "a.db"), World(tmp_path / "b.db")
    with _client(first) as client:
        _sdk(first, client, tmp_path).heartbeat()  # learns which log it is writing to
    _sdk(first, _down(), tmp_path).belief(0.05, [])
    with _client(second) as client:
        _sdk(second, client, tmp_path).heartbeat()
    assert _agent_events(second) == ["heartbeat"]
    assert "belief" in (tmp_path / "queue.undelivered.jsonl").read_text()


def test_queued_events_of_unknown_origin_expire(tmp_path):
    w = World(tmp_path / "a.db")
    _sdk(w, _down(), tmp_path).belief(0.05, [])
    w.sleep(1200)
    with _client(w) as client:
        _sdk(w, client, tmp_path).heartbeat()
    assert _agent_events(w) == ["heartbeat"]


def test_each_recorder_address_has_its_own_queue():
    one, two = Recorder(AGENT, url="http://127.0.0.1:8787"), Recorder(AGENT, url="http://127.0.0.1:8799")
    assert one.queue != two.queue


# -- the fault switch ----------------------------------------------------------

def test_faults_cannot_be_switched_on_unless_the_recorder_was_started_for_it(tmp_path):
    w = World(tmp_path / "a.db")
    with _client(w) as client:
        r = client.post("/api/fault", json={"scenario": "F4"})
    assert r.status_code == 403 and "--allow-faults" in r.json()["detail"]
    assert w.core.faults.scenario is None
