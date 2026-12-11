# Flight Recorder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local recorder that captures an AI trading agent's decisions, orders and venue truth, detects divergence, and explains the first thing that went wrong.

**Architecture:** One Python service holds an append-only hash-chained SQLite log. An MCP/HTTP proxy and a venue poller write to it; a deterministic detector engine reads each event as it lands and appends alerts; incident pages are pure functions of the log.

**Tech Stack:** Python 3.12, `mcp` 2.3, FastAPI, Jinja2, SQLite, httpx, PyYAML, pytest. kraken-cli 0.6.0.

**Spec:** `docs/superpowers/specs/2026-12-11-flight-recorder-design.md`

## Global Constraints

- Paper only. Upstream is `kraken-mcp -s market,paper --workspace <name>`, with `KRAKEN_NO_ATTRIBUTION=true`. No API keys anywhere.
- The agent never sees `paper_init`, `paper_reset`, `lab_*` or `tape_*` tools.
- Defaults: tolerance 0.00001 BTC, grace 10s, poll 3s, quiet 60s / 0.5%, exit window 30s, incident window 600s, unverified 30s.
- Mandate defaults: `max_exposure_usd: 10000`, `max_order_usd: 5000`, `max_input_age_seconds: 30`, exit `momentum_5m < 0` -> flat.
- Detectors and root cause never read `fault_injected`.
- Detectors take time only from event timestamps, so replaying a log gives the same alerts.
- Web server binds 127.0.0.1 and rejects other Host headers.

## Review Focus

1. Recorder restarts mid-run: no repeated alerts, earlier orders are not "unknown" (Task 4).
2. Venue unreachable: a gap is recorded and no divergence alert fires from old data (Task 4).
3. Recorder unreachable: SDK logging queues to disk and resends; the agent does not crash (Task 5).
4. Paper account already holds a position or open orders at startup: no alert (Task 4).
5. Malformed agent input (missing field, naive timestamp): rejected with a 422, recorder keeps running (Task 5).

---

### Task 1: Event store

**Files:** Create `pyproject.toml`, `.gitignore`, `trade_agent_view/{__init__,events,store}.py`; Test `tests/test_store.py`

**Interfaces (Produces):**
- `events.Event(event_id: str, seq: int, agent_id: str, ts: datetime, source: str, type: str, decision_id: str|None, client_order_id: str|None, payload: dict, prev_hash: str, hash: str)`; `compute_hash(event) -> str` (SHA-256 of canonical JSON of every field but `hash`)
- `store.EventStore` protocol and `store.SQLiteStore(path)`: `append(agent_id, source, type, payload, *, ts, decision_id=None, client_order_id=None) -> Event`; `read(after_seq=0, until_seq=None) -> list[Event]`; `verify() -> tuple[bool, int|None]` (ok, first bad seq)

- [ ] Tests: seq starts at 1 and chains `prev_hash`; reopen continues the chain; `UPDATE` and `DELETE` raise; editing a row after dropping the triggers makes `verify() == (False, that_seq)`
- [ ] Implement; run `pytest tests/test_store.py`; commit

### Task 2: Venue adapters

**Files:** Create `trade_agent_view/venue.py`, `tests/fixtures/kraken_recorded.json`; Test `tests/test_venue.py`

**Interfaces (Produces):**
- `venue.ToolResult(data: dict, is_error: bool)`
- `venue.Venue` protocol: `async call(tool: str, args: dict) -> ToolResult`, `async list_tools() -> list[dict]`, `async close()`
- `venue.KrakenVenue(binary: str, workspace: str)`; reconnects on the next call after a failure
- `venue.FakeVenue(clock, price=50000.0, cash=100000.0)`: same tool names and response shapes as the fixture; settable `price`, `momentum`, `down: bool` (calls raise `ConnectionError`)
- `venue.ALLOWED_TOOLS`, `venue.ORDER_TOOLS = {kraken_paper_buy, kraken_paper_sell, kraken_paper_cancel, kraken_paper_cancel_all}`

- [ ] Tests: for market buy, limit buy, orders, history, balance, rejection, FakeVenue returns the same key set as the recorded response; a resting limit fills once price crosses; `down` raises
- [ ] Implement; test; one manual `KrakenVenue` ticker call; commit

### Task 3: Ledgers, mandate and detectors

**Files:** Create `trade_agent_view/{config,ledgers,detectors}.py`, `examples/mandate.yaml`; Test `tests/test_detectors.py`

**Interfaces:**
- Consumes: `Event`
- Produces: `config.Mandate`, `config.Settings`, `config.load_mandate(path) -> Mandate`
- `ledgers.Ledgers()` with `.apply(event)`; attributes `decisions`, `belief`, `intents` (by client_order_id), `venue_orders` (by order id), `snapshot`
- `detectors.Engine(mandate, settings)`: `.process(event) -> list[dict]`; each dict is an alert payload `{detector: "D1".."D4", reason: str, severity: "critical"|"high", summary: str, linked_event_ids: list[str], divergence_event_id: str}`

Event payloads (all times ISO-8601 UTC):

| type | payload |
|---|---|
| `decision` | `action, size_btc, why, inputs: [{feed, price, as_of}], client_ts` |
| `belief` | `position_btc, open_orders: [{side, size_btc}], client_ts` |
| `order_intent` | `tool, args, forwarded: bool` |
| `order_ack` | `order_id, side, volume, price, status: "filled"\|"open"` |
| `fill` | `order_id, trade_id, side, qty, price, fee` |
| `order_closed` | `order_id, status: "filled"\|"cancelled"\|"rejected", message` |
| `position_snapshot` | `position_btc, price, cash_usd, exposure_usd, open_orders: [{order_id, side, size_btc, price}], momentum_5m, momentum_overridden` |
| `unknown_order` | `order_id, side, size_btc` |
| `venue_gap`, `venue_recovered`, `heartbeat`, `recorder_started`, `market_snapshot` | free |

Reason codes: D1 `state_mismatch`, `order_during_mismatch`, `duplicate_order`, `unknown_order`; D2 `stale_input`, `agent_quiet`; D3 `order_over_cap`, `exposure_over_cap`, `order_too_large`; D4 `added_while_exit`, `exit_missed`.

Rules: open orders compare as total BTC per side. A mismatch needs a venue snapshot newer than the belief and must last `> grace`. `venue_gap` clears all venue-based timers. Each condition alerts once per episode. D4 "added" needs the condition true for >=5s; "missed" needs a held position, true for >30s, and no forwarded sell since it turned true.

- [ ] Tests, one per reason code with the exact threshold on both sides, plus: no alert across a `venue_gap`; replaying the same events twice gives identical alerts
- [ ] Implement; test; commit

### Task 4: Recorder core (proxy, poller, faults)

**Files:** Create `trade_agent_view/{core,faults}.py`; Test `tests/test_core.py`

**Interfaces:**
- Consumes: `SQLiteStore`, `Venue`, `Engine`
- Produces: `core.RecorderCore(store, venue, mandate, settings, clock)`: `async start()`, `async poll_once()`, `async tool_call(agent_id, tool, args, decision_id=None) -> ToolResult`, `async ingest(type, payload, decision_id=None) -> Event`, `status() -> dict`, `.faults: FaultInjector`
- `faults.FaultInjector`: `activate(scenario: "F1".."F5")`, `clear()`

`tool_call` order: append intent (if that fails, return an error and do not forward) -> apply fault -> forward -> append ack/closed -> poll -> return. One asyncio lock covers each tool call and each poll. Market responses get `as_of`. A missing `decision_id` is filled from the latest decision and the intent marked `decision_inferred: true`. `start()` replays the log through the engine (discarding alerts), and on an empty log baselines existing orders and trades as known.

Faults: F1 market 60% + limit 40% at half price, reply "filled" for 100%; F2 serve cached market responses with original `as_of`, momentum override -0.01; F3 forward the first order, reply timeout error; F4 forward the first order with volume x 100000, reply "filled"; F5 block all agent tool calls for 60s, momentum override -0.01.

- [ ] Tests: records intent before forwarding; failing store means venue untouched; hidden tool rejected; each fault's venue state and agent reply; Review Focus 1, 2, 4
- [ ] Implement; test; commit

### Task 5: HTTP server, MCP endpoint and SDK

**Files:** Create `trade_agent_view/{server,sdk}.py`; Test `tests/test_server_sdk.py`

**Interfaces:**
- `server.create_app(core, poll: bool = True) -> FastAPI`: `POST /api/events`, `POST /api/tool`, `GET /api/tools`, `POST /api/fault`, `GET /api/status`, MCP streamable HTTP at `/mcp`
- `sdk.Recorder(agent_id, url="http://127.0.0.1:8787", client: httpx.Client|None=None, queue_path=None, clock=None)`: `snapshot(feed, price, as_of) -> dict`, `decision(action, size_btc, why, inputs) -> str` (decision id), `belief(position_btc, open_orders)`, `heartbeat()`, `call_tool(tool, args, decision=None) -> ToolResult`

Logging calls never raise on connection failure; they append to the queue file and flush on the next successful call. `call_tool` does raise `RecorderUnavailable`.

- [ ] Tests: SDK round trip through `TestClient`; bad Host rejected; Review Focus 3, 5; a real MCP client lists tools and places an order through `/mcp` against a live uvicorn on a free port
- [ ] Implement; test; commit

### Task 6: Incidents and root cause

**Files:** Create `trade_agent_view/incidents.py`; Test `tests/test_incidents.py`

**Interfaces:** `incidents.build_incidents(events, mandate, settings) -> list[Incident]`; `Incident(id: int, agent_id, severity, summary, started, alerts: list[Event], first_divergence: Event, root_cause: str, suggested_fix: str, timeline: list[Event])`

Labels, fixes and precedence exactly as the spec's root cause table.

- [ ] Tests: each of the five rules plus Unclassified from hand-built logs; precedence (stale + exit -> stale); two alerts 601s apart make two incidents
- [ ] Implement; test; commit

### Task 7: Reference agent and end-to-end scenarios

**Files:** Create `trade_agent_view/agent/{__init__,scripted,momentum,llm}.py`; Test `tests/test_scenarios.py`

**Interfaces:** `scripted.run_scenario(rec: Recorder, scenario: str, sleep: Callable[[float], None], inject: Callable[[str], None])`; `momentum.MomentumAgent(rec, decide: Callable[[dict], Decision]).step()`; `llm.llm_decide(base_url, model, api_key) -> Callable`

- [ ] Tests on FakeVenue with a fake clock: F1-F5 each yield exactly one incident with the expected root cause and detectors (F1 D1; F2 D2+D4; F3 D1+D3; F4 D1; F5 D4); each first alert within 15s of its divergence event; F0 (momentum agent, simulated 2h, price random walk, seeded) yields zero alerts
- [ ] Implement; test; commit

### Task 8: Web pages and command line

**Files:** Create `trade_agent_view/{web,present,cli}.py`, `trade_agent_view/templates/{base,index,incident}.html`, `README.md`; Test `tests/test_web.py`

**Interfaces:** `present.describe(event) -> str` (one timeline line); CLI `tav serve|fault|scenario|agent|verify`

Incident page sections in order: header, timeline (colour by source, first divergence highlighted), three-ledger diff at first divergence, root cause + fix, raw events with chain status. Index shows the status banner (recording, venue reachable, chain valid, agent state unverified).

- [ ] Tests: F1 log renders all five sections and the strings from spec section 10; agent text is HTML-escaped
- [ ] Implement; test; check both pages in a browser; commit

### Task 9: Acceptance on real Kraken paper

- [ ] Run F1-F5 against real Kraken paper (fresh workspace and database each); record root cause and detection delay
- [ ] Run F0 for 2 hours; zero alerts
- [ ] Record results in `docs/acceptance.md`; commit
