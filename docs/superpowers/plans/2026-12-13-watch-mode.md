# Watch mode build plan

Spec: `docs/superpowers/specs/2026-12-13-watch-mode-design.md`. Paper only. Tests first for each part.

| # | Part | File |
|---|---|---|
| 1 | Read a paper account from its log file, read-only, including its state at a past time | `trade_agent_view/watch/journal.py` |
| 2 | Hook: append what happened to a spool file, redact, always succeed, ask once for a report | `watch/hook.py` |
| 3 | Turn spool lines into log events; watching core | `watch/core.py` |
| 4 | New warnings: `false_claim`, `unreported_run`, `run_missed`, `run_unfinished` | `detectors.py`, `config.py` |
| 5 | Reporting tool, desktop notification | `watch/report_tool.py`, `watch/notify.py` |
| 6 | `tav connect`, `tav watch` (dashboard without the order proxy) | `watch/connect.py`, `cli.py`, `server.py` |
| 7 | The four proofs, with a real headless agent | `scripts/watch_acceptance.py` |

Changes from the spec, found while planning:

- Hooks write to a spool file and Blotter reads it, instead of posting to Blotter. Nothing can be lost while Blotter
  is stopped, and there is no new network address.
- A report is checked against the account as it was at that moment, once. A resting order that fills after the run
  must not turn a true report into a warning.
- Warnings that assume an agent running non-stop (quiet agent) are off in watch mode. Missed runs replace them.
