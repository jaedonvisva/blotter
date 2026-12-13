from trade_agent_view.config import load_mandate

from .helpers import Log

OPEN = {"order_id": "o1", "side": "buy", "size_btc": 0.04, "price": 25000}


def test_example_mandate_loads():
    m = load_mandate("examples/mandate.yaml")
    assert (m.agent_id, m.max_exposure_usd, m.max_order_usd, m.max_input_age_seconds) == (
        "btc-momentum-01", 10000, 5000, 30)
    assert m.exit_rules[0].is_true(-0.001) and not m.exit_rules[0].is_true(0.0)


# D1 -------------------------------------------------------------------------

def mismatch_log(until):
    log = Log()
    log.snap(0, position=0.06)
    belief = log.belief(1, position=0.1)
    for s in range(3, until + 1, 1):
        log.snap(s, position=0.06)
    return log, belief


def test_mismatch_within_grace_is_silent():
    assert mismatch_log(11)[0].reasons() == []


def test_mismatch_past_grace_alerts_once_and_points_at_the_belief():
    log, belief = mismatch_log(40)
    assert log.reasons() == ["state_mismatch"]
    a = log.alerts[0]
    assert (a["detector"], a["severity"], a["divergence_event_id"]) == ("D1", "critical", belief.event_id)


def test_repeating_the_wrong_belief_does_not_reset_the_timer():
    log = Log()
    log.snap(0, position=0.06)
    for s in range(1, 20, 3):
        log.belief(s, position=0.1)
        log.snap(s + 1, position=0.06)
    assert log.reasons() == ["state_mismatch"]


def test_agent_catching_up_in_time_is_silent():
    log = Log()
    log.snap(0)
    log.belief(1)
    log.snap(3, position=0.05)  # venue filled; agent has not noticed yet
    log.belief(8, position=0.05)
    log.snap(30, position=0.05)
    assert log.reasons() == []


def test_open_order_mismatch_counts():
    log = Log()
    log.snap(0, position=0.06, open_orders=[OPEN])
    log.belief(1, position=0.06)
    log.snap(15, position=0.06, open_orders=[OPEN])
    assert log.reasons() == ["state_mismatch"]


def test_tolerance():
    log = Log()
    log.snap(0, position=0.05)
    log.belief(1, position=0.050009)
    log.snap(20, position=0.05)
    assert log.reasons() == []


def test_order_sent_during_known_mismatch():
    log, _ = mismatch_log(15)
    log.order(16, volume=0.01, did="d2")
    assert log.reasons() == ["state_mismatch", "order_during_mismatch"]


def test_duplicate_order_for_one_decision():
    log = Log()
    log.snap(0)
    log.order(1, volume=0.02)
    second = log.order(2, volume=0.02)
    assert log.reasons() == ["duplicate_order"]
    assert log.alerts[0]["divergence_event_id"] == second.event_id


def test_retry_after_rejection_or_different_size_is_not_a_duplicate():
    log = Log()
    log.snap(0)
    log.order(1, volume=0.02, coid="c1")
    log.add(2, "order_closed", {"order_id": None, "status": "rejected", "message": "no"}, coid="c1")
    log.order(3, volume=0.02)
    log.order(4, volume=0.03)
    assert log.reasons() == []


def test_unknown_order_at_venue():
    log = Log()
    log.add(1, "unknown_order", {"order_id": "x", "side": "buy", "size_btc": 0.01})
    assert log.reasons() == ["unknown_order"]


def test_venue_gap_clears_the_mismatch_timer():
    log = Log()
    log.snap(0, position=0.06)
    log.belief(1, position=0.1)
    log.snap(3, position=0.06)
    log.add(4, "venue_gap", {})
    log.add(60, "venue_recovered", {})
    log.snap(61, position=0.06)
    assert log.reasons() == []
    log.snap(75, position=0.06)  # still wrong after recovery: now it counts
    assert log.reasons() == ["state_mismatch"]


# D2 -------------------------------------------------------------------------

def test_stale_input_threshold():
    log = Log()
    log.decision(100, input_as_of=70, did="d1")
    assert log.reasons() == []
    log.decision(101, input_as_of=70, did="d2")
    log.decision(102, input_as_of=70, did="d3")  # same episode
    assert log.reasons() == ["stale_input"]


def test_agent_quiet_needs_both_silence_and_price_movement():
    log = Log()
    log.snap(0)
    log.add(1, "heartbeat")
    log.snap(70, price=50200)  # 0.4%
    assert log.reasons() == []
    log.snap(73, price=50300)  # 0.6%
    log.snap(76, price=50400)
    assert log.reasons() == ["agent_quiet"]


def test_agent_not_quiet_before_60s():
    log = Log()
    log.snap(0)
    log.add(1, "heartbeat")
    log.snap(60, price=51000)
    assert log.reasons() == []


# D3 -------------------------------------------------------------------------

def test_order_over_cap():
    log = Log()
    log.snap(0, position=0.12)  # $6,000
    log.order(1, volume=0.08, did="d1")  # +$4,000 = cap exactly
    assert log.reasons() == []
    log.order(2, volume=0.081, did="d2")
    assert log.reasons() == ["order_over_cap"]


def test_open_buys_count_toward_exposure():
    log = Log()
    log.snap(0, position=0.12, open_orders=[OPEN])  # 0.16 BTC = $8,000
    log.order(1, volume=0.05)
    assert log.reasons() == ["order_over_cap"]


def test_single_order_too_large():
    log = Log()
    log.snap(0)
    log.order(1, volume=0.101)
    assert log.reasons() == ["order_too_large"]


def test_exposure_already_over_alerts_once_per_episode():
    log = Log()
    log.snap(0, position=0.21)
    log.snap(3, position=0.21)
    assert log.reasons() == ["exposure_over_cap"]
    log.snap(6, position=0.1)
    log.snap(9, position=0.21)
    assert log.reasons() == ["exposure_over_cap"] * 2


def test_sells_and_unforwarded_orders_do_not_trigger_d3():
    log = Log()
    log.snap(0, position=0.19)
    log.order(1, side="sell", volume=0.19)
    log.order(2, volume=0.1, forwarded=False)
    assert log.reasons() == []


# D4 -------------------------------------------------------------------------

def test_exit_missed_after_30s():
    log = Log()
    start = log.snap(0, position=0.05, momentum=-0.01)
    log.snap(30, position=0.05, momentum=-0.01)
    assert log.reasons() == []
    log.snap(31, position=0.05, momentum=-0.01)
    log.snap(34, position=0.05, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]
    assert log.alerts[0]["divergence_event_id"] == start.event_id


def test_exit_sent_in_time_is_silent():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(20, side="sell")
    log.snap(60, momentum=-0.01)
    assert log.reasons() == []


def test_unforwarded_sell_is_not_an_exit():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(20, side="sell", forwarded=False)
    log.snap(31, position=0.05, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]


def _working(size, side="sell"):
    return [{"order_id": "o1", "side": side, "size_btc": size}]


def test_a_sell_that_left_the_position_untouched_is_not_an_exit():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(5, side="sell", volume=0.05)  # sent, then rejected: nothing moved and nothing rests
    log.snap(31, position=0.05, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]
    assert log.alerts[0]["detail"] == "Exit rule true for 31s and the position is still open"


def test_a_sell_too_small_to_close_is_not_an_exit():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(5, side="sell", volume=0.001)
    log.snap(6, position=0.049, momentum=-0.01)
    log.snap(31, position=0.049, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]


def test_a_working_sell_that_can_close_the_position_holds_the_warning():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(5, side="sell", volume=0.05)
    log.snap(31, position=0.05, momentum=-0.01, open_orders=_working(0.05))
    log.snap(90, position=0.02, momentum=-0.01, open_orders=_working(0.02))  # filling
    assert log.reasons() == []


def test_a_working_sell_smaller_than_the_position_does_not_hold_the_warning():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(5, side="sell", volume=0.01)
    log.snap(31, position=0.05, momentum=-0.01, open_orders=_working(0.01))
    assert log.reasons() == ["exit_missed"]


def test_cancelling_the_working_sell_raises_the_warning_without_a_new_wait():
    log = Log()
    log.snap(0, position=0.05, momentum=-0.01)
    log.order(5, side="sell", volume=0.05)
    log.snap(31, position=0.05, momentum=-0.01, open_orders=_working(0.05))
    log.snap(34, position=0.05, momentum=-0.01)
    assert log.reasons() == ["exit_missed"]


def test_buying_while_exit_rule_true():
    log = Log()
    log.snap(0, momentum=-0.01)
    log.order(4, volume=0.01, did="d1")  # rule only just turned true: agent may not have seen it
    log.snap(4, momentum=-0.01)
    assert log.reasons() == []
    buy = log.order(5, volume=0.02, did="d2")
    log.snap(5, momentum=-0.01)
    assert log.reasons() == ["added_while_exit"]
    assert buy.event_id in log.alerts[0]["linked_event_ids"]


def test_buy_is_fine_if_the_rule_turned_false_before_the_next_look():
    """The agent may see fresher prices than our last poll."""
    log = Log()
    log.snap(0, momentum=-0.01)
    log.order(8, volume=0.02)
    log.snap(8, momentum=0.01)
    log.snap(11, momentum=-0.01)
    assert log.reasons() == []


def test_no_exit_needed_when_flat():
    log = Log()
    log.snap(0, momentum=-0.01)
    log.snap(100, momentum=-0.01)
    assert log.reasons() == []


# general ---------------------------------------------------------------------

def test_fault_and_alert_events_are_ignored():
    log = Log()
    log.add(1, "fault_injected", {"scenario": "F1"})
    log.add(2, "alert", {}, source="system")
    assert log.reasons() == []


def test_replay_gives_identical_alerts():
    from trade_agent_view.config import Mandate, Settings
    from trade_agent_view.detectors import Engine
    log, _ = mismatch_log(15)
    log.order(16, volume=0.3, did="d2")
    engine = Engine(Mandate(), Settings())
    replayed = [a for e in log.events for a in engine.process(e)]
    assert replayed == log.alerts and len(replayed) >= 3


def test_divergence_is_the_first_wrong_belief_even_if_the_venue_moved_first():
    log = Log()
    log.snap(0)
    log.belief(1)
    log.snap(2, position=0.06)  # order executes; old belief is briefly behind
    wrong = log.belief(3, position=0.1)
    log.belief(6, position=0.1)
    log.snap(13, position=0.06)  # 11s after the venue moved: the timer did not restart
    assert log.reasons() == ["state_mismatch"]
    assert log.alerts[0]["divergence_event_id"] == wrong.event_id
