"""哨兵事后表现的登记、回填结果、放弃记录与基准标签（P5 规格第 3 节）。"""

from __future__ import annotations

from dataclasses import replace

from chain.ports import ChainStore
from chain.ports_outcomes import OutcomeGiveup, OutcomeStore
from chain.testing import NOW_MS
from quant.labels import Label
from quant.outcomes import Outcome, OutcomeEvent

T0, T1, T2 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
FOREVER = 2**60


def _event(event_id: str, ts_ms: int, version: str = "v2") -> OutcomeEvent:
    return OutcomeEvent(
        event_id, "big_taker_trade", version, "market", -1, "info", ts_ms, None, "live"
    )


def _outcome(event_id: str, window_h: int, ret_pct: float = 0.5) -> Outcome:
    return Outcome(event_id, window_h, ret_pct, 1.0, -0.25, 97_000.0, 4, 4, T2)


def _label(t_ms: int, window_h: int = 1) -> Label:
    return Label(t_ms, window_h, 97_000.0, 0.5, 1.0, -0.25, 4, 4)


def test_the_store_offers_the_outcome_port(store: ChainStore) -> None:
    port: OutcomeStore = store
    assert port.outcome_events("v2") == ()


def test_registration_keeps_the_first_copy(store: ChainStore) -> None:
    late, early = _event("b", T1), _event("a", T0)
    assert store.register_outcome_events([late, early]) == 2
    changed = replace(early, severity="alert", price=1.0)
    assert store.register_outcome_events([changed, _event("c", T1)]) == 1
    assert store.register_outcome_events([]) == 0
    assert store.outcome_events("v2") == (early, late, _event("c", T1)), "按时刻、编号升序"


def test_events_and_outcomes_are_read_one_rule_version_at_a_time(store: ChainStore) -> None:
    store.register_outcome_events([_event("old", T0, "v1"), _event("new", T1)])
    store.insert_outcomes([_outcome("old", 1), _outcome("new", 4), _outcome("new", 1)])
    assert store.outcome_events("v1") == (_event("old", T0, "v1"),)
    assert store.outcomes("v2") == (_outcome("new", 1), _outcome("new", 4))
    assert store.outcomes("v3") == ()


def test_outcomes_are_never_rewritten(store: ChainStore) -> None:
    store.register_outcome_events([_event("a", T0)])
    assert store.insert_outcomes([_outcome("a", 1)]) == 1
    assert store.insert_outcomes([_outcome("a", 1, 9.0), _outcome("a", 4)]) == 1
    assert store.outcomes("v2") == (_outcome("a", 1), _outcome("a", 4))


def test_pending_leaves_out_what_is_settled_window_by_window(store: ChainStore) -> None:
    a, b, c = _event("a", T0, "v1"), _event("b", T1), _event("c", T2)
    store.register_outcome_events([c, b, a])
    assert store.pending_outcome_events(1, FOREVER) == (a, b, c), "旧版本的也照样回填"
    assert store.pending_outcome_events(1, T1) == (a, b), "右端含"
    store.insert_outcomes([_outcome("a", 1)])
    assert store.insert_outcome_giveups([OutcomeGiveup("b", 1, "low_coverage", T2)]) == 1
    assert store.insert_outcome_giveups([OutcomeGiveup("b", 1, "no_price", FOREVER)]) == 0
    assert store.pending_outcome_events(1, FOREVER) == (c,)
    assert store.pending_outcome_events(4, FOREVER) == (a, b, c)
    assert store.outcome_giveups() == (OutcomeGiveup("b", 1, "low_coverage", T2),)


def test_baseline_labels_are_kept_per_outcome_rule_version(store: ChainStore) -> None:
    first, second = _label(T0), _label(T1)
    assert store.insert_baseline_labels("outcomes-v1", [second, first, _label(T0, 4)]) == 3
    assert store.insert_baseline_labels("outcomes-v1", [replace(first, ret_pct=9.0)]) == 0
    assert store.insert_baseline_labels("outcomes-v2", [first]) == 1
    assert store.baseline_labels("outcomes-v1", 1, T0) == (first, second)
    assert store.baseline_labels("outcomes-v1", 1, T0 + 1) == (second,), "左端含"
    assert store.baseline_labels("outcomes-v1", 4, 0) == (_label(T0, 4),)
    assert store.baseline_labels("outcomes-v2", 1, 0) == (first,)


def test_pruning_events_leaves_the_registered_copies(store: ChainStore) -> None:
    store.register_outcome_events([_event("a", T0)])
    store.insert_outcomes([_outcome("a", 1)])
    store.prune_sentinel_events(FOREVER)
    assert store.outcome_events("v2") == (_event("a", T0),)
    assert store.outcomes("v2") == (_outcome("a", 1),)
