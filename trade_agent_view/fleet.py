"""The fleet file: which agents to watch. Each gets its own paper account, mandate and log."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from .config import Mandate, Settings, load_mandate, load_settings


@dataclass
class AgentSpec:
    id: str
    mandate: Mandate
    workspace: str
    settings: Settings


def load_fleet(path: str | Path) -> list[AgentSpec]:
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"no fleet file at {path}")
    entries = (yaml.safe_load(path.read_text()) or {}).get("agents") or []
    if not entries:
        raise SystemExit(f"{path}: list at least one agent under 'agents:'")
    specs: list[AgentSpec] = []
    for entry in entries:
        agent_id = entry.get("id")
        if not agent_id:
            raise SystemExit(f"{path}: every agent needs an id")
        if any(s.id == agent_id for s in specs):
            raise SystemExit(f"{path}: agent {agent_id!r} is listed twice")
        if entry.get("mandate"):
            mandate_path = path.parent / entry["mandate"]
            if not mandate_path.exists():
                raise SystemExit(f"{path}: no mandate file at {mandate_path} for agent {agent_id!r}")
            mandate = load_mandate(mandate_path)
            mandate.agent_id = agent_id
            settings = load_settings(mandate_path)
        else:
            mandate, settings = Mandate(agent_id=agent_id), Settings()
        specs.append(AgentSpec(agent_id, mandate, entry.get("workspace") or f"tav-{agent_id}", settings))
    return specs
