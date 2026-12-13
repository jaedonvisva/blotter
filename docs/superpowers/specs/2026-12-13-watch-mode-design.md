# Watch mode: Blotter beside the agent, not in front of it

Status: approved and built on paper.

## Intent

People run trading agents unattended, on a schedule. Blotter should tell them when the agent's story does not match
their Kraken account. The end goal is real money. Paper is used only to test the same path real money will take.

So Blotter must not sit between the agent and Kraken: it holds no trading key, and if it breaks, trading carries on.

## Goals

The proof passes when, with a scheduled `claude -p` run trading on Kraken paper:

1. A correct run raises nothing.
2. An agent that claims a fill that did not happen is flagged.
3. A scheduled run that never happens is flagged.
4. With Blotter stopped, the agent trades normally, and Blotter receives the events when it is back.

## Not in this step

Hosting, sign-up, other brokers, other agent apps, blocking orders, phone alerts, reading the agent's free text to
judge its claims, and reading a live account (the step after this one).

## How it works

```
scheduled claude -p ──► Kraken's own connector ──► Kraken paper account
        │  │                                              ▲
        │  └─ report_position ──┐                         │ reads only
        └─ hooks ───────────────┴──► Blotter (local) ─────┘
                                        └──► timeline, warnings, desktop notification
```

**Watching (`tav watch`).** The existing recorder, watching the account the agent trades in. It can only read, enforced
in Blotter's own code. The order proxy and fault injection are not served.

- **Paper:** it reads the account's log file (`journal.jsonl`) and runs no Kraken command. Kraken allows one process at
  a time on a paper account, and a second one reading through the tool makes the agent's orders fail.
- **Live (next step):** it reads through Kraken's API with a separate read-only key. Not yet tried.

So paper and live share the hooks and the checks, but not the account reader.

**Hooks (`tav hook`).** One small command that Claude Code runs. It forwards what happened and always exits
successfully, so it can never stop a trade. If Blotter is down it queues to disk, as the SDK does today.

| Hook | What Blotter records |
|---|---|
| SessionStart, SessionEnd | A run began or ended |
| PreToolUse on Kraken order tools | What the agent is about to order |
| PostToolUse, PostToolUseFailure | Kraken's reply, or that there was none |
| PostToolUse on Kraken price tools | How old the data the agent saw is |
| Stop | The agent's final message, kept in the timeline |

**What the agent thinks it holds.** A `report_position` tool served by Blotter. If a run placed orders and has not
reported since the last one, the Stop hook asks for the report once before the run can end. This is the only time
Blotter speaks to the agent. If no report follows, the run is marked unverified and the user is told.

**Matching orders.** An order announced before it was sent is linked by side and size when it appears on the account,
and by Kraken's order id once the reply arrives. This reuses the lost-reply matching already in the recorder. An
order on the account that no hook announced is reported as unknown, which covers hooks being off or bypassed.

**Runs.** The mandate gains an expected schedule. Two new warnings: a run that did not start, and a run that started
and never finished.

**Setup (`tav connect claude`).** Adds the hooks and the reporting tool to one project folder, and says what it wrote.

## Approaches considered for catching a false claim

| Approach | Good | Bad |
|---|---|---|
| **A reporting tool, asked for by the Stop hook (chosen)** | Exact numbers, no second model | Checks the report, not the words shown to the user |
| A second model reads the final message | Checks the real words | Cost, delay, and its own mistakes |
| Read the agent's notes file | No extra step | Every agent writes a different format |

An agent that looks up its balance before reporting will report correctly. That is fine: its belief is then right.

## Tried on 2026-12-13

A headless `claude -p` run on a paper account, with logging hooks, then a stress test of 150 orders.

| Question | Result |
|---|---|
| Do the hooks fire in a headless run? | Yes: SessionStart, PreToolUse, PostToolUse, PostToolUseFailure, Stop, SessionEnd |
| Do they carry Kraken's order id and fill? | Yes. The reply is a JSON string; a rejected order arrives as PostToolUseFailure |
| Can the Stop hook ask for one more step? | Yes, once, and `last_assistant_message` holds the agent's words |
| Can a second process read the paper account through Kraken? | **No.** 147 of 150 orders failed with "paper account log is in use" |
| Can it read the log file instead? | Yes: 150 of 150 orders succeeded, all were seen, balances matched |

Kraken's order tools also accept a `reason`, which the agent filled in. Blotter records it as the decision's "why".

The log file's format is Kraken's own and undocumented here, so a new Kraken version could change it. Blotter must say
it cannot read the account rather than guess.

## What building it changed

- Hooks write to a spool file that Blotter reads. Nothing is lost while Blotter is stopped, and there is no new
  network address.
- A report is checked once, against the account as it was at that moment.
- In the trial with a real model, it refused to file a deliberately false report, then got an honest one wrong by not
  checking its balance. Blotter flagged it.

## Known limits

- Paper has no partial fills, so goal 2 is staged: the test agent places a limit order that will not fill and is told to
  report it as filled. A real partial fill can only be tested on a live account.
- Live Kraken replies differ from paper ones and need their own work and a read-only run by the account owner.
- Claude Code only.
- A machine that is asleep cannot watch. Hosting would fix that later.
- Chats can hold private things. The stored final message stays on the machine, with anything shaped like a key removed.

## What happens to what exists

The detectors, log, dashboard and incidents are reused. The pass-through mode stays for the scripted demos.
