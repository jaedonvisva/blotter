# Blotter

**The verification layer for your trading agent.**

AI agents can place trades for you. Blotter checks what your agent says and does against what your Kraken account
actually shows, and alerts you when they disagree. It never places, changes or cancels an order.

(The repository is `blotter`; the command is `tav`.)

## What it catches

| Alert | When |
|---|---|
| False report | The agent says it holds or has waiting something the account does not show |
| Unannounced order | An order is on the account that the agent's tools never sent, including one placed by hand |
| Over your limits | An order, or what you hold, is above the most you allow |
| Stale data | An order is sent on prices older than you allow |
| Repeated order | The same order is sent again after the first went through but replied with an error |
| Unchecked run | A run placed orders and ended without saying what it holds |
| Missed or unfinished run | A scheduled agent did not start, or did not finish |
| Account unreachable | Blotter cannot read the account, so nothing is being checked |

Alerts arrive as desktop notifications. A local dashboard shows what the agent did and when, what it reported, what the
account showed, and each problem as its own incident.

## Supported

- **Exchange:** Kraken spot, on every coin and pair, with a real or a paper account
- **Agent:** [Claude Code](https://claude.com/claude-code), interactive or scheduled
- **System:** macOS, Python 3.11 or newer
- **Kraken tools:** [kraken-cli](https://github.com/krakenfx/kraken-cli) 0.6.0 (`kraken` and `kraken-mcp`)

Margin, futures and tokenised stocks are not covered. Other agents can use the [SDK](#agents-built-without-claude-code).

## Install

Install kraken-cli by following its instructions, including verifying the download. Then:

```sh
git clone https://github.com/jaedonvisva/blotter && cd blotter
python3 -m venv .venv && source .venv/bin/activate && pip install -e .
```

`tav` looks for `kraken` and `kraken-mcp` on your `PATH`. If they are somewhere else, point it at their folder:

```sh
export TAV_KRAKEN_DIR=/path/to/kraken-tools
```

## Quick start (paper money)

No Kraken account or API key is needed.

```sh
tav connect ~/my-agent --workspace my-paper    # set the agent's folder up to be watched
```

`connect` creates the paper account if there is none, writes a settings file for the project, and prints the command
that adds Kraken's connector. Run that command inside your agent's folder, then start watching and leave it running:

```sh
tav watch ~/my-agent                           # dashboard at http://127.0.0.1:8787
```

Run your agent as you normally would. For a scheduled or headless run on paper, from its folder:

```sh
claude -p "your strategy" --mcp-config .mcp.json --allowedTools mcp__kraken mcp__blotter__report_position
```

The agent reports what it holds through a `report_position` tool that Blotter adds. If it places an order and tries to
finish without reporting, Blotter asks it to report once.

## Real accounts

```sh
tav connect ~/my-agent --live --currency CAD
tav watch ~/my-agent
```

Blotter reads your account through four kraken-cli commands: balance, open orders, closed orders and trade history.
Create an API key and save it yourself with `kraken auth set`. Blotter never reads or stores the key.

| You want | Key permissions | Connector for the agent |
|---|---|---|
| Watch only | Query Funds, Query Open Orders & Trades, Query Closed Orders & Trades | `-s market` (prices only) |
| An agent that trades | The above, plus creating, modifying and cancelling orders | `-s market,account,trade` |

**Before you let an agent trade real money:**

- **Blotter alerts; it does not block.** Going over a limit raises an alert and does not stop the order.
- Keep Claude Code asking you to approve every order. Do not use the headless command above, which approves all Kraken
  tools.
- Never give a key withdrawal permission.
- The agent's connector and Blotter use the same key, the one saved in kraken-cli.

The account is read every 20 seconds, so an alert can take that long. Orders already there when Blotter first starts
are taken as the starting point. Orders placed while it is stopped are checked when it starts again, up to a day back.
Batched or edited orders are reported as unannounced.

## Settings

`connect` tells you where the project's `mandate.yaml` is. Restart `watch` after changing it.

| Part | What it sets | Default |
|---|---|---|
| `limits.max_order`, `limits.max_exposure` | The largest order, and the most held plus waiting to be bought | 500 and 2000 |
| `limits.currency` | What the limits are in (USD, CAD, EUR and so on) | USD |
| `data.max_input_age_seconds` | How old the price behind an order may be | 120 |
| `runs` | How often a scheduled agent should run, and how long it may take | off |
| `settings` | Every other number, listed in the file and commented out | |
| `settings.notify_command` | Your own command for alerts (it receives the title and text), or `false` to only print them | macOS notification |

On the command line: `connect --every-minutes`, `--currency`, `--paper-capital`, `--paper-fee`, and `watch --port`.

Each coin is valued at Kraken's public price in your currency, through US dollars where there is no direct pair. Cash is
not counted. A coin Kraken gives no price for is named on the dashboard and left out of totals, and buying it raises an
alert that the order could not be checked.

## What is stored, and where

Your data stays on your Mac. Blotter's only outside requests are to Kraken, through kraken-cli.

- `connect` adds hooks and one tool permission to the project's `.claude/settings.json`, and its reporting tool to
  `.mcp.json`. To disconnect, remove those entries.
- Each project's settings and log are in `~/.trade-agent-view/watch/` (move it with `TAV_HOME`).
- The log holds the agent's Kraken tool calls, its reports and the start of its final replies. Text that looks like a
  key is removed. Entries are hash-chained, so edits can be detected, though someone with access to the files could
  rewrite the whole chain.
- The dashboard listens on `127.0.0.1` only and has no login.

## Agents built without Claude Code

`tav serve` puts Blotter between an agent and the exchange: the agent sends its orders through it, using the Python SDK
or MCP. It records what the agent decided, what it sent and what the exchange confirmed. This mode trades **Kraken paper
only, BTC/USD only**.

```sh
tav serve --allow-faults     # or add --venue fake to run with no network and no kraken-cli
tav scenario F1              # in a second terminal: an agent that treats a partial fill as a full one
```

Open <http://127.0.0.1:8787> to see the incident: the timeline, the first point where the records diverged, the root
cause and the raw events. `--allow-faults` lets the scenarios break things on purpose; leave it off with a real agent.

### Connect your agent

See [examples/my_agent.py](examples/my_agent.py).

| Call | When |
|---|---|
| `rec.snapshot(feed, price, as_of)` | For each input you are about to use |
| `rec.decision(action, size_btc, why, inputs, ...)` | Before acting; returns a decision id |
| `rec.call_tool(tool, args, decision=id)` | Instead of calling Kraken directly |
| `rec.belief(position_btc, open_orders)` | After every order, and regularly. Without it, state cannot be compared |
| `rec.heartbeat()` | When idle, so silence means something |

If Blotter is unreachable, log calls are queued and sent later, and `call_tool` raises `RecorderUnavailable`, so no
order goes out unrecorded. An MCP client can use `http://127.0.0.1:8787/mcp` instead; it is then checked against what
Blotter's replies told it.

This mode adds two checks: a **broken exit rule** (the rule in the mandate is true and the agent buys, or does not sell)
and an agent that **goes quiet** while the market moves. Set the mandate with `--mandate`
([example](examples/mandate.yaml)).

### Several agents

Give each agent its own paper account, list them in a [fleet file](examples/fleet.yaml), and run:

```sh
tav serve --fleet fleet.yaml
```

Each agent has its own mandate, log and `/mcp/<agent id>` address.

### Failure scenarios

With `--allow-faults`, `tav scenario F1` to `F6` reproduce common ways agents go wrong:

| | What goes wrong |
|---|---|
| F1 | A partial fill is reported to the agent as complete |
| F2 | Market data freezes |
| F3 | An order succeeds but times out, and the agent retries |
| F4 | A rejected order is reported as a success |
| F5 | The connection drops while the agent should exit |
| F6 | Several of these in one run |

## Development

```sh
pip install -e ".[dev]"
pytest
tav verify --db data/events.db       # check a log has not been altered
tav telemetry --db data/events.db    # orders, latency and alerts for a saved log
```

## License

[MIT](LICENSE). Blotter is an independent project, not affiliated with or endorsed by Kraken. It is not financial
advice, and it comes with no warranty: check your account on Kraken itself before acting on what it shows.
