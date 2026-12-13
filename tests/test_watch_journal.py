"""Reading a paper account from its own log file, without running any Kraken command."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest

from trade_agent_view.venue import FakeVenue
from trade_agent_view.watch.journal import JournalVenue, PaperJournal, UnreadableAccount

FIXTURE = Path(__file__).parent / "fixtures" / "paper_journal.jsonl"


def state(path=FIXTURE, at=None):
    journal = PaperJournal(path)
    journal.refresh()
    return journal.state(at)


def test_reads_orders_fills_cancels_and_balances():
    s = state()
    assert s["open_orders"] == []
    assert [t["order_id"] for t in s["trades"]] == ["PAPER-00003"]
    assert s["trades"][0]["volume"] == 0.001 and s["trades"][0]["price"] == 47734.6
    assert [c["id"] for c in s["cancelled"]] == ["PAPER-00001", "PAPER-00002"]
    assert float(s["balances"]["BTC"]["total"]) == 0.001


def test_state_at_an_earlier_time_shows_the_order_still_waiting():
    s = state(at=datetime(2026, 12, 13, 17, 22, 25, tzinfo=timezone.utc))
    assert [o["order_id"] for o in s["open_orders"]] == ["PAPER-00003"]
    assert s["trades"] == [] and float(s["balances"]["BTC"]["total"]) == 0


def test_a_half_written_last_line_is_left_for_next_time(tmp_path):
    path = tmp_path / "j.jsonl"
    path.write_text(FIXTURE.read_text() + '{"v":2,"ts":"2026-12-')
    assert [t["order_id"] for t in state(path)["trades"]] == ["PAPER-00003"]


@pytest.mark.parametrize("line", [
    '{"v":2,"ts":"2026-12-13T17:30:00Z","event":"account_reset"}',
    '{"v":3,"ts":"2026-12-13T17:30:00Z","event":"command","balances":{}}',
    "not json at all",
])
def test_anything_it_does_not_understand_is_an_error_not_a_guess(tmp_path, line):
    path = tmp_path / "j.jsonl"
    path.write_text(FIXTURE.read_text() + line + "\n")
    with pytest.raises(UnreadableAccount):
        state(path)


def test_a_missing_file_is_an_error(tmp_path):
    with pytest.raises(UnreadableAccount):
        state(tmp_path / "nothing.jsonl")


def test_the_venue_refuses_to_trade(tmp_path):
    market = FakeVenue(clock=lambda: datetime.now(timezone.utc))
    venue = JournalVenue(PaperJournal(FIXTURE), market)
    for tool in ("kraken_paper_buy", "kraken_paper_cancel_all", "kraken_paper_reset"):
        result = asyncio.run(venue.call(tool, {"pair": "BTCUSD", "volume": "1"}))
        assert result.is_error
    assert market.calls == []
    orders = asyncio.run(venue.call("kraken_paper_orders", {}))
    assert orders.data["open_orders"] == [] and market.calls == []
    asyncio.run(venue.call("kraken_ticker", {"pairs": ["BTCUSD"]}))
    assert market.calls[0][0] == "kraken_ticker"


def test_a_log_that_was_reset_or_replaced_is_an_error(tmp_path):
    path = tmp_path / "j.jsonl"
    path.write_text(FIXTURE.read_text())
    journal = PaperJournal(path)
    journal.refresh()
    path.write_text(FIXTURE.read_text().splitlines()[0] + "\n")  # shorter: what we hold is no longer the account
    with pytest.raises(UnreadableAccount):
        journal.refresh()
    with pytest.raises(UnreadableAccount):
        journal.state()
