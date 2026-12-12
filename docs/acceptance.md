# Acceptance results

Checked against the design's "Done" list (spec section 11). Run on 2026-12-11 with kraken-cli 0.6.0,
real Kraken **paper** trading, on branch `feat/flight-recorder`.

| Item | Status | Evidence |
|---|---|---|
| Reference agent trades BTC/USD on Kraken paper through the proxy | Done | Every F-scenario and the clean-run attempt below placed real paper orders through the recorder |
| All events land with a valid hash chain | Done | `tav verify` / `chain ok` on every log produced (acceptance x2, 20-minute clean-run attempt) |
| F1 to F5 each produce an incident with the correct root cause | Done | `scripts/acceptance.py`, passed 5/5 three times, the last on the final code (see below) |
| Each alert fires within 15s of its triggering event | Done | Divergence alerts at 10.6 to 13.6s after the first divergence; order-based alerts at 0.0s; "exit missed" at 30 to 33s, which is its own 30s window plus 15s allowance |
| Clean run of 2 hours produces zero alerts | **Shortened, by the owner's call** | 42 minutes by the clock on real Kraken paper (about 36 minutes watched; the laptop lid was closed for 6 minutes): 0 alerts, 0 venue gaps, intact chain, 14 orders. See below |
| Incident page renders the F1 example from real data | Done | Viewed in a browser against a real Kraken paper run; the first divergence is highlighted on the agent's wrong belief, as in the spec's example |
| 2-minute screen recording of F1 | **Partly done** | A 7-frame GIF (`f1_incident_demo.gif`, saved to the owner's Downloads) of a real F1 run: the front page filling in live, then the incident page. It is a GIF, not a 2-minute video |

## F1 to F5 on real Kraken paper

Final code, `data/acceptance/1211-150038/` (not committed):

| | Root cause reported | Detectors | First alert after divergence | Venue gaps |
|---|---|---|---|---|
| F1 | Incorrect order-state reconciliation | D1 | 13.6s | 0 |
| F2 | Stale market data | D2, D4 | D2 0.0s, D4 33.2s | 0 |
| F3 | Unsafe retry (missing idempotency) | D1, D3 | 0.0s | 0 |
| F4 | Unhandled order rejection | D1 | 13.3s | 0 |
| F5 | Strategy non-adherence | D4 | 33.3s | 0 |

Across the three real runs, divergence alerts took 10.6 to 13.6s. That is inside the 15s target but not by a wide
margin: the rule waits 10s, then needs a venue poll (about every 3.6s) to notice.

When Bitcoin's real five-minute momentum is negative, the scripted agents are buying against their own exit rule,
so extra D4 alerts appear (they did in two of the three runs, and in the F1 demo). They are correct, and the root
cause stays right. For the same reason D4 can land before D2 in F2, where the design expects D2 first.

## Behaviour checks (added after the audit)

`check_behaviour` reads the log and confirms each scripted agent really did what its scenario claims, separately
from whether a detector fired. Real Kraken run `data/acceptance/1211-152816/` (with `telemetry.json`): 5/5 scenarios
passed and all 17 checks passed. The same checks also pass on the earlier run `1211-150038`, and fail when run
against a different scenario's log or a log with no fault (covered by tests).

Incidental alerts: in F1 this run, Bitcoin's real momentum was negative, so the agent's opening buy also raised D4
`added_while_exit` (7.1s). That is real, is not what F1 tests, and is now labelled incidental in the report. The
scripted agents were deliberately not changed to wait for positive momentum.

## Proxy delay

`scripts/measure_latency.py`, 10 paper orders each way on real Kraken:

| | Median per order |
|---|---|
| Straight to Kraken | 64 to 91 ms |
| Through the recorder, before the fast-path change | 1,271 ms (adds about 1,207 ms) |
| Through the recorder, after | 166 ms (adds about 75 ms) |

The recorder is still on the order path: if it is down, orders are refused rather than sent unrecorded.

## Clean run (F0): 42 minutes, stopped early by the owner

The design asks for 2 hours. After 42 minutes the owner judged the run long enough and stopped it.
That is a decision to shorten the check, not a pass of the 2-hour requirement.

Real Kraken paper, `data/f0/1211-141640/` (not committed), rule-based reference agent, before the
fast-path proxy change:

| | |
|---|---|
| Alerts | **0** |
| Incidents | 0 |
| Events / hash chain | 3,301 / intact |
| Venue gaps recorded | 0 |
| Orders | 14 (10 buys, 4 sells), none rejected, each with acknowledgement, fill and close |
| Decisions | 371 (357 hold, 10 buy, 4 sell) |
| Peak exposure | $6,006 of the $10,000 limit |
| Venue polls | 604 snapshots; median 3.6s apart, 95th percentile 4.1s, excluding one 352s lid-closed gap |
| Agent errors | 0 |

What this run did **not** test:

- **A quiet market.** Price stayed within $46,543 to $46,790 (0.5%). The agent held 96% of the time.
  The "agent went quiet while price moved" check and the exposure limit were never near their thresholds.
- **The exit rule, barely.** The rule became true while the agent held a position only 4 times. The agent
  sold within 2 to 3 seconds each time, so a slow exit was never put to the test.
- **The laptop sleeping.** The lid was closed from 14:20:28 to 14:26:17 (about 6 minutes). The log is
  silent for that time and the recorder did **not** record it as a gap, because the processes were
  suspended and resumed with nothing failing. **Fixed afterwards**: the recorder now records a
  `recorder_stalled` gap when polls are more than 15s apart, resets its timers, and lists it on the front page
  (covered by tests; not re-run on the real exchange).

`scripts/clean_run.py` flags such a silence and would have reported this run as FAIL.

Supporting evidence from simulation, not the real exchange: the test suite includes a simulated 2-hour
run, and eight more simulated random markets (16 hours, about 390 orders) raised zero alerts. That
exposed one real false positive (an agent seeing fresher prices than the last poll), now fixed.

## F6, the whole story in one run (`data/acceptance/1211-170357/`)

Real Kraken paper: **passed**. One incident, root cause **Stale market data**, detectors D1, D2, D3 and D4, all 7
behaviour checks ok (data frozen, decisions on 50 s old data, exit rule true for 69 s with no sell, a $5,400 buy
against a $5,000 limit, a 60% fill with the rest resting, the agent reporting the whole order as filled), hash chain
intact. The chain on the incident page read: Over-limit order and Partial fill at +53 s, then Divergence at +65 s,
after Stale data and Missed exit at +33 s. It also opened with a leading "Bought against the exit rule" step, 33 s
earlier: the scripted agent's opening buy happened while real BTC momentum was negative, so that alert is true but
incidental to the scenario (the same effect as the incidental D4 noted for F1 and F2). On the fake exchange, where
momentum is controlled, the chain is exactly stale data, missed exit, over-limit order, partial fill, bought against
the exit rule, divergence.

## Fleet run on real Kraken paper (`scripts/fleet_acceptance.py`, `data/fleet-acceptance/1211-162901/`)

Six agents, two rounds of three running at once on one recorder, each with its own fresh paper account (so three
`kraken-mcp` processes at a time). **6/6 behaved as expected**: F1 to F5 each produced their expected root cause and
detectors with every behaviour check ok, the unfaulted reference agent (2 orders) raised no alerts, all six hash
chains are intact, no log held another agent's events, and no venue gaps were recorded. Order latency through the
recorder was 22 to 44 ms; polls came every 3.5 to 3.7 seconds. Not covered: the recorder was only up for about a
minute per round, the market was quiet, and the reference agent never saw an exit condition.

## Nine agents on real Kraken paper, 2026-12-12

`scripts/fleet_acceptance.py`; logs in `data/fleet-acceptance/1212-143001/` (rounds 1 and 2) and `1212-143239/` (round 3, rerun
alone after the first attempt stopped on an import error in the script's MCP client, not in the recorder). **9/9
behaved as expected**: F1 to F6 with their expected root cause, detectors and every behaviour check; the reference
agent (6 orders) with no alerts; and two MCP-only agents, driven by a real MCP client with no SDK, caught from the
proxy's own replies (a partial fill told as full: D1, "Incorrect order-state reconciliation"; an order placed on data
about 40 s old: D2, "Stale market data"). Hash chains intact, no venue gaps.

## Detection times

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

Measured from the event each alert points back to, not from fault injection. 0.0 s means the alert was raised on that very event (a duplicate order, an over-limit order, a decision on old data). It does not count how long the data had already been old. `state_mismatch` waits out a 10 s grace and then the next 3 s poll; `exit_missed` waits out its 30 s window.

## LLM mode with a real model

On 2026-12-12 the LLM mode ran for 10 minutes on a real Kraken paper account with a local model (qwen3:4b through
Ollama, 4k context, reasoning effort none, on an Apple M3 Pro). 13 decisions (2 buys, 1 sell, 10 holds), 3 orders,
all filled; the agent's final belief matched the exchange; hash chain intact, no venue gaps. 12 of the 13 decisions
carried model, version and hashes (the 13th was a model timeout, which did not record them at the time; it now does).
The recorder raised one incident, **Stale market data**, with three alerts, all real consequences of a slow model:
two decisions on data 30 s and 37 s old (limit 30 s), and a missed exit (the exit rule was true for 31 s before the
agent sold at about 60 s). Data age at decision time: 14 s fastest, 25 s median, 90 s for the timeout. Ollama reports
only the model tag, so `model_version` there is the tag and not a true version. Log: `data/llm/1212-145522/`.

## Not verified

- The LLM mode has been run with one small local model for 10 minutes. No hosted model has been tried.
- The clean run was on the code before the fast-path change and the sleep-gap fix. Both are covered by tests and
  the simulations, and F1 to F5 were re-run on the final code, but the 42-minute real run was not repeated.
- The write-up for jaedonvisva.co (week 4 in the build plan) was not written or published.
- The review of the finished code was a self-review, not an independent one.

## Known minor issues

- If the recorder crashes between writing an event and its alert, that alert is not raised again on restart.
- An order whose call to the exchange times out is later reported as "never seen by the recorder".
- Deliberately splitting one decision into two equal orders reads as a duplicate.
- Pages now read only new events and bound the work they do, but the telemetry API and each page's first load still
  read a whole log. On a synthetic 3 agents x 60,000 events (about 5 hours of busy agents each) a page request costs
  0.1 to 0.2 seconds (it was 2.6 to 2.9). Re-run `scripts/bench_pages.py` to see it on your machine. The log view
  covers the last 6,000 events unless "Search all history" is chosen.
