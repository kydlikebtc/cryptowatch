"""封条：没开封读不到留出集；标签与均线状态只看当时已收盘的数据。"""

from __future__ import annotations

from pathlib import Path

import pytest

from common.clock import FixedClock
from quant.outcomes import OutcomeEvent
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar
from research.commands import CommandContext
from research.config import Settings
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore
from research.storage.panels import PanelMeta
from research.storage.runs import RunRecord
from research.study._labels import above_moving_average, grid_labels, market_note, warmup_ms
from research.study._rules import study_rules
from research.study._sealed import SealedData
from research.study.report import start_run
from research.study.splits import split_holdout

from .synthetic import STEP, T0, rows_of

M15 = TF_MS["15m"]
END = T0 + 100 * DAY_MS
SPLIT = split_holdout(T0, END)


def bar(open_ms: int, close: float, length: int = M15) -> Bar:
    return Bar(open_ms, open_ms + length, 100.0, 120.0, 80.0, close, 1.0, None, None, 1.0)


def _sealed(tmp_path: Path, store: ResearchStore, *, unseal: bool) -> SealedData:
    ctx = CommandContext(Settings(RESEARCH_DATA_DIR=tmp_path), FixedClock(END))
    run = start_run(ctx, store, "factors", "f" * 64, {}, unseal_holdout=unseal)
    return SealedData(store, ResearchReader(store.series, "BTC"), SPLIT, run)


@pytest.fixture
def filled(store: ResearchStore) -> ResearchStore:
    opens = range(SPLIT.holdout_from_ms - DAY_MS, SPLIT.holdout_from_ms + DAY_MS, M15)
    store.series.upsert_bars("binance", "perp", "BTC", "15m", [bar(o, 100.0) for o in opens])
    store.panels.save_meta(PanelMeta("p", "BTC", "seed", "factors-v1", "f" * 64, T0, END, END))
    cells = (END - T0) // STEP + 1
    store.panels.save_rows("p", rows_of({"F_x": [0.5] * cells}))
    return store


def _event(ts_ms: int) -> OutcomeEvent:
    return OutcomeEvent(str(ts_ms), "r", "v", "price", 1, "A", ts_ms, 100.0, "replay")


def test_sealed_data_refuses_anything_inside_the_holdout(
    tmp_path: Path, filled: ResearchStore
) -> None:
    data = _sealed(tmp_path, filled, unseal=False)
    edge = SPLIT.holdout_from_ms
    assert data.bars("binance", "perp", "15m", edge - HOUR_MS, edge)[-1].close_ms == edge
    assert data.rows("p", T0, edge - STEP)[-1].ts_ms == edge - STEP
    events = (_event(edge - 1), _event(edge))
    assert data.events(events, T0, edge - 1) == events[:1]
    with pytest.raises(StudyError, match="--unseal-holdout"):
        data.bars("binance", "perp", "15m", edge - HOUR_MS, edge + 1)
    with pytest.raises(StudyError, match="封存留出集"):
        data.rows("p", T0, edge)
    with pytest.raises(StudyError, match="封存留出集"):
        data.events(events, T0, edge)


def test_the_registered_dev_end_seals_even_if_the_split_moves_later(
    tmp_path: Path, filled: ResearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """面板延长后切分边界会后移；登记过的开发区终点不跟着动，之后的数据照样读不到。"""
    edge = SPLIT.holdout_from_ms - 5 * STEP
    rules = study_rules().model_copy(update={"dev_end_ms": edge})
    monkeypatch.setattr("research.study._sealed.study_rules", lambda: rules)
    data = _sealed(tmp_path, filled, unseal=False)
    assert data.rows("p", T0, edge - STEP)[-1].ts_ms == edge - STEP
    assert data.bars("binance", "perp", "15m", edge - HOUR_MS, edge)
    with pytest.raises(StudyError, match=f"自 {edge} 起"):
        data.rows("p", T0, edge)
    with pytest.raises(StudyError, match="请先换用区间更短的面板"):
        data.rows("p", T0, SPLIT.holdout_from_ms - STEP)  # 面板太长的解法不是开封
    with pytest.raises(StudyError, match="封存留出集"):
        data.bars("binance", "perp", "15m", edge - HOUR_MS, edge + 1)
    with pytest.raises(StudyError, match="封存留出集"):
        data.events((_event(edge),), T0, edge)


def test_unsealing_needs_a_registered_run(tmp_path: Path, filled: ResearchStore) -> None:
    data = _sealed(tmp_path, filled, unseal=True)
    assert data.unsealed
    assert data.rows("p", SPLIT.holdout_from_ms, END)[-1].ts_ms == END
    assert len(data.bars("binance", "perp", "15m", 0, END)) == 192
    forged = RunRecord("forged", "factors", 0, None, "x", "f", "{}", 0, True, None)
    with pytest.raises(StudyError):
        SealedData(filled, data.reader, SPLIT, forged).rows("p", T0, END)


def test_labels_skip_cells_without_enough_bars() -> None:
    bars = [bar(T0 + i * M15, 100.0 + i) for i in range(32)]
    labels = grid_labels(bars, (T0, T0 + STEP, T0 + 2 * STEP), 4, 0.9)
    assert sorted(labels) == [T0, T0 + STEP]
    assert labels[T0].ret_pct == pytest.approx(15.0)


def days(closes: list[float]) -> list[Bar]:
    return [bar(T0 + i * DAY_MS, close, DAY_MS) for i, close in enumerate(closes)]


def test_regime_uses_only_closed_days() -> None:
    series = days([100.0, 100.0, 100.0, 110.0, 50.0])
    grid = [T0 + 3 * DAY_MS + k * STEP for k in range(0, 13, 6)]
    state = above_moving_average(series, grid, 3)
    assert state == {
        T0 + 3 * DAY_MS: False,  # 收盘等于均线，不算之上
        T0 + 4 * DAY_MS: True,  # 第 4 天收在 110；此刻还不知道第 5 天跌到 50
        T0 + 5 * DAY_MS: False,
    }
    assert T0 + 2 * DAY_MS not in above_moving_average(series, [T0 + 2 * DAY_MS], 3)


def test_regime_is_unknown_when_a_day_is_missing() -> None:
    series = days([100.0] * 8)
    broken = series[:4] + series[5:]
    grid = [T0 + d * DAY_MS for d in (4, 5, 6, 8)]
    assert sorted(above_moving_average(broken, grid, 3)) == [T0 + 4 * DAY_MS, T0 + 8 * DAY_MS]
    assert warmup_ms(55) == 57 * DAY_MS


def test_market_note_mentions_short_and_one_sided_samples() -> None:
    rules = study_rules()
    grid = [T0 + i * STEP for i in range(10)]
    balanced = {t: i % 2 == 0 for i, t in enumerate(grid)}
    long_ms = rules.full_cycle_days * DAY_MS
    assert market_note(T0, T0 + long_ms, balanced, rules) is None
    short = market_note(T0, T0 + 63 * DAY_MS, dict.fromkeys(grid, False), rules)
    assert short is not None
    assert "只有 63 天" in short
    assert "100% 的时间日线在 MA55 之下" in short
    unknown = market_note(T0, T0 + long_ms, {}, rules)
    assert unknown is not None
    assert "无法判断" in unknown
    above = market_note(T0, T0 + long_ms, dict.fromkeys(grid, True), rules)
    assert above is not None
    assert "之上" in above
