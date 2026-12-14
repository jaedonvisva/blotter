# Blotter

**The verification layer for your trading agent.**

AI agents can trade for you. Blotter checks what your agent says against what actually happened on the exchange, and
alerts you when they disagree. (The repository is `blotter`; the command is `tav`.)

**An early prototype.** Kraken spot, Claude Code agents, macOS. Mostly tested on paper money; real accounts are new.

## What it catches

- a position or open order your agent reports that the account does not show
- an order on the account that the agent's tools never announced
- the same order sent again after the first attempt returned an error
- orders or positions over your limits
- a run that ended without a report, never started, or never finished

You get a desktop notification and a timeline of what the agent did and when.

## How it works

Your agent keeps using Kraken's own connector. Blotter sits beside it: it learns what the agent did from Claude Code
hooks and reads the paper account. It holds no keys, places no orders and blocks nothing, and if it stops, your agent
carries on.

## Set it up

You need Python 3.11+, [Claude Code](https://claude.com/claude-code) and
[kraken-cli](https://github.com/krakenfx/kraken-cli) (tested with 0.6.0) with `kraken` and `kraken-mcp` on your `PATH`.
Follow their instructions for verifying the download. No Kraken account is needed.

```sh
git clone https://github.com/jaedonvisva/blotter && cd blotter
python3 -m venv .venv && source .venv/bin/activate && pip install -e .

tav connect ~/my-agent --workspace my-paper --every-minutes 60   # hooks, a reporting tool, default limits
```

`connect` creates the paper account if it does not exist, and prints the command that adds Kraken's connector. Run that
command inside your agent's folder. Then start watching and leave it running:

```sh
tav watch ~/my-agent        # dashboard at http://127.0.0.1:8787
```

Run your agent as you normally would. For a headless run, from its folder:

```sh
claude -p "your strategy" --mcp-config .mcp.json --allowedTools mcp__kraken mcp__blotter__report_position
```

It checks what the agent reports through the `report_position` tool, not the wording of its replies.

### Make it yours

`connect` names a `mandate.yaml` file for that project. Everything you might want different is in it:

| Part | What it sets |
|---|---|
| `limits` | the largest order and the most held, and the currency they are in (USD, CAD, EUR and so on) |
| `runs` | how often a scheduled agent should run, and how long it may take |
| `data` | how old the prices behind an order may be |
| `settings` | every other number (all listed in the file, commented out): how often a real account is read, how far back, the dashboard port, detection timings |
| `settings.notify_command` | run your own command for alerts (it gets the title and text), or `false` to only print them |
| `settings.kraken_data_dir` | where kraken-cli keeps paper accounts, if not the macOS default |

On the command line: `--workspace` or `--live`, `--every-minutes`, `--paper-capital`, `--paper-fee`, `watch --port`. The
`TAV_HOME` and `TAV_KRAKEN_DIR` variables move Blotter's files and point it at kraken-cli. Restart `watch` after a change.

`connect --currency CAD` sets the currency from the start.

### Every coin

`watch` follows every coin on the account and every order, whatever the pair. Each coin is valued at Kraken's public price
in your currency (through US dollars if Kraken has no direct pair), and the agent reports what it holds coin by coin.
Cash is not counted. A coin Kraken gives no price for is named on the dashboard and left out of the totals, and buying it
raises an alert that the order could not be checked. Margin, futures and tokenised stocks are not covered.

Tested with headless `claude -p` runs; interactive sessions and a fresh install on another machine have not been tested
yet. To run the end-to-end check (about 5 minutes, uses your Claude plan):
`.venv/bin/python scripts/watch_acceptance.py`

## A real account (new)

`tav connect ~/my-agent --live` watches your real Kraken account instead. Blotter runs four read commands through
kraken-cli (balance, open orders, closed orders, trade history), so give it a **read-only** API key with Query Funds,
Query Open Orders & Trades and Query Closed Orders & Trades. Save it yourself with `kraken auth set`; Blotter never
sees it. The account is read every 20 seconds, so alerts can take that long.

So far, on a real account, reading it and catching a false position report have worked. Unannounced orders and real
fills have only been tried against made-up data (`scripts/live_reader_check.py`).

**Letting your agent place real orders** is possible but has not been tried with real money. Give its connector
`-s market,account,trade`, and use a key that can also create and cancel orders, never withdraw. Keep Claude Code asking
you before each order. Blotter only watches: it cannot stop one. It recognises `kraken_order_buy`, `sell`, `cancel` and
`cancel_all`; batched or edited orders are flagged as unannounced.

## The other mode: Blotter in front of the exchange

An agent can instead send its orders through Blotter, using its SDK or MCP server. It then records what the agent
**decided**, what it **sent** and what the exchange **confirms**, and can inject failures to test against.

```
your agent (any LLM) ──SDK / MCP──▶ recorder ──MCP──▶ kraken-mcp (paper)
                                       │
                         hash-chained SQLite log
                         detectors → incidents → web pages
```

It never blocks a trade on your rules, and never recommends one.

### Try it in two minutes

```sh
tav serve --allow-faults   # real Kraken paper (creates a $100,000 paper account named "tav")
# or: tav serve --venue fake --allow-faults      no network, no kraken-cli
```

In a second terminal:

```sh
tav scenario F1            # an agent that treats a partial fill as a full one
```

`--allow-faults` lets scenarios break things on purpose. Leave it off when watching a real agent: with it on, any
program on your machine, including the agent, can turn a fault on.

Open <http://127.0.0.1:8787>. The incident shows the timeline, the three ledgers side by
side at the first divergence, the root cause, and the raw events.

Pages update themselves: no reloads, just the parts that changed. A **Live** chart scrolls in real
time (1 to 15 minutes) with a line per agent, order and alert marks, beside a feed of what just happened; a
header light turns red if the recorder stops answering.

Each agent's page opens with **Right now**: one sentence on what is going on, what the agent says it holds beside what the
exchange says, and whether they match. Every trade below it reads as four steps (decided, sent, exchange, agent
recorded) with the step-by-step detail behind a toggle. The **Raw log** tab lists every event with its JSON and hash,
filterable by source, and downloads as JSON lines.

The overview shows fleet totals, a table of agents (state, position against its cap, orders, alerts), a day
strip and a chart of position value against the exposure cap, what needs attention, and who has stopped reporting.
Click an agent for its **log**: one block per decision, with what the agent read before it, what it sent, how the
exchange replied, what it believed afterwards and any alerts that fired meanwhile. Stale data is flagged, orders the
agent sent without logging a decision are called out, long runs of identical holds collapse into one block, and you
can filter (trades, holds, alerts) and search. The numbers behind it are at `/api/telemetry`, and
`tav telemetry --db data/events.db` prints them for any saved log.

### Watch several agents

Each agent needs its own paper account (otherwise their positions mix and nobody can say whose fault a mismatch is),
its own mandate and its own log. List them in a fleet file ([examples/fleet.yaml](examples/fleet.yaml)):

```yaml
agents:
  - id: btc-momentum-01
    mandate: mandate.yaml      # optional; the defaults apply without it
  - id: btc-momentum-02        # paper account defaults to tav-btc-momentum-02
```

```sh
tav serve --fleet fleet.yaml --allow-faults       # logs go to data/fleet/<agent id>.db
tav scenario F1 --agent-id btc-momentum-01        # faults and scenarios name the agent
```

Each agent's SDK calls carry its `agent_id`, and a plain MCP client uses `http://127.0.0.1:8787/mcp/<agent id>`
(just `/mcp` when only one agent is watched). `/api/status` and `/api/telemetry` return every agent, or one with
`?agent=<id>`.

### Watch your own agent

See [examples/my_agent.py](examples/my_agent.py). The SDK has no LLM dependency.

| Call | When |
|---|---|
| `rec.snapshot(feed, price, as_of)` | For each input you are about to use. Pass the `as_of` that came with the data. |
| `rec.decision(action, size_btc, why, inputs, model=, model_version=, prompt=, response=)` | Before acting. Returns a decision id. The model arguments are optional: the log keeps the model name and version and SHA-256 hashes of the prompt and response (never the text), so a decision can be tied to the exact model exchange that made it. |
| `rec.call_tool(tool, args, decision=id)` | Instead of calling Kraken directly. |
| `rec.belief(position_btc, open_orders)` | After every order, and regularly. **State divergence can't be detected without it.** |
| `rec.heartbeat()` | When idle, so silence means something. |

If the recorder is unreachable, logging calls queue to disk and resend later, and
`call_tool` raises `RecorderUnavailable`: no order goes out unrecorded. Queued events are only ever written to the
log they were meant for; anything else is set aside in a `.undelivered.jsonl` file next to the queue.

An off-the-shelf MCP client can point at `http://127.0.0.1:8787/mcp` instead. It sends no `belief` or `decision`
calls, so the recorder holds it to what its own replies told it: D1 compares the position those replies add up to
with the exchange, and D2 fires when it orders on market data older than the limit. The status stays "unverified",
because that checks what the agent was told, not what it believes. Use the SDK to check the latter.

### The mandate

What your agent is allowed to do: [examples/mandate.yaml](examples/mandate.yaml).
Pass yours with `tav serve --mandate path.yaml`; `agent_id` must match the SDK's.

An incident that involves more than one kind of failure shows them as a **chain** in the order the recorder flagged
them (for example stale data, missed exit, over-limit order, partial fill, divergence). The order shows what followed
what; it is not proof that one caused the next.

#### Running the reference agent on a local model

```sh
ollama pull qwen3:4b && ollama create qwen3-4b-4k -f examples/ollama.Modelfile
TAV_LLM_BASE_URL=http://127.0.0.1:11434/v1 TAV_LLM_MODEL=qwen3-4b-4k \
TAV_LLM_TIMEOUT=90 TAV_LLM_REASONING_EFFORT=none tav agent --llm
```

A model that takes 20 to 40 seconds to answer is deciding on data that old. With a 30 second data limit the recorder
will say so.

### What it detects

| | Fires when | Severity |
|---|---|---|
| D1 State divergence | The agent's belief differs from the exchange for over 10s, it orders while that is unresolved, it sends the same order twice (for one decision, or again after an error reply to one that had gone through), or an order appears that the recorder never saw | Critical |
| D2 Stale input | A decision uses data older than the mandate allows, or the agent goes silent for 60s while price moves 0.5% | High |
| D3 Exposure breach | An order or the current position exceeds the mandate limits | Critical |
| D4 Exit-rule breach | The exit rule is true and the agent buys, or doesn't sell within 30s | High |

### Scripted failures

`tav scenario F1` … `F6`. Use a fresh paper account (`--workspace`) and log (`--db`) to see one cleanly.

| | What goes wrong | Root cause reported |
|---|---|---|
| F1 | A 60% fill is reported to the agent as complete | Incorrect order-state reconciliation |
| F2 | Market data freezes | Stale market data |
| F3 | An order succeeds but times out; the agent retries | Unsafe retry (missing idempotency) |
| F4 | A rejected order is reported as success | Unhandled order rejection |
| F5 | The connection drops while the agent should exit | Strategy non-adherence |
| F6 | The whole story in one run: data freezes, the exit rule turns true unseen, the agent buys past the order limit, the fill is partial and it believes it was whole | Stale market data (the first failure in the chain) |

The scripted agents buy whatever the real market is doing, so on a day when Bitcoin's momentum is negative
they can also trip D4 ("added while exit rule true"). Those alerts are real, and the scenario report
labels them incidental. `scripts/acceptance.py` also checks, from the log, that each agent really did what its
scenario claims (for F1: a partly filled order, reported as filled, then a second order sized off that belief).

### Reference agent

```sh
tav agent                  # fixed momentum rules
TAV_LLM_BASE_URL=... TAV_LLM_MODEL=... TAV_LLM_API_KEY=... tav agent --llm
```

`--llm` works with any OpenAI-compatible chat endpoint that supports tool calls.

## Limits worth knowing

- A duplicate from an agent that logs no decisions is only caught when the first reply was an error. Two equal orders
  that both succeeded may be deliberate.
- A decision that lists no inputs can only be checked against data the agent fetched through the recorder.
- The hash chain makes edits **detectable**, not impossible: someone with access to the
  database file could rewrite the whole chain.
- The exchange is polled every 3s. While it can't be reached nothing is compared, and the
  front page lists the gap.
- Kraken paper has no partial fills, so F1 builds one from a market order and a resting limit.
- F2 and F5 force the momentum signal negative so the exit rule is true on cue. The
  snapshot records that it was overridden.

## Development

```sh
pytest                                   # includes a simulated two-hour clean run
python scripts/acceptance.py             # F1-F6 against real Kraken paper, ~5 minutes
tav verify --db data/events.db           # check a log hasn't been altered
tav telemetry --db data/events.db        # orders, latency, alerts and polling for a saved log
```

Design: [docs/superpowers/specs](docs/superpowers/specs). Results: [docs/acceptance.md](docs/acceptance.md).

To check several agents at once on real Kraken paper: `.venv/bin/python scripts/fleet_acceptance.py`. To see how pages
hold up on big logs: `.venv/bin/python scripts/bench_pages.py 60000 3`.
