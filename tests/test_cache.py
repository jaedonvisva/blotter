"""Pages poll every second or two, so reading the log must cost what is new, not what is old."""
from trade_agent_view.agent.scripted import run_scenario
from trade_agent_view.incidents import build_incidents

from .test_scenarios import run
from .world import World


class CountingStore:
    """Wraps a real store and records which rows each read asked for."""

    def __init__(self, inner):
        self.inner, self.reads = inner, []

    def read(self, after_seq=0, until_seq=None):
        self.reads.append(after_seq)
        return self.inner.read(after_seq, until_seq)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_events_reads_only_what_is_new(tmp_path):
    w = World(tmp_path / "e.db")
    w.core.store = CountingStore(w.core.store)
    first = w.core.events()
    assert first == w.core.store.inner.read() and w.core.store.reads == [0]
    w.sleep(10)
    second = w.core.events()
    assert w.core.store.reads[-1] == first[-1].seq  # asked only for rows after the last one it had
    assert second == w.core.store.inner.read() and len(second) > len(first)
    w.core.events()
    assert w.core.store.reads[-1] == second[-1].seq


def test_events_returns_a_copy_callers_cannot_corrupt(tmp_path):
    w = World(tmp_path / "e.db")
    got = w.core.events()
    got.clear()
    assert w.core.events() and len(w.core.events()) == len(w.core.store.read())


def test_incidents_are_rebuilt_only_when_the_log_changed(tmp_path, monkeypatch):
    w, _ = run(tmp_path, "F1")
    calls = []
    import trade_agent_view.core as core_module
    real = core_module.build_incidents
    monkeypatch.setattr(core_module, "build_incidents", lambda *a, **k: calls.append(1) or real(*a, **k))
    first = w.core.incidents()
    again = w.core.incidents()
    assert len(calls) == 1 and first == again and first
    assert first == build_incidents(w.events(), w.core.mandate, w.core.settings)
    w.sleep(10)  # new polls arrive
    w.core.incidents()
    assert len(calls) == 2
