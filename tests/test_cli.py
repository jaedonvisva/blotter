import sqlite3

import pytest

from trade_agent_view.cli import main
from trade_agent_view.store import SQLiteStore

from .helpers import T0


def test_verify_reports_intact_and_tampered_logs(tmp_path, capsys):
    db = tmp_path / "e.db"
    SQLiteStore(db).append("a", "agent", "heartbeat", {}, ts=T0)
    assert main(["verify", "--db", str(db)]) == 0
    c = sqlite3.connect(db)
    c.execute("DROP TRIGGER events_no_update")
    c.execute("UPDATE events SET agent_id='z'")
    c.commit()
    assert main(["verify", "--db", str(db)]) == 1
    assert "broken at event 1" in capsys.readouterr().out


def test_verify_does_not_create_a_missing_log(tmp_path):
    assert main(["verify", "--db", str(tmp_path / "nope.db")]) == 2
    assert not (tmp_path / "nope.db").exists()


def test_fault_without_a_running_recorder_says_so(capsys):
    assert main(["fault", "F1", "--url", "http://127.0.0.1:1"]) == 2
    assert "is it running" in capsys.readouterr().err


def test_llm_agent_needs_a_model_configured(monkeypatch, capsys):
    for name in ("TAV_LLM_BASE_URL", "TAV_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert main(["agent", "--llm"]) == 2
    assert "TAV_LLM_MODEL" in capsys.readouterr().err


def test_telemetry_prints_numbers_for_a_saved_log(tmp_path, capsys):
    import json
    db = tmp_path / "e.db"
    SQLiteStore(db).append("a", "agent", "heartbeat", {}, ts=T0)
    assert main(["telemetry", "--db", str(db)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["chain_events"] == 1 and out["orders"]["sent"] == 0


def test_telemetry_does_not_create_a_missing_log(tmp_path):
    assert main(["telemetry", "--db", str(tmp_path / "nope.db")]) == 2
    assert not (tmp_path / "nope.db").exists()


FLEET = """
agents:
  - id: alpha
    mandate: mandate.yaml
  - id: beta
    workspace: custom-account
"""
MANDATE = """
agent_id: ignored-in-favour-of-the-fleet-entry
limits: {max_exposure_usd: 2500, max_order_usd: 1000}
exit_rules: [{name: r, signal: momentum_5m, condition: "< 0", action: flat}]
"""


def test_fleet_file_lists_agents_with_their_own_mandate_and_account(tmp_path):
    from trade_agent_view.fleet import load_fleet

    (tmp_path / "fleet.yaml").write_text(FLEET)
    (tmp_path / "mandate.yaml").write_text(MANDATE)
    specs = load_fleet(tmp_path / "fleet.yaml")
    assert [s.id for s in specs] == ["alpha", "beta"]
    assert specs[0].mandate.agent_id == "alpha" and specs[0].mandate.max_exposure_usd == 2500
    assert specs[1].mandate.max_exposure_usd == 10000  # no mandate file: defaults
    assert specs[0].workspace == "tav-alpha" and specs[1].workspace == "custom-account"


@pytest.mark.parametrize("text, message", [
    ("agents: []", "at least one"),
    ("agents: [{id: a}, {id: a}]", "twice"),
    ("agents: [{mandate: x.yaml}]", "needs an id"),
    ("agents: [{id: a, mandate: missing.yaml}]", "missing.yaml"),
])
def test_bad_fleet_files_say_what_is_wrong(tmp_path, text, message):
    from trade_agent_view.fleet import load_fleet

    (tmp_path / "fleet.yaml").write_text(text)
    with pytest.raises(SystemExit, match=message):
        load_fleet(tmp_path / "fleet.yaml")


def test_serve_builds_one_core_and_one_log_per_agent(tmp_path):
    import argparse
    from trade_agent_view.cli import build_cores

    (tmp_path / "fleet.yaml").write_text(FLEET)
    (tmp_path / "mandate.yaml").write_text(MANDATE)
    args = argparse.Namespace(fleet=str(tmp_path / "fleet.yaml"), data_dir=str(tmp_path / "logs"), venue="fake",
                              mandate=None, db=None, workspace=None)
    cores = build_cores(args)
    assert [c.mandate.agent_id for c in cores] == ["alpha", "beta"]
    assert (tmp_path / "logs" / "alpha.db").exists() and (tmp_path / "logs" / "beta.db").exists()
    assert cores[0].store is not cores[1].store
