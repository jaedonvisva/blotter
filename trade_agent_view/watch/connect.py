"""Set one project folder up to be watched: hooks, the reporting tool, and where Blotter keeps its files.

Blotter's files live outside the project, so the agent working there does not trip over them."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass, fields
from pathlib import Path

from ..config import Settings, load_mandate

TOOL_PERMISSION = "mcp__blotter__report_position"
MARK = "trade_agent_view.watch.hook"
EVENTS = ("SessionStart", "SessionEnd", "Stop", "PreToolUse", "PostToolUse", "PostToolUseFailure")
TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
MANDATE = """agent_id: {name}
limits:  # every coin on the account counts towards these
  currency: {currency}
  max_order: 500
  max_exposure: 2000
data:
  max_input_age_seconds: 120
exit_rules: []
{runs}
# Everything else Blotter does can be changed here. Remove the # to change one.
settings:
{settings}"""


def _listed() -> str:
    d = Settings()
    return "".join(f"  # {f.name}: {json.dumps(getattr(d, f.name))}\n" for f in fields(Settings))


def _set_currency(mandate: Path, currency: str) -> None:
    """Change that one line of a settings file, leaving the rest as the user wrote it."""
    text, found = re.subn(r"(?m)^([ \t]+currency:[ \t]*)\S+", rf"\g<1>{currency}", mandate.read_text())
    if not found:
        text, found = re.subn(r"(?m)^limits:.*$", rf"\g<0>\n  currency: {currency}", text)
    mandate.write_text(text if found else f"{text}limits:\n  currency: {currency}\n")


def default_home() -> Path:
    return Path(os.environ.get("TAV_HOME") or Path.home() / ".trade-agent-view")


@dataclass
class Watch:
    project: Path
    dir: Path
    workspace: str | None
    live: bool = False


def _dir(project: Path, home: Path) -> Path:
    project = project.resolve()
    return home / "watch" / f"{project.name}-{hashlib.sha256(str(project).encode()).hexdigest()[:8]}"


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        raise SystemExit(f"{path} is not valid JSON ({exc}); fix it first, Blotter will not overwrite it") from exc
    return data


def connect(project: Path, workspace: str | None, home: Path, every_minutes: float | None = None,
            live: bool = False, currency: str | None = None) -> list[Path]:
    project = Path(project).resolve()
    if not project.is_dir():
        raise SystemExit(f"{project} is not a folder")
    watch = _dir(project, Path(home))
    settings_path, mcp_path = project / ".claude" / "settings.json", project / ".mcp.json"
    settings, mcp = _read_json(settings_path), _read_json(mcp_path)  # read both before writing either
    watch.mkdir(parents=True, exist_ok=True)

    command = f"{shlex.quote(sys.executable)} -m {MARK} {shlex.quote(str(watch / 'spool.jsonl'))}"
    hooks = settings.setdefault("hooks", {})
    for event in EVENTS:
        ours = {"hooks": [{"type": "command", "command": command, "timeout": 10}]}
        if event in TOOL_EVENTS:
            ours = {"matcher": "mcp__.*__(kraken_.*|report_position)", **ours}
        hooks[event] = [g for g in hooks.get(event, [])
                        if not any(MARK in h.get("command", "") for h in g.get("hooks", []))] + [ours]
    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    if TOOL_PERMISSION not in allow:
        allow.append(TOOL_PERMISSION)
    mcp.setdefault("mcpServers", {})["blotter"] = {
        "command": sys.executable, "args": ["-m", "trade_agent_view.watch.report_tool"]}

    settings_path.parent.mkdir(exist_ok=True)
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")
    mcp_path.write_text(json.dumps(mcp, indent=2) + "\n")
    (watch / "config.json").write_text(json.dumps({"project": str(project), "workspace": workspace, "live": live}) + "\n")
    mandate = watch / "mandate.yaml"
    if every_minutes and currency is None and mandate.exists():
        currency = load_mandate(mandate).currency  # a new schedule rewrites the file: keep what it was in
    if every_minutes or not mandate.exists():
        runs = f"runs:\n  every_minutes: {every_minutes:g}\n  finish_within_minutes: 15\n" if every_minutes else ""
        mandate.write_text(MANDATE.format(name=json.dumps(project.name), runs=runs, settings=_listed(),
                                          currency=(currency or "USD").upper()))
    elif currency:
        _set_currency(mandate, currency.upper())
    return [settings_path, mcp_path, mandate]


def load(project: Path, home: Path) -> Watch:
    project = Path(project).resolve()
    watch = _dir(project, Path(home))
    if not (watch / "config.json").exists():
        raise SystemExit(f"{project} is not connected; run: tav connect {project} --workspace <paper account> (or --live)")
    config = json.loads((watch / "config.json").read_text())
    return Watch(project, watch, config["workspace"], config.get("live", False))
