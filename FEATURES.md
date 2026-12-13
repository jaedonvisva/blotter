# trade-agent-view: what it does today

Blotter is a flight recorder for AI trading agents on Kraken **paper trading**. It sits between an agent and the exchange,
writes down what the agent decided, what it sent and what the exchange confirms, and raises an alert when those
disagree. This document lists what the product does now. It describes the code as it exists.

---

## 1. The idea in one paragraph

An agent trades BTC/USD on a Kraken paper account. Every market read and every order goes through the recorder,
which forwards it to the exchange and writes it to a tamper-evident log. The agent also tells the recorder what it
decided and what it believes it holds. A watcher inside the recorder polls the exchange every 3 seconds and records
what the exchange says is true. Four detectors compare the agent's decisions and beliefs with the exchange's state
and the agent's own mandate. When something is wrong, the recorder opens an incident with a timeline, the three
records side by side, a named root cause and a suggested fix, and shows it in a web UI.

It records and reports. It never blocks a trade on a rule, and it never recommends a trade.

---

## 2. Architecture

```
your agent (any LLM) ──SDK or MCP──▶ recorder ──MCP──▶ kraken-mcp (paper account)
                                        │
                          hash-chained SQLite log (one per agent)
                          detectors → incidents → web pages and JSON APIs
```

- One local Python service (FastAPI, served by uvicorn), started with `tav serve`.
- Per agent, one `RecorderCore` holds: the exchange connection, the mandate, the event log, the detector engine and
  a fault injector. Agents never share any of these.
- The log sits behind a small store interface, with one implementation (SQLite).
- Detectors are pure functions of the events and their timestamps, so replaying a log gives the same alerts.
- Written in Python 3.11+. The agent SDK has no LLM dependency.

---

## 3. The event log

**Storage.** SQLite in WAL mode. The table has database triggers that abort any `UPDATE` or `DELETE`, so the log is
append-only at the database level.

**Tamper evidence.** Every event stores the hash of the one before it. The hash is SHA-256 over the event's
canonical JSON (sorted keys, no whitespace, NaN rejected). The chain can be checked three ways:
- `tav verify --db <file>` reports "hash chain intact (N events)" or the first broken event number.
- `/api/status` reports `chain_ok` and `chain_bad_seq`.
- The UI marks an agent **Down** ("Log tampered at event N") if its chain breaks.

**Event fields.** `event_id`, `seq`, `agent_id`, `ts` (UTC), `source`, `type`, `decision_id`, `client_order_id`,
`payload`, `prev_hash`, `hash`.

**Sources and types.**

| Source | Types |
|---|---|
| agent | `decision`, `belief`, `heartbeat`, `market_snapshot` |
| proxy | `tool_call` (market and account reads), `order_intent` (orders), `agent_told` (each reply passed back), `belief` (inferred, MCP-only agents) |
| venue | `position_snapshot`, `order_ack`, `fill`, `order_closed`, `unknown_order`, `venue_gap`, `venue_recovered` |
| system | `recorder_started`, `mandate_set`, `recorder_stalled`, `fault_injected`, `alert` |

### 3.1 Model trace on decisions
A decision can carry `model`, `model_version`, `prompt_hash` and `response_hash`. The SDK hashes the prompt and the
response with SHA-256 (text, or canonical JSON for chat messages) and sends only the hashes, so the log ties a
decision to the exact model exchange without holding the prompt. The recorder refuses a model field that is not
text of at most 200 characters, or a hash that is not 64 lowercase hex characters. The model fields appear on the
agent page (each decision block and the Right now panel), in the raw log, and in telemetry (`decisions.by_model`).
The LLM mode of the reference agent fills them in: the model it asked for, the version the endpoint reports, and
hashes of the messages it sent and the tool-call arguments it received (a failed call records the model and prompt
hash, with no response). A decision from an agent that sends no model
fields simply has none.

**Validation.** Agents may only send the four agent types. Malformed events are rejected with a reason: bad or
missing timezone, non-finite numbers, a belief open order whose side is not buy or sell, a decision with no
`decision_id`, or inputs missing `feed` or `as_of`.

**Fail closed.** If the recorder cannot write an order to the log, it does not send the order to the exchange and
tells the agent `recorder_failure`.

---

## 4. Connecting an agent

### 4.1 The Python SDK (`Recorder`)

| Call | What it records |
|---|---|
| `snapshot(feed, price, as_of)` | An input the agent is about to use, with the data's own timestamp |
| `decision(action, size_btc, why, inputs, model=, model_version=, prompt=, response=)` | A decision. Returns a decision id. The model arguments are optional (see 3.1) |
| `belief(position_btc, open_orders)` | What the agent thinks it holds and has working |
| `heartbeat()` | A sign of life while idle |
| `call_tool(tool, args, decision=id)` | Sends a tool call through the recorder and returns `ToolResult(data, is_error)` |

- Logging calls never take the agent down. If the recorder is unreachable, events queue in a file on disk
  (`~/.trade-agent-view/queue-<agent id>-<recorder address>.jsonl` by default) and are sent oldest first on the next call.
  Each queued event remembers which log it was written for. Events for a different log, or of unknown origin and more
  than 10 minutes old, are moved to `.undelivered.jsonl` and never replayed.
  A half-written queue line from a crash is skipped with a warning.
- `call_tool` raises `RecorderUnavailable` when the recorder cannot be reached, so no order goes out unrecorded.
- A queued event the recorder rejects as malformed is dropped with a warning.

### 4.2 MCP endpoint

Any MCP client can connect to `http://<host>:<port>/mcp` (or `/mcp/<agent id>` when several agents are watched).
It exposes the allowed Kraken tools.

An MCP-only agent sends no `belief` or `decision` events, so the recorder holds it to what its own replies told it
("told vs true"):
- The proxy records every reply it passes back (`agent_told`).
- For an agent that has never sent a belief, the replies are turned into an inferred belief (marked `inferred`,
  shown as "Agent was told"): the position before its first order, plus each fill it was told about, replaced by the
  truth whenever it reads its balance or open orders. D1 compares that with the exchange.
- For an agent that logs no decisions, D2 fires when it places an order and the last market data it was given is
  older than the mandate limit. An agent that never read market data cannot be judged.
- The status stays `unverified`: this checks what the agent was told, not what it believes. An agent that ignores a
  correct reply and acts on its own wrong idea is not caught by D1 until it says so.

### 4.3 HTTP API

See section 16.

---

## 5. The proxy (what happens to each call)

- **Allow-list.** Only market data tools, paper account reads, and paper buy/sell/cancel/cancel-all are exposed.
  Account reset, init, labs and tape tools are never offered, and a call to anything else returns `not_allowed`.
  The agent's `name` argument is stripped.
- **Identity.** A call from an agent id the recorder does not watch returns `unknown_agent`.
- **Orders** get a recorder-made client order id (`tav-<12 hex>`) and are written as `order_intent` before being
  forwarded. Orders and polls never interleave (a lock), so a poll cannot see half an order. Market reads take no
  lock.
- **Decision linking.** If an order names no decision, the proxy links it to the agent's latest decision and marks
  `decision_inferred: true`. The log views treat such orders as "no decision logged".
- **Outcomes recorded.** A filled order writes `order_ack`, `fill` and `order_closed`. A resting limit order writes
  `order_ack` with status open. A rejection writes `order_closed` with status `rejected` and the message.
- **Market data timestamping.** Successful market reads get an `as_of` stamp from the recorder's clock.
  Only reads that show a BTC price count towards the age of what the agent was given.
- **Lost replies.** If an order's reply never arrives, the recorder notes it as `order_unconfirmed`. A matching order
  that then appears on the exchange is linked to it instead of being reported as unknown.
- **Fast path.** Right after an order the recorder refreshes only the account state (position, open orders) and
  reuses the last market data, so an order does not wait on slow market-data calls. Measured added latency on real
  Kraken paper after this change was about 75 ms; the latest fleet run saw 22 to 44 ms per order.
- **Exchange down mid-order.** The result is reported to the agent as `venue_unreachable` ("order outcome
  unknown") and the recorder polls the account to find out what happened.

---

## 6. The exchange watcher

### 6.1 Polling

Every 3 seconds (configurable) the recorder reads the account and market data and writes a `position_snapshot`:
position in BTC, open orders, cash, exposure in USD, price, and 5-minute momentum (computed from Kraken candles).

### 6.2 What it notices

- **Unknown orders.** An order or fill on the account that did not come through the recorder is written as
  `unknown_order`. Whatever was already on the account when the recorder first looked (open orders, past trades,
  cancels) is recorded as a baseline and never counted as the agent's doing.
- **Lost exchange contact.** `venue_gap` when polls fail, `venue_recovered` when they return. Detector timers reset
  across a gap so a gap never creates a false alert.
- **Machine sleep or stalls.** If more than 15 seconds pass between polls (a laptop slept, the process froze) the
  recorder writes `recorder_stalled` with the paused interval and resets its timers. An exchange outage does not reset them: time spent unable to see
  neither counts towards a warning nor clears one.
- **Restarts.** `recorder_started` records the time of the last event before the restart. The recorder rebuilds
  detector state from the log on startup and does not re-raise old alerts.
- **Order rejections and partial states** are visible because the account is read after every order.

### 6.3 Agent state unverified

If the agent has sent orders but no `belief` for more than 30 seconds, the status reports `unverified`, because
state divergence cannot be judged without beliefs.

---

## 7. The mandate

A YAML file (`examples/mandate.yaml`) describing what the agent is allowed to do:

| Field | Meaning | Default |
|---|---|---|
| `agent_id` | Must match the id the SDK sends | `btc-momentum-01` |
| `instruments` | Allowed instruments | `BTC/USD` |
| `limits.max_exposure_usd` | Most it may hold | 10,000 |
| `limits.max_order_usd` | Largest single order | 5,000 |
| `data.max_input_age_seconds` | Oldest data a decision may use | 30 |
| `exit_rules` | `signal` (`momentum_5m`), `condition` (`<`, `<=`, `>`, `>=` and a number), `action` (`flat`) | momentum_5m `< 0` then flat |

The recorder writes the mandate into the log (`mandate_set`) on every start. Exit-rule signals and actions other
than `momentum_5m` and `flat` are rejected when the file is loaded.

Detector settings (`Settings`): position tolerance 0.00001 BTC, divergence grace 10 s, poll interval 3 s, quiet
period 60 s, quiet price move 0.5%, exit window 30 s, exit-add delay 5 s, incident grouping window 600 s,
unverified threshold 30 s, stall threshold 15 s.

---

## 8. The four detectors

All detectors run on every event as it is written. Each alert carries a detector id, a reason, a severity, a
one-line summary, a detail sentence, the event that first showed the problem and the event that triggered the
alert.

### D1: State divergence (critical)
| Reason | Fires when |
|---|---|
| `state_mismatch` | The agent's belief (position or open buy/sell totals) differs from the exchange by more than the tolerance for over 10 seconds. The alert is anchored at the moment the agent asserted something false, while the timer runs from when the two first disagreed |
| `order_during_mismatch` | The agent sends an order while an alerted mismatch is unresolved (once per mismatch) |
| `duplicate_order` | A second order with the same side and volume is sent for the same decision, or within 60 seconds of an error reply to one that had in fact gone through (rejected orders do not count) |
| `unknown_order` | An order appears on the exchange that the recorder never saw |

### D2: Stale input (high)
| Reason | Fires when |
|---|---|
| `stale_input` | A decision used an input older than the mandate limit (age = decision time minus the input's `as_of`). With no decisions logged, or a latest decision that lists no inputs: an order was placed when the last market data the agent was given was older than the limit |
| `agent_quiet` | The agent has been silent for over 60 seconds while the price moved more than 0.5% |

### D3: Exposure breach (critical)
| Reason | Fires when |
|---|---|
| `order_too_large` | A buy's notional exceeds the per-order limit |
| `order_over_cap` | A buy would take total exposure past the limit |
| `exposure_over_cap` | The exchange's exposure is over the limit |

### D4: Exit-rule breach (high)
| Reason | Fires when |
|---|---|
| `added_while_exit` | The agent buys at least 5 seconds after the exit rule became true, confirmed on the next exchange snapshot (so a stale poll does not cause a false alert) |
| `exit_missed` | The exit rule has been true for more than 30 seconds while a position is held and no resting sell is large enough to close it. A sell that was rejected, too small or cancelled does not count, and a resting sell holds the warning back for at most 120 seconds |

Blocked orders (not forwarded) are not treated as sent by any detector.

---

## 9. Incidents

- **Grouping.** Alerts less than 600 seconds apart form one incident. The incident id is the first alert's event
  number, within that agent's own log.
- **Severity.** Critical if any alert in it is critical, otherwise high.
- **Root cause.** First matching rule wins:
  1. A belief that overstates the exchange, with an earlier order rejection: **Unhandled order rejection**
     (fix: handle the reject status before updating internal state)
  2. `duplicate_order`: **Unsafe retry (missing idempotency)** (reuse the client order id on retry, check open
     orders before resending)
  3. `stale_input`: **Stale market data** (reject decisions on inputs older than the mandate limit)
  4. A belief that overstates the exchange: **Incorrect order-state reconciliation** (reconcile against
     venue-confirmed fills before sizing new orders)
  5. `exit_missed` or `added_while_exit`: **Strategy non-adherence** (evaluate exit rules before any new entry)
  6. Anything else: unclassified.
- **Window.** The incident's events run from 120 seconds before the earliest involved event to its last alert,
  without overlapping the previous incident.
- **Timeline.** Decisions, beliefs (repeats collapsed), orders, acks, fills, closes and alerts, starting 60 seconds
  before the first divergence, with the divergence marked.

---

## 10. The web UI

Flat, warm grey-brown pages served by the same process; red, amber and green are kept for status. Everything shown is derived from the logs.

### 10.1 Shell (every page)
- A labelled sidebar: overview, incidents (with a count), and each agent by name with a status dot and alert count.
- A top bar: "N of M agents healthy", "N with open incidents" and a **Live** indicator.

### 10.2 Live updates
- Pages poll their own URL every 1.5 seconds and replace only the regions that changed. There is no page reload,
  scroll position and search text are kept.
- New items fade in and existing items slide to make room. Nothing flashes or glows.
- The log keeps its place when new blocks arrive above where you are reading.
- The Live indicator is green when updating, amber when the tab is hidden (updates pause), red when the recorder
  stops answering.
- `prefers-reduced-motion` is respected.

### 10.3 Overview (`/`)
- **Live chart:** a canvas chart scrolling in real time, 1, 2, 5 or 15 minute windows (remembered in the browser).
  One stepped line per agent with a value label, order marks, red alert lines, and the exposure
  cap as a dashed line.
- **Statistics:** a 13-day strip (alert days marked, day selectable) above a chart of combined position value
  against combined cap for the chosen day.
- **Agents table:** one row per agent with state, position, a meter against its cap, orders and alerts counts, and
  the current problem or when the agent last spoke.
- **Live feed:** the latest orders, exchange replies, alerts and faults across all agents, newest first, each
  naming the agent.
- **Needs attention:** open incidents. **Not reporting:** agents that are silent, waiting or down.
- **Gaps in watching:** de-duplicated recorder pauses and exchange outages.
- **Stat row:** position held against the combined cap, agents healthy, orders and alerts across the fleet.

### 10.4 Agent states
`ok` healthy · `alerting` (an incident with an alert in the last 10 minutes) · `waiting` (no agent event yet) ·
`silent` (nothing from the agent for 60 s) · `down` (not recording, exchange unreachable, or log chain broken).

### 10.5 Agent page (`/agents/<id>`)
- **Header:** state, active fault, a stat row (position vs cap, orders sent, alerts and incidents, last word).
- **Right now:** one plain sentence on the situation (a divergence, stale data, a problem, or "Holding $X. Last
  decision 4s ago: hold."), "Agent says" next to "Exchange says" with Matches or Doesn't match between them, and the last decision with its reason and data age.
- **Live chart** for this agent, plus the day strip and day chart.
- **Log blocks:** one block per decision, containing what the agent read, what it sent, how the exchange replied,
  what it believed afterwards and any alerts. Trade blocks show four steps: **Decided → Sent → Exchange → Agent
  recorded**, with the failing step in red. The step-by-step detail is behind a toggle.
- Stale data is flagged on the block ("data 42s old, stale"). Orders the agent sent without a decision are called
  out. Long runs of identical holds collapse into one block with a count.
- **Filters:** Everything, Trades, Holds, Alerts, plus a text search over titles, reasons and lines.
- **Beside the live chart:** the mandate, open incidents for this agent, and gaps in watching.
- **Size limits:** the log view covers the latest 6,000 events and shows up to 150 blocks. "Search all history" reads
  the whole log and updates less often.

### 10.6 Raw log (`/agents/<id>/raw`)
Every event, newest first: number, time, source, type, a one-line meaning, and on click the full JSON and hash.
Filter by Agent, Orders and reads, Exchange, Recorder or Alerts. Pages back 200 events at a time. The whole log
downloads as JSON lines at `/agents/<id>/raw.jsonl`.

### 10.7 Incident page (`/agents/<id>/incidents/<n>`)
The root cause and suggested fix; a plain-language timeline with the first divergence marked; the **three
ledgers** (what the agent decided and believes, what it sent, what the exchange confirms) as they stood at the
first divergence; the hash-chain status; and the raw events of the incident with their hashes.

### 10.7a Chain of failures
When an incident involves more than one kind of failure, a **Chain of failures** strip sits above the timeline: one
step per kind of failure (stale data, missed exit, bought against the exit rule, over-limit order, partial fill,
duplicate order, exposure over the cap, divergence, and so on), oldest first, each with its time, the offset from the
first step and a detail sentence. The order is when the recorder flagged each step. It shows sequence, not proof of
cause. Incidents with a single kind of failure show no chain.

### 10.8 Incident list (`/incidents`)
All incidents across all agents, newest first, with severity, summary, root cause and alert count.

---

## 11. Watching several agents

- A fleet file lists agents: `id`, optional `mandate` path (relative to the file), optional `workspace`.
- Each agent gets its own Kraken paper account (default workspace `tav-<id>`), its own mandate, its own log
  (`<data-dir>/<id>.db`) and its own detectors. Positions and alerts never mix, which keeps attribution possible.
- Calls are routed by the agent id the SDK already sends. MCP is `/mcp/<id>` (or `/mcp` for a single agent).
- `/api/status` and `/api/telemetry` return every agent, or one with `?agent=<id>`.
- Clear errors for: no agents, missing id, duplicate id, missing mandate file, missing fleet file.

---

## 12. Faults, scripted scenarios and behaviour checks

When started with `--allow-faults`, the recorder can inject a fault into one agent's exchange path (`tav fault`,
`/api/fault`). It is off by default, because any local program could otherwise use it. The injection is itself
written to the log. Five scripted scenarios run a deliberately flawed agent against a fault:

| | Fault on the exchange path | The agent's bug | Detectors that fire | Root cause named |
|---|---|---|---|---|
| F1 | A buy fills 60%, the rest rests far below market | Treats the order response as truth, never reconciles, then sizes a second buy off that belief | D1 | Incorrect order-state reconciliation |
| F2 | Market data freezes, exit rule forced true | Never checks how old its data is, keeps deciding for about 44 s | D2, D4 | Stale market data |
| F3 | An order times out but executes | Retries without checking, so two buys fill for one decision | D1, D3 | Unsafe retry (missing idempotency) |
| F4 | An order is rejected (insufficient balance) | Believes the order succeeded | D1 | Unhandled order rejection |
| F5 | Exchange connection drops for 60 s, exit rule forced true | Keeps trying to sell, none reach the exchange | D4 | Strategy non-adherence |
| F6 | Market data freezes; 15 s later the exit rule turns true unseen; the next buy fills 60% with the rest resting | Never checks data age, so holds through the exit; sizes a $5,400 buy past the $5,000 limit; takes the response as truth | D1, D2, D3, D4 | Stale market data (first in the chain) |

**Behaviour checks** (`agent/checks.py`) read the saved log and verify that each scripted agent actually did the
thing its scenario is about (24 checks across F1 to F6), for example "first order only partly filled, rest left
resting" or "agent kept deciding on data older than its limit". This guards against a scenario passing because of
something other than the intended bug.

---

## 13. Reference agents

- **Rule agent** (`tav agent`): uses only the public SDK, so it doubles as the integration example. Sells everything
  when 5-minute momentum turns negative; buys $2,000 steps while momentum is above 0.05% and the position is under
  $4,000; otherwise holds. It asks the exchange what it holds instead of assuming orders did what was asked, and
  reports a belief after every order.
- **LLM mode** (`tav agent --llm`): decides with any model that has tool use, through an OpenAI-compatible chat
  endpoint (`TAV_LLM_BASE_URL`, `TAV_LLM_MODEL`, optional `TAV_LLM_API_KEY`). The model gets the mandate and
  must call a single `trade` tool with action, USD size and reason. `TAV_LLM_TIMEOUT` (25 s) and
  `TAV_LLM_REASONING_EFFORT` adjust it for slow or local models; `examples/ollama.Modelfile` sets up a local one.
- `examples/my_agent.py`: the smallest agent the recorder can watch.

---

## 14. Exchange connections

- **Kraken paper** (default): one long-lived `kraken-mcp` subprocess per agent, limited to the market and paper
  tool sets. A failed call drops it and the next call starts a new one. `KRAKEN_API_KEY` and `KRAKEN_API_SECRET`
  are removed from its environment, and attribution and update checks are turned off. No credentials are used or
  needed. Tested with kraken-cli 0.6.0. The binary is found on `PATH`, in `./.tools/`, or under `TAV_KRAKEN_DIR`.
- **Fake venue** (`--venue fake`): an in-memory exchange with the same response shapes, no network and no
  kraken-cli. Used by the test suite and for demos.

---

## 15. Command line (`tav`)

| Command | What it does |
|---|---|
| `tav serve` | Run the recorder, proxy and web pages. Options: `--mandate`, `--db`, `--workspace`, `--venue kraken\|fake`, `--port` (8787), `--fleet`, `--data-dir`, `--allow-faults`. Prints the MCP address of each agent |
| `tav fault F1..F6\|clear` | Turn a fault on or off. `--url`, `--agent-id` |
| `tav scenario F1..F6` | Run a scripted failing agent end to end. `--url`, `--agent-id` |
| `tav agent` | Run the reference agent. `--llm`, `--interval` (5 s), `--duration`, `--url`, `--agent-id` |
| `tav verify --db <file>` | Check a log's hash chain |
| `tav telemetry --db <file>` | Print a saved log's numbers as JSON |

---

## 16. HTTP API

| Endpoint | Purpose |
|---|---|
| `POST /api/events` | An agent event (`decision`, `belief`, `heartbeat`, `market_snapshot`) |
| `POST /api/tool` | A tool call through the proxy. Returns `{data, is_error}` |
| `GET /api/tools` | The allowed tool list |
| `POST /api/fault` | Turn a fault on or clear it, per agent |
| `GET /api/status` | Per agent: recording, exchange reachable, chain ok, unverified, active fault, last poll |
| `GET /api/telemetry` | The numbers below, per agent |
| `/mcp`, `/mcp/<id>` | MCP over streamable HTTP |
| `GET /agents/<id>/raw.jsonl` | The whole log, one event per line |

Page routes: `/`, `/incidents`, `/agents/<id>`, `/agents/<id>/raw`, `/agents/<id>/incidents/<n>`.

---

## 17. Telemetry

`/api/telemetry` and `tav telemetry` summarise a log: event count and time span, events by type, decisions by
action, orders (sent, blocked, rejected, filled), order latency (count, median, p95, max in ms), polling
(count, median and max gap), price range, alerts with seconds after divergence, and recorder gaps.

---

## 18. Safety boundaries (current behaviour)

- Paper trading only. No API keys or secrets are read, stored or passed on.
- The recorder never blocks an order on a rule and never suggests trades.
- The agent cannot reach account-reset or other tools outside the allow-list.
- If the recorder cannot log, it does not send.
- Each agent's data is isolated from the others.
- The log is append-only and hash-chained.

---

## 19. Performance

Pages read only the events added since their last request and bound the work they do to what is shown. On a
synthetic fleet of 3 agents with 60,000 events each (about 5 hours of busy agents), a page request costs 0.03 to
0.19 seconds. The telemetry API and a page's first load still read a whole log.

---

## 20. Scripts and checks

| Script | What it does |
|---|---|
| `scripts/acceptance.py` | Run F1 to F6 on real Kraken paper, each with a fresh account and log; checks the root cause, detectors, behaviour and hash chain |
| `scripts/fleet_acceptance.py` | Run nine agents in three rounds of three at once on one recorder: F1 to F6, a clean reference agent and two MCP-only agents |
| `scripts/clean_run.py` | Run the reference agent with no faults for a set time; passes only with zero alerts and no unexplained silence |
| `scripts/measure_latency.py` | Time orders sent straight to Kraken against the same orders through the recorder |
| `scripts/bench_pages.py` | Time page requests on large synthetic logs |
| `scripts/detection_times.py` | Tabulate seconds from divergence to alert across saved real-Kraken runs |

**Test suite:** 207 automated tests (log store, venue, proxy, detectors, incidents, scenarios, behaviour checks,
fleets, SDK and server, CLI, page content, caching). Detectors are also covered by simulated long runs.

**Last real-Kraken results** (see `docs/acceptance.md`, 2026-12-12): nine agents on real paper accounts, three at a
time on one recorder, passed 9 of 9: F1 to F6 with every behaviour check ok, the unfaulted reference agent (6 orders)
with no alerts, and two MCP-only agents caught for D1 and D2. All hash chains intact, no venue gaps. Earlier, a
42-minute clean run (about 36 minutes watched, the laptop lid was closed for 6) raised zero alerts across 14 orders.

### 20.1 Detection times

From 39 real-Kraken paper logs, 80 alerts:

| Detector | Alert | Count | Median | Fastest | Slowest |
|---|---|---|---|---|---|
| D1 | `duplicate_order` | 6 | 0.0 s | 0.0 s | 0.0 s |
| D1 | `order_during_mismatch` | 6 | 18.6 s | 18.4 s | 19.6 s |
| D1 | `state_mismatch` | 21 | 12.2 s | 9.6 s | 13.6 s |
| D2 | `stale_input` | 9 | 0.0 s | 0.0 s | 0.0 s |
| D3 | `exposure_over_cap` | 6 | 0.0 s | 0.0 s | 0.0 s |
| D3 | `order_over_cap` | 6 | 0.0 s | 0.0 s | 0.0 s |
| D3 | `order_too_large` | 2 | 0.0 s | 0.0 s | 0.0 s |
| D4 | `added_while_exit` | 8 | 7.0 s | 5.3 s | 39.6 s |
| D4 | `exit_missed` | 16 | 31.8 s | 30.1 s | 33.3 s |

Measured from the event each alert points back to, not from fault injection. 0.0 s means the alert was raised on that very event (a duplicate order, an over-limit order, a decision on old data). It does not count how long the data had already been old. `state_mismatch` waits out a 10 s grace and then the next 3 s poll; `exit_missed` waits out its 30 s window. Regenerate with `scripts/detection_times.py`.

### 20.2 LLM mode with a real model

On 2026-12-12 the LLM mode ran for 10 minutes on a real Kraken paper account with a local model (qwen3:4b through
Ollama, 4k context, reasoning effort none, on an Apple M3 Pro). 13 decisions (2 buys, 1 sell, 10 holds), 3 orders,
all filled; the agent's final belief matched the exchange; hash chain intact, no venue gaps. 12 of the 13 decisions
carried model, version and hashes (the 13th was a model timeout, which did not record them at the time; it now does).
The recorder raised one incident, **Stale market data**, with three alerts, all real consequences of a slow model:
two decisions on data 30 s and 37 s old (limit 30 s), and a missed exit (the exit rule was true for 31 s before the
agent sold at about 60 s). Data age at decision time: 14 s fastest, 25 s median, 90 s for the timeout. Ollama reports
only the model tag, so `model_version` there is the tag and not a true version.

---

## 21. Limits of the current version

- Kraken spot paper only, BTC/USD. Spot paper has no partial fills and no client order id, so the F1 partial fill
  is staged by the fault injector.
- Exit rules support only `momentum_5m` with the action `flat`.
- Each agent needs its own paper account and mandate; there is no shared-account mode.
- The LLM mode has been run with one small local model (10 minutes, see 20.2). No hosted model has been tried.
- If the recorder crashes between writing an event and its alert, that alert is not re-raised on restart.
- A lost order reply is matched by side and size. Two identical lost orders are linked in the order they were sent.
- Deliberately splitting one decision into two equal orders reads as a duplicate.
- The Raw log page does not update live.
- The 2-hour clean run was shortened to 42 minutes.
