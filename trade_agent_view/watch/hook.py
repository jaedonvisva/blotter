"""What Claude Code runs on each hook. Appends what happened to a spool file and gets out of the way.

It must never stop a trade: every failure is swallowed and the exit status is always 0. Standard library only, so it
starts quickly."""
from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ORDER = ("kraken_paper_buy", "kraken_paper_sell", "kraken_paper_cancel", "kraken_paper_cancel_all",
         "kraken_order_buy", "kraken_order_sell", "kraken_order_cancel", "kraken_order_cancel_all")
PRICE = ("kraken_ticker", "kraken_ohlc", "kraken_orderbook", "kraken_orderbook_grouped", "kraken_trades",
         "kraken_spreads")
REPORT = "report_position"
ASK = ("Before finishing, call the report_position tool with what you think the account holds now: each coin and "
       "its amount, and any amount still waiting in open buy and sell orders.")
# Long runs of key-like characters containing both letters and digits, and the common "sk-" style.
SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}|(?<![A-Za-z0-9+/=_-])(?=[A-Za-z+/=_-]*\d)(?=[0-9+/=_-]*[A-Za-z])"
                    r"[A-Za-z0-9+/=_-]{24,}")


def redact(value):
    if isinstance(value, str):
        return SECRET.sub("[removed]", value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _session(spool: Path, session: str) -> list[dict]:
    out = []
    if spool.exists():
        for line in spool.read_text().splitlines():
            try:
                item = json.loads(line)
                if item.get("session") == session and item.get("tool"):
                    out.append(item)
            except (ValueError, AttributeError):
                continue
    return out


def handle(data: dict, spool: Path, now: datetime) -> dict | None:
    """Record one hook call. Returns what to say back to Claude Code, which is almost always nothing."""
    event, session = data.get("hook_event_name"), data.get("session_id")
    item = {"id": uuid.uuid4().hex, "at": now.isoformat(), "event": event, "session": session}
    answer = None
    if event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        name = str(data.get("tool_name", ""))
        tool = name.rsplit("__", 1)[-1]
        if not name.startswith("mcp__") or tool not in (*ORDER, *PRICE, REPORT):
            return None
        item.update(tool=tool, tool_use_id=data.get("tool_use_id"), input=data.get("tool_input") or {})
        if event == "PostToolUse" and tool in ORDER:
            response = data.get("tool_response")
            if isinstance(response, str):
                try:
                    response = json.loads(response)
                except ValueError:
                    pass
            item["response"] = response
        if event == "PostToolUseFailure":
            item["error"] = str(data.get("error", ""))[:1000]
    elif event == "Stop":
        seen = _session(spool, session)
        if not seen:
            return None  # nothing to do with trading: none of Blotter's business
        sent = [i for i, e in enumerate(seen) if e["tool"] in ORDER and e["event"] == "PreToolUse"]
        told = [i for i, e in enumerate(seen) if e["tool"] == REPORT and e["event"] == "PreToolUse"]
        if not data.get("stop_hook_active") and sent and (not told or told[-1] < sent[-1]):
            answer = {"decision": "block", "reason": ASK}
        item["message"] = str(data.get("last_assistant_message") or "")[:2000]
    elif event not in ("SessionStart", "SessionEnd"):
        return None
    spool.parent.mkdir(parents=True, exist_ok=True)
    with spool.open("a") as f:
        f.write(json.dumps(redact_item(item)) + "\n")
    spool.chmod(0o600)
    return answer


def redact_item(item: dict) -> dict:
    """Free text only: ids Blotter needs to match on are left alone."""
    for key in ("input", "response", "error", "message"):
        if key in item:
            item[key] = redact(item[key])
    return item


def main(argv: list[str]) -> int:
    try:
        answer = handle(json.load(sys.stdin), Path(argv[0]), datetime.now(timezone.utc))
        if answer:
            print(json.dumps(answer))
    except Exception:  # Blotter failing must not become the agent failing
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
