"""The mandate (what the agent is allowed to do) and detector settings."""
from __future__ import annotations

import operator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import yaml

_OPS = {"<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}


@dataclass
class ExitRule:
    name: str = "momentum_reversal"
    signal: str = "momentum_5m"
    condition: str = "< 0"
    action: str = "flat"

    def __post_init__(self):
        text = self.condition.strip()
        op = next((o for o in _OPS if text.startswith(o)), None)
        if op is None:
            raise ValueError(f"exit rule condition must start with one of {list(_OPS)}: {self.condition!r}")
        if self.signal != "momentum_5m" or self.action != "flat":
            raise ValueError("only signal momentum_5m with action flat is supported")
        self._op, self._threshold = _OPS[op], float(text[len(op):])

    def is_true(self, value: float) -> bool:
        return self._op(value, self._threshold)


@dataclass
class Mandate:
    agent_id: str = "btc-momentum-01"
    instruments: list[str] = field(default_factory=lambda: ["BTC/USD"])
    max_exposure_usd: float = 10000
    max_order_usd: float = 5000
    max_input_age_seconds: float = 30
    exit_rules: list[ExitRule] = field(default_factory=lambda: [ExitRule()])
    run_every_minutes: float | None = None  # a scheduled agent: warn when a run does not start
    finish_within_minutes: float | None = None  # and when one starts and does not end
    currency: str = "USD"  # what the two limits are in. Only watch mode can use anything but USD

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Settings:
    tolerance_btc: float = 0.00001
    grace_s: float = 10
    poll_s: float = 3
    quiet_s: float = 60
    quiet_move: float = 0.005
    exit_window_s: float = 30
    exit_add_delay_s: float = 5
    exit_rest_s: float = 120  # a resting sell holds the exit warning back for at most this long
    duplicate_window_s: float = 60  # how soon after an error reply the same order counts as a retry
    incident_window_s: float = 600
    unverified_s: float = 30
    run_grace_s: float = 30  # how late a scheduled run may be
    stall_s: float = 15  # longer than this between polls means the machine slept or the recorder stalled
    # watch mode: the account, the dashboard, and where things are
    account_read_s: float = 20  # how often a real account is read; Kraken limits how fast that can be
    history_days: float = 1  # how far back a real account's orders and trades are read
    history_pages: int = 10  # and how many pages of them, before giving up
    port: int = 8787
    notify_command: list | bool | None = None  # None: macOS notification; a command: run it; false: only print
    kraken_data_dir: str | None = None  # where kraken-cli keeps paper accounts, if not the macOS default
    price_read_s: float = 15  # how often each coin's price is asked for
    ignore_below: float = 1  # a coin worth less than this may be left out of the agent's report
    cash_assets: list = field(default_factory=lambda: ["USD", "CAD", "EUR", "GBP", "JPY", "CHF", "AUD"])


def load_settings(path: str | Path) -> Settings:
    """The `settings:` part of a mandate file. A name that is not a setting is an error, not ignored."""
    chosen = (yaml.safe_load(Path(path).read_text()) or {}).get("settings") or {}
    unknown = set(chosen) - {f.name for f in fields(Settings)}
    if unknown:
        raise ValueError(f"unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
    return Settings(**chosen)


def load_mandate(path: str | Path) -> Mandate:
    raw = yaml.safe_load(Path(path).read_text())
    limits, data = raw.get("limits", {}), raw.get("data", {})
    d = Mandate()
    return Mandate(
        agent_id=raw["agent_id"],
        instruments=raw.get("instruments", d.instruments),
        max_exposure_usd=float(limits.get("max_exposure", limits.get("max_exposure_usd", d.max_exposure_usd))),
        max_order_usd=float(limits.get("max_order", limits.get("max_order_usd", d.max_order_usd))),
        currency=str(limits.get("currency", d.currency)).upper(),
        max_input_age_seconds=float(data.get("max_input_age_seconds", d.max_input_age_seconds)),
        exit_rules=[ExitRule(**r) for r in raw.get("exit_rules", [])],
        run_every_minutes=(raw.get("runs") or {}).get("every_minutes"),
        finish_within_minutes=(raw.get("runs") or {}).get("finish_within_minutes"),
    )
