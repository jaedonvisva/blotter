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
