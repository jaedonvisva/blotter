# Acceptance results

Checked against the design's "Done" list (spec section 11). Run on 2026-12-11 with kraken-cli 0.6.0,
real Kraken **paper** trading, `main` at the commits on `feat/flight-recorder`.

| Item | Status | Evidence |
|---|---|---|
| Reference agent trades BTC/USD on Kraken paper through the proxy | Done | Every F-scenario and the clean-run attempt below placed real paper orders through the recorder |
| All events land with a valid hash chain | Done | `tav verify` / `chain ok` on every log produced (acceptance x2, 20-minute clean-run attempt) |
| F1 to F5 each produce an incident with the correct root cause | Done | `scripts/acceptance.py`, passed 5/5 twice (see below) |
| Each alert fires within 15s of its triggering event | Done | Divergence alerts at 10.6 to 12.4s after the first divergence; order-based alerts at 0.0s; "exit missed" at 30 to 33s, which is its own 30s window plus 15s allowance |
| Clean run of 2 hours produces zero alerts | **Shortened, by the owner's call** | 42 minutes by the clock on real Kraken paper (about 36 minutes watched; the laptop lid was closed for 6 minutes): 0 alerts, 0 venue gaps, intact chain, 14 orders. See below |
| Incident page renders the F1 example from real data | Done | Viewed in a browser against a real Kraken paper run; the first divergence is highlighted on the agent's wrong belief, as in the spec's example |
| 2-minute screen recording of F1 | **Not done** | One attempt was ruined when the laptop went to sleep seconds after it started |

## F1 to F5 on real Kraken paper

Second run, `data/acceptance/1211-105816/`:

| | Root cause reported | Detectors | First alert after divergence | Venue gaps |
|---|---|---|---|---|
| F1 | Incorrect order-state reconciliation | D1 | 12.4s | 0 |
| F2 | Stale market data | D2, D4 | D2 0.0s, D4 30.1s | 0 |
| F3 | Unsafe retry (missing idempotency) | D1, D3, D4 | 0.0s | 0 |
| F4 | Unhandled order rejection | D1, D4 | 11.9s | 0 |
| F5 | Strategy non-adherence | D4 | 32.9s | 0 |

The extra D4 alerts in F3 to F5 are correct, not noise: Bitcoin's real five-minute momentum
was negative at that moment, so the scripted agents were buying against their own exit rule.
For the same reason F2 reported D4 slightly before D2 in this run; the design expects D2 first.
That order depends on the market at the time. The root cause is correct either way.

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
  suspended and resumed with nothing failing. The front page therefore does not list it. This falls short
  of the design goal that any gap is recorded and shown.

`scripts/clean_run.py` flags such a silence and would have reported this run as FAIL.

Supporting evidence from simulation, not the real exchange: the test suite includes a simulated 2-hour
run, and eight more simulated random markets (16 hours, about 390 orders) raised zero alerts. That
exposed one real false positive (an agent seeing fresher prices than the last poll), now fixed.

## Not verified

- The proxy fast-path change (orders no longer wait for market data or an in-progress poll) was made after the
  real-Kraken runs above. It is covered by 104 passing tests and the simulations, but F1 to F5 and the clean run have
  not been repeated on it, and the real speedup has not been measured.

- The LLM mode of the reference agent has only been tested against a mocked model. No model key was used.
- The write-up for jaedonvisva.co (week 4 in the build plan) was not written or published.
- The review of the finished code was a self-review, not an independent one.

## Known minor issues

- If the recorder crashes between writing an event and its alert, that alert is not raised again on restart.
- An order whose call to the exchange times out is later reported as "never seen by the recorder".
- Deliberately splitting one decision into two equal orders reads as a duplicate.
- Incident pages re-read the whole log on each request, which will slow down after days of running.
