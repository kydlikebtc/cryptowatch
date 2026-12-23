"""长回放事件 / 拐点仓储与运行登记。"""

import dataclasses

import pytest

from quant.exchange import PivotLine
from quant.outcomes import OutcomeEvent
from research.errors import StorageError
from research.storage.engine import ResearchStore
from research.storage.runs import RunRecord

T0 = 1_609_459_200_000


def event(event_id: str, ts_ms: int) -> OutcomeEvent:
    return OutcomeEvent(event_id, "breakout", "r1", "range", -1, "high", ts_ms, None, "replay")


def test_events_round_trip_left_open_right_closed(store: ResearchStore) -> None:
    events = [event("b", T0 + 1), event("a", T0 + 1), event("c", T0), event("d", T0 + 2)]
    assert store.events.upsert_events(events) == 4
    priced = dataclasses.replace(events[0], price=9.5)
    assert store.events.upsert_events([priced]) == 1
    assert store.events.events(T0, T0 + 1) == (events[1], priced)


def test_pivots_are_filtered_by_confirmation(store: ResearchStore) -> None:
    small = PivotLine("small", "high", 100.0, T0, T0 + 10)
    late = PivotLine("small", "low", 90.0, T0 + 1, T0 + 20)
    large = PivotLine("large", "high", 100.0, T0, T0 + 10)
    assert store.events.upsert_pivots([late, small, large]) == 3
    assert store.events.pivots("small", T0, T0 + 20) == (small, late)
    assert store.events.pivots("small", T0 + 10, T0 + 20) == (late,)
    assert store.events.pivots("large", 0, T0 + 10) == (large,)


def record(run_id: str, *, unsealed: bool = False, data_hash: str = "h") -> RunRecord:
    return RunRecord(run_id, "factors", T0, None, "unknown", data_hash, "{}", 0, unsealed, None)


def test_run_is_started_then_finished_once(store: ResearchStore) -> None:
    runs = store.runs
    assert runs.get("r1") is None
    runs.start(record("r1"))
    assert runs.get("r1") == record("r1")
    runs.finish("r1", T0 + 5, 212, '{"n":1}')
    done = dataclasses.replace(
        record("r1"), finished_ms=T0 + 5, n_hypotheses=212, summary_json='{"n":1}'
    )
    assert runs.get("r1") == done
    with pytest.raises(StorageError, match="已经完成"):
        runs.finish("r1", T0 + 6, 0, "{}")
    assert runs.get("r1") == done, "已完成的登记不许改写"


def test_run_errors(store: ResearchStore) -> None:
    store.runs.start(record("r1"))
    with pytest.raises(StorageError, match="r1"):
        store.runs.start(record("r1"))
    with pytest.raises(StorageError, match="不存在"):
        store.runs.finish("nope", T0, 0, "{}")
    with pytest.raises(StorageError, match="未完成"):
        store.runs.start(dataclasses.replace(record("r2"), finished_ms=T0))


def test_holdout_opens_count_unfinished_runs_too(store: ResearchStore) -> None:
    store.runs.start(record("r1", unsealed=True))
    store.runs.start(record("r2", unsealed=True, data_hash="other"))
    store.runs.start(record("r3"))
    assert store.runs.holdout_opens() == 2
    assert store.runs.holdout_opens("h") == 1
    assert store.runs.holdout_opens("none") == 0
