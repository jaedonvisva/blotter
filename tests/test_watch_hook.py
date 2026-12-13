"""The command Claude Code runs: it notes what happened and never gets in the way."""
import base64
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from trade_agent_view.watch.hook import handle

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).parent.parent


def hook(event, spool, **fields):
    return handle({"hook_event_name": event, "session_id": "s1", **fields}, spool, NOW)


def lines(spool):
    return [json.loads(line) for line in spool.read_text().splitlines()] if spool.exists() else []


def order(spool, event="PreToolUse", **fields):
    return hook(event, spool, tool_name="mcp__kraken__kraken_paper_buy", tool_use_id="t1",
                tool_input={"pair": "BTCUSD", "volume": "0.001"}, **fields)


def report(spool):
    return hook("PreToolUse", spool, tool_name="mcp__blotter__report_position", tool_use_id="t2",
                tool_input={"position_btc": 0.001})


def test_notes_an_order_and_parses_krakens_reply(tmp_path):
    spool = tmp_path / "spool.jsonl"
    order(spool)
    order(spool, "PostToolUse", tool_response='{"action":"market_order_filled","order_id":"P1"}')
    before, after = lines(spool)
    assert before["event"] == "PreToolUse" and before["tool"] == "kraken_paper_buy"
    assert before["at"] == NOW.isoformat() and before["input"]["volume"] == "0.001"
    assert after["response"] == {"action": "market_order_filled", "order_id": "P1"}


def test_other_tools_are_not_recorded_at_all(tmp_path):
    spool = tmp_path / "spool.jsonl"
    hook("PreToolUse", spool, tool_name="mcp__gmail__send", tool_input={"body": "private"})
    hook("PreToolUse", spool, tool_name="Bash", tool_input={"command": "cat secrets"})
    assert lines(spool) == []


def test_the_final_message_is_kept_only_for_runs_that_touched_trading(tmp_path):
    spool = tmp_path / "spool.jsonl"
    hook("Stop", spool, last_assistant_message="a chat about lunch")
    assert lines(spool) == []
    order(spool)
    report(spool)
    hook("Stop", spool, last_assistant_message="I bought 0.001 BTC.")
    assert lines(spool)[-1]["message"] == "I bought 0.001 BTC."


def test_anything_shaped_like_a_key_is_removed(tmp_path):
    spool = tmp_path / "spool.jsonl"
    # Built here, not written out, so secret scanners do not take these test values for real keys.
    secret = base64.b64encode(hashlib.sha512(b"made up").digest()).decode()  # the shape of a Kraken secret
    other = "sk-" + "ant-abc123def456ghi789jkl012"
    order(spool)
    report(spool)
    hook("Stop", spool, last_assistant_message=f"used {secret} and {other}")
    message = lines(spool)[-1]["message"]
    assert secret not in message and "abc123def456" not in message and "[removed]" in message


def test_asks_once_for_a_report_when_orders_have_none(tmp_path):
    spool = tmp_path / "spool.jsonl"
    order(spool)
    answer = hook("Stop", spool, last_assistant_message="done", stop_hook_active=False)
    assert answer["decision"] == "block" and "report_position" in answer["reason"]
    assert hook("Stop", spool, last_assistant_message="done", stop_hook_active=True) is None


def test_does_not_ask_when_reported_or_when_nothing_was_ordered(tmp_path):
    spool = tmp_path / "spool.jsonl"
    hook("SessionStart", spool)
    assert hook("Stop", spool, stop_hook_active=False) is None
    order(spool)
    report(spool)
    assert hook("Stop", spool, stop_hook_active=False) is None
    order(spool)
    assert hook("Stop", spool, stop_hook_active=False)["decision"] == "block"


def test_the_command_succeeds_whatever_happens(tmp_path):
    unwritable = tmp_path / "file"
    unwritable.write_text("")
    for stdin, spool in (("not json", tmp_path / "s.jsonl"), ('{"hook_event_name":"SessionStart"}', unwritable / "s")):
        run = subprocess.run([sys.executable, "-m", "trade_agent_view.watch.hook", str(spool)],
                             input=stdin, capture_output=True, text=True, cwd=ROOT, timeout=30)
        assert run.returncode == 0 and run.stdout == ""
