# Acceptance results

Checked against the design's "Done" list (spec section 11). Run on 2026-12-11 with kraken-cli 0.6.0,
real Kraken **paper** trading, `main` at the commits on `feat/flight-recorder`.

| Item | Status | Evidence |
|---|---|---|
| Reference agent trades BTC/USD on Kraken paper through the proxy | Done | Every F-scenario and the clean-run attempt below placed real paper orders through the recorder |
| All events land with a valid hash chain | Done | `tav verify` / `chain ok` on every log produced (acceptance x2, 20-minute clean-run attempt) |
| F1 to F5 each produce an incident with the correct root cause | Done | `scripts/acceptance.py`, passed 5/5 twice (see below) |
| Each alert fires within 15s of its triggering event | Done | Divergence alerts at 10.6 to 12.4s after the first divergence; order-based alerts at 0.0s; "exit missed" at 30 to 33s, which is its own 30s window plus 15s allowance |
| Clean run of 2 hours produces zero alerts | **Not done** | See below |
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

## Clean run (F0): not yet a valid 2 hours

An attempt on real Kraken paper (`data/f0/1211-110221/`, uncommitted) recorded
**0 alerts, 1 venue gap, intact hash chain**. But the laptop slept twice (about 85 minutes in
total), so only about 20 to 25 minutes were continuous. This is not evidence for the 2-hour
requirement. `scripts/clean_run.py` now fails if the log shows a silence over 30 seconds, so a
sleeping machine can no longer produce a false pass.

Supporting evidence, which is simulation and not the real exchange: the test suite includes a
simulated 2-hour run, and eight more simulated random markets (16 hours, about 390 orders) raised
zero alerts. That run exposed one real false positive (an agent seeing fresher prices than the
last poll), which is fixed.

**To finish:** keep the machine plugged in and awake, then run
`.venv/bin/python -u scripts/clean_run.py 7200`. It exits 0 only on a clean, continuous 2 hours.

## Not verified

- The LLM mode of the reference agent has only been tested against a mocked model. No model key was used.
- The write-up for jaedonvisva.co (week 4 in the build plan) was not written or published.
- The review of the finished code was a self-review, not an independent one.

## Known minor issues

- If the recorder crashes between writing an event and its alert, that alert is not raised again on restart.
- An order whose call to the exchange times out is later reported as "never seen by the recorder".
- Deliberately splitting one decision into two equal orders reads as a duplicate.
- Incident pages re-read the whole log on each request, which will slow down after days of running.
