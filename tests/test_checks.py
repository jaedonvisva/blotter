"""Each scripted agent must actually do the thing its scenario is meant to test.

The detectors prove the recorder noticed. These prove the agent behaved as the scenario claims, from the log alone,
so a scenario that quietly stopped misbehaving would fail here even if some detector still fired.
"""
import pytest

from trade_agent_view.agent.checks import check_behaviour

from .test_scenarios import EXPECTED, run


@pytest.mark.parametrize("scenario", EXPECTED)
def test_scripted_agent_does_what_its_scenario_claims(tmp_path, scenario):
    w, _ = run(tmp_path, scenario)
    checks = check_behaviour(scenario, w.events())
    assert len(checks) >= 3
    failed = [c for c in checks if not c.ok]
    assert not failed, [(c.name, c.detail) for c in failed]


@pytest.mark.parametrize("scenario, other", [("F1", "F4"), ("F2", "F5"), ("F3", "F1"), ("F4", "F3"), ("F5", "F2"), ("F6", "F2"), ("F6", "F1"), ("F2", "F6")])
def test_checks_fail_on_a_different_scenarios_log(tmp_path, scenario, other):
    w, _ = run(tmp_path, other)
    checks = check_behaviour(scenario, w.events())
    assert any(not c.ok for c in checks), f"{scenario} checks passed on an {other} run"


def test_checks_fail_when_no_fault_was_ever_injected(tmp_path):
    from trade_agent_view.agent.momentum import MomentumAgent
    from trade_agent_view.sdk import Recorder
    from fastapi.testclient import TestClient
    from trade_agent_view.server import create_app
    from .world import World

    w = World(tmp_path / "clean.db")
    with TestClient(create_app(w.core, poll=False), base_url="http://127.0.0.1") as c:
        rec = Recorder("btc-momentum-01", client=c, queue_path=tmp_path / "q", clock=w.clock)
        w.buy(0.02)
        w.sleep(10)
    for scenario in EXPECTED:
        assert any(not c.ok for c in check_behaviour(scenario, w.events())), scenario
