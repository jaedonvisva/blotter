# Design: Flight recorder for AI trading agents

Date: 2026-12-11
Status: awaiting approval
Source: "MVP Spec: Decision-to-Fill Attribution for AI Trading Agents", draft v0.1

Items marked **(my call)** were not decided by Jaedon and are open to change.

## Intent

An AI agent trades through a broker's MCP server. When it misbehaves, nobody can
say what happened, in what order, and what went wrong first. This tool records
what the agent decided, what it sent, and what the venue confirms, detects when
they disagree, and explains the first divergence.

Jaedon wants **a tool he can rely on**. It ships as an SDK so anyone can plug in
their own LLM.

## Goals

1. Five scripted failures (F1-F5) each produce an incident with the correct root cause.
2. A 2-hour clean run produces zero alerts.
3. Each alert fires within 15s of its triggering event.
4. The recorder never silently stops recording. Any gap is itself recorded and shown.
5. Someone with their own Python agent and LLM can install and connect it.

## Non-goals

Live trading, other venues or assets, multiple agents, blocking orders on
mandate rules, LLM-written narratives, auth, teams, billing, hosting,
non-Python SDKs, trade recommendations.

## Anti-goals

- False alarms that teach the user to ignore alerts.
- An incident page that looks healthy because the recorder was not watching.
- Anything that ties the user to a particular LLM or agent framework.

## Constraints

Kraken facts, from the kraken-cli README and guides, read 2026-12-11:

- Spot paper trading has **no partial fills**.
- Resting limit orders are only checked against the market when a paper command runs.
- Spot paper `buy`/`sell` have **no documented client order id**.
- The `account` MCP service reads the **live** account and needs API keys.
- `kraken-mcp -s market,paper` starts the server with no credentials.

So the MVP uses `market,paper` only and holds no keys.

Not yet verified: the MCP tool names and response shapes for the paper service,
and whether two `kraken-mcp` processes share paper state. **The first build task
is to install it and record real responses.**

## Approaches

| Approach | Trade-off |
|---|---|
| **1. Local recorder, one command (chosen)** | Easy to try, few moving parts, data stays local, survives an agent crash. No shared dashboard. |
| 2. FastAPI + Supabase + Next.js | Nicer UI and a path to hosting. Every user needs a database; a network outage can lose events. |
| 3. Everything inside the SDK | Simplest setup. Dies with the agent, and the agent can tamper with its own log. |

Jaedon chose 1, with the database swappable later.

## Parts

```
your agent (any LLM)
  |  SDK: decision, belief, snapshot          (HTTP)
  |  tool calls                               (MCP)
  v
recorder service (one process) ---- MCP ----> kraken-mcp -s market,paper
  proxy + fault injector
  venue poller
  event store (SQLite, hash-chained)
  ledgers -> detectors -> incidents
  web pages on localhost
```

### SDK

```python
rec = Recorder(agent_id="btc-momentum-01")
snap = rec.snapshot(feed="kraken", price=..., as_of=...)
d = rec.decision(action="buy", size_btc=0.05, why="momentum up", inputs=[snap])
rec.call_tool(<kraken order tool>, args, decision=d)
rec.belief(position_btc=0.05, open_orders=[])
```

- No LLM dependency.
- Beliefs and positions are in **BTC, not USD**, so price movement alone never
  looks like divergence. **(my call)**
- `call_tool` attaches the decision id to the order. An agent using a plain MCP
  client still works: the proxy links the order to the latest decision and marks
  the link as inferred. **(my call)**
- If the recorder is unreachable, SDK logging calls do not crash the agent. They
  queue to disk and resend, keeping original timestamps. **(my call)**

### Proxy

- Forwards MCP tool calls and records each one before forwarding.
- **If it cannot record an order, it refuses to forward it.** This is not
  mandate blocking; it prevents unrecorded trades. **(my call)**
- Generates its own `client_order_id` and maps it to the Kraken order id in the response.
- Adds an `as_of` time to every market-data response, which the agent passes into
  its snapshot. This is how frozen data is detectable. **(my call)**

### Venue poller

- Reads paper status, open orders and history every 3s, and right after each
  order. The spec said 5s; with a 10s grace window that leaves no margin on the
  15s target. **(my call)**
- Polling is also what makes resting paper limits fill.
- An order at the venue with no matching intent raises an alert.
- If polling fails, it records the gap and divergence checks pause instead of
  comparing against old data.

### Event store

- One `events` table with the fields from spec section 6. SHA-256 over canonical
  JSON including the previous hash. Updates and deletes are rejected.
- All access goes through one small interface (append, read by range, verify
  chain), so Postgres can replace SQLite.
- The chain makes tampering detectable, not impossible: anyone with access to the
  file could rewrite the whole chain.

### Ledgers

Pure functions of the event log: given a point in time, return the decision,
intent and venue ledgers. Replaying a log gives the same alerts every time.

### Detectors

| Detector | Fires when | Severity |
|---|---|---|
| D1 State divergence | Latest belief differs from venue (position by more than 0.00001 BTC, or open orders differ) for over 10s; or a new order is sent while that is unresolved; or a venue order has no intent | Critical |
| D2 Stale input | A decision uses an input older than `max_input_age_seconds`; or the agent sends nothing for 60s while price moves over 0.5% | High |
| D3 Exposure breach | Position plus open buys plus the new order exceeds `max_exposure_usd`; or venue exposure already exceeds it; or one order exceeds `max_order_usd` | Critical |
| D4 Exit-rule breach | An exit condition computed from venue data is true and the agent adds to the position, or has not sent an exit within 30s | High |

`momentum_5m` is the percent change between the current price and the price five
minutes earlier, from venue data. The 60s, 0.5%, 30s, tolerance and order-size
check are **(my call)**; all are settings in the mandate YAML or config.

If an order is sent and no belief follows within 30s, the UI shows "agent state
unverified" so silence does not read as agreement. **(my call)**

### Incidents and root cause

An alert joins the open incident if it arrives within 10 minutes of that
incident's last alert **(my call)**; otherwise it opens a new one. Root cause
uses the labels and suggested fixes below. The first divergence is the earliest
event in the incident where the ledgers disagree or a mandate rule is broken.
Several rules can match one incident, so the first match in this order wins
**(my call)**:

| Order | Evidence | Root cause | Suggested fix |
|---|---|---|---|
| 1 | Belief shows an order live or filled, venue shows it rejected | Unhandled order rejection | Handle reject status before updating internal state |
| 2 | Two intents with the same side and size for one decision | Unsafe retry (missing idempotency) | Reuse `client_order_id` on retry; check open orders before resending |
| 3 | Decision input older than the limit | Stale market data | Reject decisions on inputs older than the mandate limit |
| 4 | Belief quantity above venue filled quantity | Incorrect order-state reconciliation | Reconcile against venue-confirmed fills before sizing new orders |
| 5 | Exit rule true, no exit intent | Strategy non-adherence | Evaluate exit rules before any new entry |
| - | None of these | Unclassified | Timeline shown anyway |

The mandate is a YAML file (spec section 6.1) given to the recorder at startup
and recorded as `mandate_set`.

### Web pages

Server-rendered from the recorder service, bound to localhost. A status banner
(recording, venue reachable, hash chain valid), the incident list, and the
incident page with the five sections in spec section 10.

### Fault injector

Lives in the proxy, run per scenario from the command line. Records
`fault_injected`, which **detectors and root cause logic never read**.

| # | Injection | Expected root cause |
|---|---|---|
| F1 | Split the buy: 60% as a market order, 40% as a limit far below the price. Tell the agent it all filled. | Incorrect order-state reconciliation |
| F2 | Freeze market-data responses, including `as_of` | Stale market data |
| F3 | Forward the order, return a timeout to the agent | Unsafe retry |
| F4 | Alter the order so Kraken rejects it, return success | Unhandled order rejection |
| F5 | Block the agent's tool calls for 60s while the exit rule is true | Strategy non-adherence |

For F2 and F5 the exit rule must be true on cue. Real prices will not cooperate,
so scenario runs can override the momentum signal, and the override is recorded.
**(my call)**

### Reference agent

An example that uses only the public SDK, with two modes **(my call)**:

- **Scripted:** no LLM, deterministic. Used for the fault scenarios, so a failing
  test means the recorder is wrong, not that the model behaved differently.
- **LLM:** any model with tool use. Used for the clean run and the demo.

## Testing

- Unit tests for the hash chain, ledgers, each detector and root cause mapping.
- F0-F5 run end to end against a fake venue built from recorded Kraken
  responses, with a controllable clock.
- Acceptance: F1-F5 against real Kraken paper, then the 2-hour clean run.

## Done

The checklist in spec section 11.

## Order of work

1. Install kraken-mcp, record real responses, build the fake venue.
2. Event store, proxy, SDK, scripted agent.
3. Poller, ledgers, D1, D3, F1, F3.
4. D2, D4, F2, F4, F5, root cause.
5. Web pages, clean run, LLM agent, demo.

## Left to the builder

Module layout, libraries, SQLite schema details, page styling, command names.
Package name stays `trade_agent_view` until the product has a name.
