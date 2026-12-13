"""What an agent imports. It has no LLM dependency: call whatever model you like, then tell the recorder."""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx

from .events import parse_ts, utcnow
from .venue import ToolResult

log = logging.getLogger("trade_agent_view.sdk")


def digest(value) -> str:
    """SHA-256 of text, or of the canonical JSON of anything else (a list of chat messages, say)."""
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


ORPHAN_AFTER_S = 600  # a queued event whose log was never known is only trusted this long


class RecorderUnavailable(RuntimeError):
    """The recorder cannot be reached, so no order can be placed."""


class Recorder:
    def __init__(self, agent_id: str, url: str = "http://127.0.0.1:8787", client: httpx.Client | None = None,
                 queue_path: str | Path | None = None, clock: Callable[[], datetime] | None = None):
        self.agent_id = agent_id
        self.client = client or httpx.Client(base_url=url, timeout=60)
        address = hashlib.sha256(str(self.client.base_url).encode()).hexdigest()[:8]
        self.queue = Path(queue_path or Path.home() / ".trade-agent-view" / f"queue-{agent_id}-{address}.jsonl")
        self.clock = clock or utcnow
        # Which log we last wrote to, remembered across restarts: queued events belong to it and no other.
        self._marker = self.queue.with_suffix(".logid")
        self._log_id = self._marker.read_text().strip() if self._marker.exists() else None

    # -- logging: never takes the agent down ------------------------------------

    def snapshot(self, feed: str, price: float, as_of: str | datetime) -> dict:
        """An input the agent is about to use. Pass the `as_of` that came with the market data."""
        snap = {"feed": feed, "price": price, "as_of": parse_ts(as_of).isoformat()}
        self._log("market_snapshot", snap)
        return snap

    def decision(self, action: str, size_btc: float, why: str, inputs: list[dict], *, model: str | None = None,
                 model_version: str | None = None, prompt=None, response=None) -> str:
        """`model` names the model that made the call and `model_version` the exact version the provider reported.
        `prompt` and `response` are what it was asked and what it answered: only their SHA-256 hashes are recorded,
        so the log can show which exchange a decision came from without holding the text."""
        decision_id = str(uuid.uuid4())
        payload = {"action": action, "size_btc": size_btc, "why": why, "inputs": inputs,
                   "client_ts": self.clock().isoformat()}
        for key, value in (("model", model), ("model_version", model_version)):
            if value is not None:
                payload[key] = value
        for key, value in (("prompt_hash", prompt), ("response_hash", response)):
            if value is not None:
                payload[key] = digest(value)
        self._log("decision", payload, decision_id)
        return decision_id

    def belief(self, position_btc: float, open_orders: list[dict]) -> None:
        """What the agent thinks it holds. open_orders: [{"side": "buy", "size_btc": 0.01}]."""
        self._log("belief", {"position_btc": position_btc, "open_orders": open_orders,
                             "client_ts": self.clock().isoformat()})

    def heartbeat(self) -> None:
        self._log("heartbeat", {})

    # -- trading ----------------------------------------------------------------

    def call_tool(self, tool: str, args: dict, decision: str | None = None) -> ToolResult:
        try:
            self._flush()
            response = self.client.post("/api/tool", json={
                "agent_id": self.agent_id, "tool": tool, "args": args, "decision_id": decision})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RecorderUnavailable(f"recorder unreachable: {exc}") from exc
        body = response.json()
        self._learn_log(body.get("log_id"))
        return ToolResult(body["data"], body["is_error"])

    # -- delivery ----------------------------------------------------------------

    def _post(self, item: dict) -> bool:
        """True if delivered, False if it should be retried. A rejected event raises ValueError."""
        try:
            response = self.client.post("/api/events", json=item)
        except httpx.TransportError:
            return False
        if response.status_code >= 500:
            return False
        if response.status_code >= 400:
            raise ValueError(f"recorder rejected the event: {response.text}")
        self._learn_log(response.json().get("log_id"))
        return True

    def _learn_log(self, log_id: str | None) -> None:
        if log_id and log_id != self._log_id:
            self._log_id = log_id
            self.queue.parent.mkdir(parents=True, exist_ok=True)
            self._marker.write_text(log_id)

    def _current_log(self) -> str | None:
        try:
            response = self.client.get("/api/status", params={"agent": self.agent_id})
            return response.json().get("log_id") if response.status_code == 200 else None
        except (httpx.TransportError, ValueError):
            return None

    def _belongs(self, item: dict, current: str) -> bool:
        meant_for, queued_at = item.get("log_id"), item.get("queued_at")
        if meant_for:
            return meant_for == current
        return bool(queued_at) and (self.clock() - parse_ts(queued_at)).total_seconds() <= ORPHAN_AFTER_S

    def _flush(self) -> bool:
        """Send anything queued during an outage, oldest first."""
        if not self.queue.exists():
            return True
        items = []
        for line in self.queue.read_text().splitlines():
            try:
                items.append(json.loads(line))
            except ValueError:  # the process died while writing this line
                log.warning("skipping an unreadable queued event")
        current = self._current_log() if items else None
        if items and current is None:
            return False
        # Never write one log's history into another. Set those aside instead of deleting them.
        strangers = [i for i in items if not self._belongs(i, current)]
        if strangers:
            with self.queue.with_suffix(".undelivered.jsonl").open("a") as f:
                f.write("".join(json.dumps(i) + "\n" for i in strangers))
            log.warning("set aside %d queued events that belong to a different or unknown log", len(strangers))
        items = [i for i in items if i not in strangers]
        while items:
            try:
                if not self._post({k: v for k, v in items[0].items() if k not in ("log_id", "queued_at")}):
                    self.queue.write_text("".join(json.dumps(i) + "\n" for i in items))
                    return False
            except ValueError as exc:
                log.warning("dropping a queued event: %s", exc)
            items.pop(0)
        self.queue.unlink()
        return True

    def _log(self, type: str, payload: dict, decision_id: str | None = None) -> None:
        item = {"agent_id": self.agent_id, "type": type, "payload": payload, "decision_id": decision_id}
        if self._flush() and self._post(item):
            return
        self.queue.parent.mkdir(parents=True, exist_ok=True)
        with self.queue.open("a") as f:
            f.write(json.dumps({**item, "log_id": self._log_id, "queued_at": self.clock().isoformat()}) + "\n")
        log.warning("recorder unreachable; queued %s", type)
