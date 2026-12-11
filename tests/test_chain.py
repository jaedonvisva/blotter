"""An incident shows the failures in the order they happened, so one that led to another can be seen."""
from trade_agent_view.chain import build_chain

from .test_scenarios import run
from .test_web import play, text, web
from .world import World


def chain_for(tmp_path, scenario):
    w, incidents = run(tmp_path, scenario)
    return build_chain(incidents[0], w.events())


def labels(chain):
    return [s["stage"] for s in chain]


def test_f6_chain_reads_stale_data_missed_exit_oversized_buy_partial_fill_divergence(tmp_path):
    chain = chain_for(tmp_path, "F6")
    got = labels(chain)
    assert got[:3] == ["Stale data", "Missed exit", "Over-limit order"], got
    assert got.index("Partial fill") > got.index("Over-limit order") and got[-1] == "Divergence", got
    assert len(got) == len(set(got))  # each stage once
    assert all(s["detail"] and s["time"] and s["offset"].startswith("+") or s["offset"] == "start" for s in chain)
    assert chain[0]["offset"] == "start" and chain[1]["offset"].startswith("+")
    partial = next(s for s in chain if s["stage"] == "Partial fill")
    assert "60% filled" in partial["detail"]


def test_f1_chain_is_partial_fill_then_divergence_and_a_single_failure_has_no_chain(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert labels(chain_for(tmp_path / "a", "F1"))[:2] == ["Partial fill", "Divergence"]
    assert chain_for(tmp_path / "b", "F5") == []


def test_incident_page_draws_the_chain_with_arrows_between_stages(tmp_path):
    w = World(tmp_path / "a.db", agent_id="alpha")
    with web(w) as c:
        play(c, w, tmp_path, "F6")
        incident = w.core.incidents()[0]
        html = c.get(f"/agents/alpha/incidents/{incident.id}").text
    page = text(html)
    assert 'data-region="chain"' in html and "Chain of failures" in page
    order = [page.index(x) for x in ("Stale data", "Missed exit", "Over-limit order", "Partial fill", "Divergence")]
    assert order == sorted(order)


def test_single_failure_incident_page_has_no_chain_section(tmp_path):
    w = World(tmp_path / "a.db", agent_id="alpha")
    with web(w) as c:
        play(c, w, tmp_path, "F5")
        html = c.get(f"/agents/alpha/incidents/{w.core.incidents()[0].id}").text
    assert 'data-region="chain"' not in html
