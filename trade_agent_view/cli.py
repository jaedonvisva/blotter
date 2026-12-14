"""`tav` command line."""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from .config import Settings, load_mandate, load_settings
from .events import utcnow
from .store import SQLiteStore
from .telemetry import summarize

DEFAULT_URL = "http://127.0.0.1:8787"
PAPER_CAPITAL = "100000"
PAPER_FEE = "0.0026"


def find_binary(name: str) -> str:
    candidates = [Path(os.environ["TAV_KRAKEN_DIR"]) / name] if os.environ.get("TAV_KRAKEN_DIR") else []
    candidates.append(Path.cwd() / ".tools" / name)
    for c in candidates:
        if c.exists():
            return str(c)
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"{name} not found. Install kraken-cli (see README) or set TAV_KRAKEN_DIR.")
    return found


def ensure_workspace(name: str, capital: str = PAPER_CAPITAL, fee: str = PAPER_FEE):
    """Create the paper account on first use. It is paper-only: no credentials involved."""
    kraken = find_binary("kraken")
    env = {**os.environ, "KRAKEN_NO_ATTRIBUTION": "true", "KRAKEN_NO_UPDATE_CHECK": "true"}
    if subprocess.run([kraken, "workspace", "show", name, "-o", "json"], env=env, capture_output=True).returncode:
        made = subprocess.run([kraken, "paper", "init", name, "--capital", capital, "--fee-rate", fee,
                               "-o", "json"], env=env, capture_output=True, text=True)
        if made.returncode:
            raise SystemExit(f"could not create paper workspace {name!r}: {made.stderr or made.stdout}")
    shown = subprocess.run([kraken, "workspace", "show", name, "-o", "json"], env=env, capture_output=True, text=True)
    if '"live"' in shown.stdout:
        raise SystemExit(f"workspace {name!r} is a LIVE workspace; this tool is paper only")


def _venue(kind: str, workspace: str):
    from .venue import FakeVenue, KrakenVenue

    if kind == "fake":
        return FakeVenue(clock=utcnow)
    ensure_workspace(workspace)
    return KrakenVenue(find_binary("kraken-mcp"), workspace)


def build_cores(args):
    """One core per agent: its own paper account, mandate and hash-chained log."""
    from .core import RecorderCore
    from .fleet import load_fleet

    def only_usd(mandate):
        if mandate.currency != "USD":
            raise SystemExit("`tav serve` judges limits only in USD; other currencies need `tav watch`")
        return mandate

    if getattr(args, "fleet", None):
        data_dir = Path(args.data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        return [RecorderCore(SQLiteStore(data_dir / f"{s.id}.db"), _venue(args.venue, s.workspace), only_usd(s.mandate),
                             s.settings) for s in load_fleet(args.fleet)]
    if not Path(args.mandate).exists():
        raise SystemExit(f"no mandate file at {args.mandate}; pass --mandate (see examples/mandate.yaml)")
    return [RecorderCore(SQLiteStore(args.db), _venue(args.venue, args.workspace), only_usd(load_mandate(args.mandate)),
                         load_settings(args.mandate))]


def serve(args) -> int:
    import uvicorn

    from .server import create_app

    cores = build_cores(args)
    app = create_app(cores, allow_faults=args.allow_faults)
    print(f"Recorder:  http://127.0.0.1:{args.port}")
    for c in cores:
        path = "/mcp" if len(cores) == 1 else f"/mcp/{c.mandate.agent_id}"
        print(f"MCP proxy for {c.mandate.agent_id}: http://127.0.0.1:{args.port}{path}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def connect(args) -> int:
    from .watch import connect as setup

    if not args.live:
        ensure_workspace(args.workspace, args.paper_capital, args.paper_fee)
    written = setup.connect(Path(args.project), args.workspace, setup.default_home(), args.every_minutes,
                            live=args.live, currency=args.currency)
    print("Wrote:\n  " + "\n  ".join(str(p) for p in written))
    print("The project also needs Kraken's own connector. If it has none yet:")
    account = "market" if args.live else f"market,paper --workspace {args.workspace}"
    print(f"  claude mcp add --scope project kraken -- {find_binary('kraken-mcp')} -s {account}")
    if args.live:
        print("Blotter reads your real account with Kraken's tool. Create a read-only API key (Query Funds, Query "
              "Open Orders & Trades, Query Closed Orders & Trades) and save it yourself:")
        print(f"  {find_binary('kraken')} auth set --api-key <your key>")
        print("That connector gives the agent prices only. To let it place real orders, use -s market,account,trade and a "
              "key that can also create and cancel orders, never withdraw. Watching real accounts is new: keep Claude "
              "Code asking before each order.")
    print(f"Set your limits in {written[-1]}, then: tav watch {args.project}")
    return 0


def build_watch(project: str, notify=None):
    from .venue import KrakenVenue
    from .watch import connect as setup
    from .watch.core import WatchCore
    from .watch.journal import JournalVenue, PaperJournal, journal_path
    from .watch.live import LiveAccount, kraken_reader
    from .watch.notify import notifier

    found = setup.load(Path(project), setup.default_home())
    settings = load_settings(found.dir / "mandate.yaml")
    # Market data only, and no account: this process must never hold the paper account the agent trades in.
    market = KrakenVenue(find_binary("kraken-mcp"), None, services="market")
    if found.live:
        account = LiveAccount(kraken_reader(find_binary("kraken")), utcnow, every=settings.account_read_s,
                              days=settings.history_days, pages=settings.history_pages)
    else:
        root = Path(settings.kraken_data_dir).expanduser() if settings.kraken_data_dir else None
        account = PaperJournal(journal_path(found.workspace, root))
    mandate = load_mandate(found.dir / "mandate.yaml")
    if mandate.exit_rules:
        raise SystemExit("exit rules work only with `tav serve` (Bitcoin only); remove them from "
                         f"{found.dir / 'mandate.yaml'}")
    venue = JournalVenue(account, market)
    return WatchCore(SQLiteStore(found.dir / "events.db"), venue, mandate,
                     settings, found.dir / "spool.jsonl",
                     notify=notify or notifier(settings.notify_command))


def watch(args) -> int:
    import uvicorn

    from .server import create_app

    core = build_watch(args.project)
    port = args.port or core.settings.port
    app = create_app(core, watch=True)
    print(f"Watching {Path(args.project).resolve()} (read-only): http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


def _post_fault(url: str, scenario: str | None, agent_id: str | None = None):
    response = httpx.post(f"{url}/api/fault", json={"scenario": scenario, "agent_id": agent_id}, timeout=30)
    if response.status_code == 403:
        raise SystemExit(response.json()["detail"])
    response.raise_for_status()


def fault(args) -> int:
    scenario = None if args.scenario == "clear" else args.scenario
    _post_fault(args.url, scenario, args.agent_id)
    print("faults cleared" if scenario is None else f"{scenario} active")
    return 0


def scenario(args) -> int:
    from .agent.scripted import run_scenario
    from .sdk import Recorder

    rec = Recorder(args.agent_id, url=args.url)
    print(f"running {args.scenario} (about a minute)...")
    try:
        _post_fault(args.url, None, args.agent_id)  # fails here, before any order, if faults are off
        run_scenario(rec, args.scenario, time.sleep, lambda s: _post_fault(args.url, s, args.agent_id))
    finally:
        with contextlib.suppress(SystemExit):
            _post_fault(args.url, None, args.agent_id)
    print(f"done. Open {args.url} to see the incident.")
    return 0


def agent(args) -> int:
    from .agent.llm import llm_decide
    from .agent.momentum import MomentumAgent, rule_decide
    from .sdk import Recorder, RecorderUnavailable

    decide = rule_decide
    if args.llm:
        base, model = os.environ.get("TAV_LLM_BASE_URL"), os.environ.get("TAV_LLM_MODEL")
        if not base or not model:
            print("set TAV_LLM_BASE_URL and TAV_LLM_MODEL (and TAV_LLM_API_KEY if needed)", file=sys.stderr)
            return 2
        decide = llm_decide(base, model, os.environ.get("TAV_LLM_API_KEY", ""),
                            timeout=float(os.environ.get("TAV_LLM_TIMEOUT", 25)),
                            reasoning_effort=os.environ.get("TAV_LLM_REASONING_EFFORT") or None)
    bot = MomentumAgent(Recorder(args.agent_id, url=args.url), decide)
    end = time.monotonic() + args.duration if args.duration else None
    while end is None or time.monotonic() < end:
        try:
            d = bot.step()
            print(f"{utcnow():%H:%M:%S} {d.action:4} {d.why}", flush=True)
        except (RecorderUnavailable, ConnectionError, KeyError) as exc:
            print(f"{utcnow():%H:%M:%S} skipped: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)
    return 0


def verify(args) -> int:
    if not Path(args.db).exists():
        print(f"no log at {args.db}", file=sys.stderr)
        return 2
    store = SQLiteStore(args.db)
    ok, bad = store.verify()
    print(f"hash chain intact ({len(store.read())} events)" if ok else f"hash chain broken at event {bad}")
    return 0 if ok else 1


def telemetry(args) -> int:
    if not Path(args.db).exists():
        print(f"no log at {args.db}", file=sys.stderr)
        return 2
    print(json.dumps(summarize(SQLiteStore(args.db).read()), indent=2))
    return 0


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tav", description="Blotter: the verification layer for your trading agent (trades on paper only)")
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the recorder, proxy and web pages")
    s.add_argument("--mandate", default="examples/mandate.yaml")
    s.add_argument("--db", default="data/events.db")
    s.add_argument("--workspace", default="tav", help="Kraken paper workspace")
    s.add_argument("--venue", choices=["kraken", "fake"], default="kraken", help="fake needs no network")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--allow-faults", action="store_true", help="let scenarios break things on purpose (demos only)")
    s.add_argument("--fleet", help="watch several agents: a fleet file (see examples/fleet.yaml)")
    s.add_argument("--data-dir", default="data/fleet", help="where each agent's log goes with --fleet")
    s.set_defaults(run=serve)

    k = sub.add_parser("connect", help="set a Claude Code project up to be watched")
    k.add_argument("project")
    which = k.add_mutually_exclusive_group(required=True)
    which.add_argument("--workspace", help="the Kraken paper account the agent trades in")
    which.add_argument("--live", action="store_true", help="watch your real Kraken account (read-only)")
    k.add_argument("--every-minutes", type=float, help="warn when a scheduled run does not start")
    k.add_argument("--currency", help="what your limits are in, such as CAD or EUR (USD unless you say)")
    k.add_argument("--paper-capital", default=PAPER_CAPITAL, help="starting money, if the paper account is new")
    k.add_argument("--paper-fee", default=PAPER_FEE, help="fee rate, if the paper account is new")
    k.set_defaults(run=connect)

    w = sub.add_parser("watch", help="watch a connected project without sitting in front of its agent")
    w.add_argument("project")
    w.add_argument("--port", type=int, help="default: the port in the project's settings file")
    w.set_defaults(run=watch)

    f = sub.add_parser("fault", help="turn a fault on (F1-F6) or clear")
    f.add_argument("scenario", choices=["F1", "F2", "F3", "F4", "F5", "F6", "clear"])
    f.add_argument("--url", default=DEFAULT_URL)
    f.add_argument("--agent-id", default=None, help="needed when several agents are watched")
    f.set_defaults(run=fault)

    c = sub.add_parser("scenario", help="run a scripted failure end to end")
    c.add_argument("scenario", choices=["F1", "F2", "F3", "F4", "F5", "F6"])
    c.add_argument("--url", default=DEFAULT_URL)
    c.add_argument("--agent-id", default="btc-momentum-01")
    c.set_defaults(run=scenario)

    a = sub.add_parser("agent", help="run the reference agent")
    a.add_argument("--llm", action="store_true", help="decide with a model instead of fixed rules")
    a.add_argument("--interval", type=float, default=5)
    a.add_argument("--duration", type=float, help="seconds; default runs until stopped")
    a.add_argument("--url", default=DEFAULT_URL)
    a.add_argument("--agent-id", default="btc-momentum-01")
    a.set_defaults(run=agent)

    v = sub.add_parser("verify", help="check the event log has not been altered")
    v.add_argument("--db", default="data/events.db")
    v.set_defaults(run=verify)

    t = sub.add_parser("telemetry", help="print the numbers for a saved log")
    t.add_argument("--db", default="data/events.db")
    t.set_defaults(run=telemetry)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    try:
        return args.run(args)
    except httpx.HTTPError as exc:
        print(f"cannot reach the recorder at {getattr(args, 'url', DEFAULT_URL)} (is it running?): {exc}",
              file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
