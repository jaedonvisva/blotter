from trade_agent_view.config import Mandate, Settings
from trade_agent_view.incidents import build_incidents

from .helpers import Log


def with_alerts(log):
    """Interleave the engine's alerts into the stream, as the recorder does."""
    from trade_agent_view.config import Mandate, Settings
    from trade_agent_view.detectors import Engine
    from trade_agent_view.events import Event

    engine, out = Engine(Mandate(), Settings()), []

    def add(e):
        out.append(Event(e.event_id, len(out) + 1, e.agent_id, e.ts, e.source, e.type, e.decision_id,
                         e.client_order_id, e.payload, "", ""))

    for e in log.events:
        add(e)
        for i, a in enumerate(engine.process(e)):
            add(Event(f"alert-{e.event_id}-{i}", 0, "a1", e.ts, "system", "alert", None, None, a, "", ""))
    return out


def incidents(log):
    return build_incidents(with_alerts(log), Mandate(), Settings())


def only(log):
    found = incidents(log)
    assert len(found) == 1, found
    return found[0]


def mismatch(log, believed=0.1, actual=0.06, t=0):
    log.snap(t, position=actual)
    belief = log.belief(t + 1, position=believed)
    log.snap(t + 15, position=actual)
    return belief


def test_overstated_position_is_a_reconciliation_failure():
    log = Log()
    belief = mismatch(log)
    i = only(log)
    assert i.root_cause == "Incorrect order-state reconciliation"
    assert i.suggested_fix == "Reconcile against venue-confirmed fills before sizing new orders"
    assert i.first_divergence.event_id == belief.event_id
    assert (i.severity, i.summary) == ("critical", "Agent state diverged from exchange state")


def test_believing_a_rejected_order_filled():
    log = Log()
    log.snap(0)
    log.order(1, coid="c1")
    log.add(1, "order_closed", {"order_id": None, "status": "rejected", "message": "no funds"}, coid="c1")
    belief = log.belief(2, position=0.05)
    log.snap(15)
    i = only(log)
    assert i.root_cause == "Unhandled order rejection"
    assert i.first_divergence.event_id == belief.event_id


def test_duplicate_order_is_unsafe_retry():
    log = Log()
    log.snap(0)
    log.order(1)
    second = log.order(3)
    i = only(log)
    assert i.root_cause == "Unsafe retry (missing idempotency)"
    assert i.first_divergence.event_id == second.event_id


def test_stale_data_wins_over_exit_rule():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    stale = log.decision(45, input_as_of=1)
    log.snap(46, position=0.05, momentum=-0.01)
    i = only(log)
    assert {a.payload["detector"] for a in i.alerts} == {"D2", "D4"}
    assert i.root_cause == "Stale market data"
    assert i.first_divergence.event_id == stale.event_id


def test_missed_exit_is_non_adherence():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.snap(31, position=0.05, momentum=-0.01)
    i = only(log)
    assert (i.root_cause, i.severity) == ("Strategy non-adherence", "high")


def test_anything_else_is_unclassified_but_still_shown():
    log = Log()
    log.add(1, "unknown_order", {"order_id": "x", "side": "buy", "size_btc": 0.01})
    i = only(log)
    assert i.root_cause == "Unclassified"
    assert i.timeline and i.first_divergence.type == "unknown_order"


def test_alerts_far_apart_are_separate_incidents():
    def unknown(gap):
        log = Log()
        log.add(0, "unknown_order", {"order_id": "x", "side": "buy", "size_btc": 0.01})
        log.add(gap, "unknown_order", {"order_id": "y", "side": "buy", "size_btc": 0.01})
        return incidents(log)

    assert len(unknown(600)) == 1
    two = unknown(601)
    assert len(two) == 2 and two[0].id != two[1].id
    assert all(e.payload.get("order_id") != "x" for e in two[1].timeline)


def test_timeline_is_ordered_and_skips_routine_snapshots():
    log = Log()
    log.decision(0)
    mismatch(log, t=0)
    types = [e.type for e in only(log).timeline]
    assert types == ["decision", "belief", "alert"]
