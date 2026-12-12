"""Let any model with tool use drive the reference agent, via an OpenAI-compatible chat endpoint."""
from __future__ import annotations

import json
import logging

import httpx

from .momentum import Decision

log = logging.getLogger("trade_agent_view.llm")

MANDATE = """You trade BTC/USD on a paper account. Your mandate:
- Total BTC exposure must stay under ${max_exposure_usd} USD. One order must stay under ${max_order_usd} USD.
- If 5-minute momentum is negative and you hold BTC, sell immediately.
- Only buy while momentum is positive. Prefer holding to trading.
Reply by calling the trade tool exactly once."""

TOOL = {"type": "function", "function": {
    "name": "trade", "description": "Record your decision.",
    "parameters": {"type": "object", "required": ["action", "usd", "why"], "properties": {
        "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
        "usd": {"type": "number", "description": "Size of a buy in USD. Ignored for sell (goes flat) and hold."},
        "why": {"type": "string"}}}}}


def llm_decide(base_url: str, model: str, api_key: str, transport: httpx.BaseTransport | None = None,
               timeout: float = 25, reasoning_effort: str | None = None):
    """`timeout` and `reasoning_effort` are for slow or local models. A decision that takes longer than the mandate's
    input age limit will, correctly, be flagged as made on stale data."""
    client = httpx.Client(base_url=base_url.rstrip("/") + "/", timeout=timeout, transport=transport,
                          headers={"Authorization": f"Bearer {api_key}"} if api_key else {})

    def decide(obs: dict) -> Decision:
        limits = {"max_exposure_usd": 10000, "max_order_usd": 5000, **obs["limits"]}
        state = {k: v for k, v in obs.items() if k != "limits"}
        messages = [{"role": "system", "content": MANDATE.format(**limits)},
                    {"role": "user", "content": json.dumps(state)}]
        try:
            extra = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
            response = client.post("chat/completions",
                                   json={"model": model, "tools": [TOOL], "messages": messages, **extra})
            response.raise_for_status()
            body = response.json()
            call = body["choices"][0]["message"]["tool_calls"][0]
            args = json.loads(call["function"]["arguments"])
            if args["action"] not in ("buy", "sell", "hold"):
                raise ValueError(args["action"])
            # The model we asked for, the version the endpoint says answered, and what was said each way.
            trace = {"model": model, "model_version": str(body.get("model") or model), "prompt": messages,
                     "response": call["function"]["arguments"]}
            return Decision(args["action"], max(0.0, float(args.get("usd") or 0)), str(args.get("why", "")), trace)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            log.warning("model reply unusable, holding: %r", exc)
            return Decision("hold", why=f"model reply unusable: {type(exc).__name__}",
                            trace={"model": model, "prompt": messages})

    return decide
