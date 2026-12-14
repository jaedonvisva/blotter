"""Watch mode sees every coin on the account, and judges it in the currency the limits are written in."""
import asyncio
import json
from datetime import timedelta

import pytest

from trade_agent_view.activity import _decision_title
from trade_agent_view.coins import money, split_pair
from trade_agent_view.config import Mandate, Settings, load_mandate
from trade_agent_view.present import Describer
from trade_agent_view.store import SQLiteStore
from trade_agent_view.venue import ToolResult
from trade_agent_view.watch import live
from trade_agent_view.watch.core import WatchCore
from trade_agent_view.watch.hook import handle
from trade_agent_view.watch.journal import JournalVenue

from .helpers import T0
from .test_watch_live import Kraken

PRICES = {"BTCCAD": 70000.0, "ETHCAD": 2000.0, "BTCUSD": 50000.0, "ETHUSD": 1400.0, "DOGEUSD": 0.05, "USDCAD": 1.4}


class Market:
    """Kraken's public prices. Any pair not listed gets the answer Kraken gives for a pair it does not have."""

    def __init__(self):
        self.prices, self.down = dict(PRICES), False

    async def call(self, tool, args):
        if self.down:
            raise ConnectionError("network is down")
        pair = args["pairs"][0]
        if pair not in self.prices:
            return ToolResult({"error": "api", "message": "EQuery:Unknown asset pair"}, True)
        return ToolResult({pair: {"last_price": self.prices[pair]}})

    async def close(self):
        pass


class Watched:
    def __init__(self, tmp_path, currency="CAD", order=500, total=2000, **settings):
        self.k, self.market = Kraken(), Market()
        self.k.balance = {"CAD": 1000.0}
        self.spool, self.n = tmp_path / "spool.jsonl", 0
        venue = JournalVenue(live.LiveAccount(self.k.run, self.k.clock), self.market)
        mandate = Mandate(agent_id="bot", exit_rules=[], currency=currency, max_order_usd=order, max_exposure_usd=total)
        self.core = WatchCore(SQLiteStore(tmp_path / "e.db"), venue, mandate, Settings(**settings), self.spool,
                              self.k.clock)
        asyncio.run(self.core.start())
        self.sleep(30)

    def sleep(self, seconds):
        for _ in range(int(seconds)):
            self.k.now += timedelta(seconds=1)
            if int((self.k.now - T0).total_seconds()) % 3 == 0:
                asyncio.run(self.core.poll_once())

    def hook(self, event, tool, args, **more):
        self.n += 1
        handle({"hook_event_name": event, "session_id": "s1", "tool_name": f"mcp__kraken__{tool}",
                "tool_use_id": more.pop("use", f"t{self.n}"), "tool_input": args, **more}, self.spool, self.k.now)

    def trade(self, oid, coin="ETH", amount=0.1, price=2000.0, pair=None, side="buy"):
        """What the account shows after a filled order."""
        pair = pair or f"{coin}CAD"
        self.k.order(oid, side, amount, price, status="closed", pair=pair, closed=self.k.now)
        self.k.trades["T" + oid] = {"ordertxid": oid, "pair": pair, "time": str(self.k.now.timestamp()),
                                    "side": side, "price": price, "vol": amount, "fee": 0.0}
        sign = 1 if side == "buy" else -1
        self.k.balance[coin] = round(self.k.balance.get(coin, 0) + sign * amount, 10)

    def buy(self, oid, coin="ETH", amount=0.1, at=2000.0, pair=None, **extra):
        """An agent buying through Kraken's real order tool."""
        pair = pair or f"{coin}CAD"
        args = {"pair": pair, "type": "market", "volume": str(amount), "acknowledged": True, "reason": "up", **extra}
        self.hook("PreToolUse", "kraken_order_buy", args, use=oid)
        self.trade(oid, coin, amount, at, pair)
        self.hook("PostToolUse", "kraken_order_buy", args, use=oid, tool_response=json.dumps(
            {"mode": "live", "status": "submitted", "order_id": oid, "side": "buy", "volume": str(amount)}))

    def report(self, *holdings):
        handle({"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "mcp__blotter__report_position",
                "tool_use_id": "r", "tool_input": {"holdings": [{"coin": c, "amount": a} for c, a in holdings]}},
               self.spool, self.k.now)
        self.sleep(30)

    def alerts(self):
        return {e.payload["reason"]: e.payload["detail"] for e in self.core.events() if e.type == "alert"}

    def snapshot(self):
        return [e for e in self.core.events() if e.type == "position_snapshot"][-1].payload


@pytest.mark.parametrize("pair,expected", [
    ("XXBTZUSD", ("BTC", "USD")), ("XBTCAD", ("BTC", "CAD")), ("BTC/USD", ("BTC", "USD")), ("XETHZCAD", ("ETH", "CAD")),
    ("XETHXXBT", ("ETH", "BTC")), ("SOLCAD", ("SOL", "CAD")), ("XDGUSD", ("DOGE", "USD")), ("XTZUSD", ("XTZ", "USD")),
    ("USDCUSD", ("USDC", "USD")), ("USDTZUSD", ("USDT", "USD")), ("ZUSDZCAD", ("USD", "CAD")),
    ("ethusdc", ("ETH", "USDC")), ("SOLUSD.d", ("SOL", "USD"))])
def test_pair_names_are_read(pair, expected):
    assert split_pair(pair) == expected


def test_money_is_written_in_its_currency():
    assert [money(1200, "USD"), money(1200, "CAD"), money(5.5, "CAD"), money(3, "EUR"), money(9, "SEK")] == \
        ["$1,200", "C$1,200", "C$5.50", "€3", "SEK 9"]


def test_a_coin_the_agent_never_announced_is_flagged_by_name(tmp_path):
    w = Watched(tmp_path)
    w.trade("O1", "ETH", 0.1)
    w.sleep(30)
    assert list(w.alerts()) == ["unknown_order"] and "0.1 ETH" in w.alerts()["unknown_order"]


def test_an_announced_order_in_another_coin_and_a_true_report_are_quiet(tmp_path):
    w = Watched(tmp_path)
    w.buy("O1", "ETH", 0.1)
    w.buy("O2", "BTC", 0.001, 70000, "XBTCAD")
    w.sleep(30)
    w.report(("ETH", 0.1), ("XBT", 0.001))
    assert w.alerts() == {}


def test_a_report_that_leaves_out_a_coin_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.buy("O1", "ETH", 0.1)
    w.sleep(30)
    w.report()
    assert "0 ETH held" in w.alerts()["false_claim"] and "0.1 ETH held" in w.alerts()["false_claim"]


def test_a_report_of_a_coin_that_is_not_there_is_flagged(tmp_path):
    w = Watched(tmp_path)
    w.report(("SOL", 2))
    assert "2 SOL held" in w.alerts()["false_claim"]


def test_crumbs_the_agent_does_not_mention_are_ignored(tmp_path):
    w = Watched(tmp_path)
    w.k.balance["ETH"] = 0.0001  # twenty cents
    w.sleep(30)
    w.report()
    assert w.alerts() == {}


def test_cash_is_not_a_coin(tmp_path):
    w = Watched(tmp_path)
    w.k.balance.update({"USD": 50.0, "EUR": 5.0})
    w.sleep(30)
    w.report(("CAD", 1000))
    assert w.alerts() == {} and w.snapshot()["holdings"] == {}


@pytest.mark.parametrize("amount,flagged", [(0.2, False), (0.3, True)])
def test_the_order_limit_is_in_the_chosen_currency(tmp_path, amount, flagged):
    w = Watched(tmp_path)  # C$500; ETH is C$2,000
    w.buy("O1", "ETH", amount)
    w.sleep(30)
    assert ("order_too_large" in w.alerts()) is flagged
    if flagged:
        assert "C$600" in w.alerts()["order_too_large"]


def test_an_order_quoted_in_another_currency_is_converted(tmp_path):
    w = Watched(tmp_path)
    w.buy("O1", "ETH", 0.3, 1400, "ETHUSD", type="limit", price="1400")  # US$420 is C$588
    w.sleep(30)
    assert "C$588" in w.alerts()["order_too_large"]


def test_an_order_sized_in_money_is_checked(tmp_path):
    w = Watched(tmp_path)
    args = {"pair": "ETHCAD", "type": "market", "spend": "600", "acknowledged": True}
    w.hook("PreToolUse", "kraken_order_buy", args, use="O1")
    w.trade("O1", "ETH", 0.3)
    w.sleep(30)
    assert "C$600" in w.alerts()["order_too_large"] and "unknown_order" not in w.alerts()


def test_the_total_limit_counts_every_coin(tmp_path):
    w = Watched(tmp_path)
    w.k.balance.update({"ETH": 0.6, "BTC": 0.012})  # C$1,200 + C$840
    w.sleep(30)
    assert "C$2,040" in w.alerts()["exposure_over_cap"]


def test_a_coin_with_no_price_in_that_currency_goes_through_dollars(tmp_path):
    w = Watched(tmp_path)
    w.k.balance["XXDG"] = 1000.0  # Kraken's old name for DOGE; only priced in US dollars here
    w.sleep(30)
    assert w.snapshot()["holdings"] == {"DOGE": 1000.0} and w.snapshot()["value"] == pytest.approx(70)


def test_an_order_that_cannot_be_priced_is_said_so(tmp_path):
    w = Watched(tmp_path)
    w.buy("O1", "NOPE", 5, 1.0)
    w.sleep(30)
    assert "NOPE" in w.alerts()["order_unpriced"] and w.snapshot()["unpriced"] == ["NOPE"]


def test_losing_the_price_feed_is_a_gap_not_a_zero(tmp_path):
    w = Watched(tmp_path)
    w.market.down = True
    w.k.balance["ETH"] = 1.0
    w.sleep(60)
    assert [e.type for e in w.core.events()][-1] == "venue_gap"


def test_the_same_size_in_two_coins_is_not_a_repeat(tmp_path):
    w = Watched(tmp_path)
    args = {"pair": "BTCCAD", "type": "market", "volume": "0.001", "acknowledged": True}
    w.hook("PreToolUse", "kraken_order_buy", args, use="O1")
    w.hook("PostToolUseFailure", "kraken_order_buy", args, use="O1", error="timed out")
    w.trade("OTHER", "ETH", 0.001)  # not the agent's lost BTC order
    w.sleep(30)
    assert "unknown_order" in w.alerts()


def test_the_account_is_wound_back_through_a_coin_for_coin_trade(tmp_path):
    k = Kraken()
    k.balance = {"ETH": 1.0, "BTC": 0.0}
    before = k.now
    k.now += timedelta(seconds=10)
    k.trades["T1"] = {"ordertxid": "O1", "pair": "XETHXXBT", "time": str(k.now.timestamp()), "side": "buy",
                      "price": 0.03, "vol": 1.0, "fee": 0.0}
    account = live.LiveAccount(k.run, k.clock)
    account.refresh()
    held = {coin: float(v["total"]) for coin, v in account.state(before)["balances"].items()}
    assert held == {"ETH": 0.0, "BTC": pytest.approx(0.03)}


def test_limits_and_currency_are_read_from_the_file(tmp_path):
    (tmp_path / "m.yaml").write_text("agent_id: a\nlimits:\n  currency: cad\n  max_order: 25\n  max_exposure: 80\n")
    m = load_mandate(tmp_path / "m.yaml")
    assert (m.currency, m.max_order_usd, m.max_exposure_usd) == ("CAD", 25, 80)
    (tmp_path / "old.yaml").write_text("agent_id: a\nlimits:\n  max_order_usd: 7\n")
    old = load_mandate(tmp_path / "old.yaml")
    assert (old.currency, old.max_order_usd) == ("USD", 7)


# -- setting it up -----------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch):
    from trade_agent_view import cli

    path = tmp_path / "bot"
    path.mkdir()
    monkeypatch.setenv("TAV_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "find_binary", lambda name: f"/somewhere/{name}")
    return path


def mandate_of(project):
    from trade_agent_view.watch import connect as setup

    return setup.load(project, setup.default_home()).dir / "mandate.yaml"


def test_connect_writes_the_currency_you_choose(project):
    from trade_agent_view import cli

    assert cli.main(["connect", str(project), "--live", "--currency", "cad"]) == 0
    m = load_mandate(mandate_of(project))
    assert (m.currency, m.max_order_usd, m.max_exposure_usd) == ("CAD", 500, 2000)


def test_exit_rules_are_refused_rather_than_ignored(project):
    from trade_agent_view import cli

    cli.main(["connect", str(project), "--live"])
    text = mandate_of(project).read_text().replace(
        "exit_rules: []", 'exit_rules: [{name: a, signal: momentum_5m, condition: "< 0", action: flat}]')
    mandate_of(project).write_text(text)
    with pytest.raises(SystemExit, match="exit rules"):
        cli.build_watch(str(project))


def test_the_older_bitcoin_only_mode_refuses_another_currency(tmp_path):
    from trade_agent_view import cli

    (tmp_path / "m.yaml").write_text("agent_id: a\nlimits:\n  currency: CAD\n")
    args = cli.parser().parse_args(["serve", "--venue", "fake", "--mandate", str(tmp_path / "m.yaml"),
                                    "--db", str(tmp_path / "e.db")])
    with pytest.raises(SystemExit, match="only in USD"):
        cli.build_cores(args)


def test_a_dollar_limit_applies_to_an_order_priced_in_canadian_dollars(tmp_path):
    w = Watched(tmp_path, currency="USD", order=400)
    del w.market.prices["ETHUSD"]  # so the coin is priced through the Canadian pair, the other way round
    w.buy("O1", "ETH", 0.3, type="limit", price="2000")  # C$600 is about US$429
    w.sleep(30)
    assert "$429" in w.alerts()["order_too_large"]


def test_the_pages_name_the_coin_and_the_currency(tmp_path):
    from fastapi.testclient import TestClient

    from trade_agent_view.server import create_app

    w = Watched(tmp_path)
    w.buy("O1", "ETH", 0.3)
    w.sleep(30)
    w.report()
    client = TestClient(create_app(w.core, watch=True), base_url="http://127.0.0.1")
    incident = w.core.incidents()[-1].id
    pages = [client.get(u) for u in ("/", "/agents/bot", "/agents/bot/raw", f"/agents/bot/incidents/{incident}")]
    assert [p.status_code for p in pages] == [200] * 4
    everything = "".join(p.text for p in pages)
    assert "C$600" in everything and "0.3 ETH" in everything and "every coin" in pages[1].text


@pytest.mark.parametrize("again", [["--currency", "cad"], ["--currency", "cad", "--every-minutes", "30"]])
def test_reconnecting_changes_the_currency_and_nothing_you_did_not_ask_for(project, again):
    from trade_agent_view import cli

    cli.main(["connect", str(project), "--live"])
    mandate_of(project).write_text("agent_id: bot\nlimits:\n  max_order: 7\nexit_rules: []\n")
    cli.main(["connect", str(project), "--live", *again])
    assert load_mandate(mandate_of(project)).currency == "CAD"
    cli.main(["connect", str(project), "--live"])
    assert load_mandate(mandate_of(project)).currency == "CAD"


def test_a_new_schedule_keeps_the_currency(project):
    from trade_agent_view import cli

    cli.main(["connect", str(project), "--live", "--currency", "EUR"])
    cli.main(["connect", str(project), "--live", "--every-minutes", "30"])
    assert load_mandate(mandate_of(project)).currency == "EUR"


def test_a_decision_is_described_with_the_coin_it_was_about(tmp_path):
    w = Watched(tmp_path)
    w.buy("O1", "ETH", 0.5, reason="trend is up")
    w.sleep(12)

    events = w.core.events()
    decision = next(e for e in events if e.type == "decision")
    for said in (Describer(events).text(decision), _decision_title(decision, Describer(events))):
        assert "ETH" in said and "BTC" not in said and "$0" not in said
