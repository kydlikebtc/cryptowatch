"""预读读取器与底层逐项相同；滚动基线只含更早的格、不重复计数。"""

from __future__ import annotations

import random

import pytest

from quant.factors.panel import NoBaseline, PanelRow
from quant.factors.spec import BaselineSample, FactorValue, Reason
from quant.series import DAY_MS, HOUR_MS, Tf
from research._panel_cache import BufferedReader, RollingBaseline
from research.reader import ResearchReader
from research.storage.engine import ResearchStore

from .panel_world import STEP, T0, build_world

DAYS = 40


@pytest.fixture
def reader(store: ResearchStore) -> ResearchReader:
    build_world(DAYS).save(store)
    return ResearchReader(store.series, "BTC")


def test_every_window_matches_the_underlying_reader(reader: ResearchReader) -> None:
    rng = random.Random(3)  # noqa: S311
    buffered = BufferedReader(reader, ahead_ms=6 * DAY_MS)
    tfs: tuple[Tf, ...] = ("15m", "1h", "4h", "1d", "1w")
    for _ in range(300):
        end = T0 + rng.randrange(-2 * DAY_MS, (DAYS + 3) * DAY_MS)
        start = end - rng.randrange(0, 12 * DAY_MS)
        tf = rng.choice(tfs)
        want = reader.bars("binance", "perp", tf, start, end)
        assert buffered.bars("binance", "perp", tf, start, end) == want
        metric = rng.choice(("dvol", "stable_cap_usd", "p2.wave.phase"))
        assert buffered.points(metric, start, end) == reader.points(metric, start, end)
    assert buffered.symbol == "BTC"


def test_forward_scans_rarely_touch_the_database(reader: ResearchReader) -> None:
    buffered = BufferedReader(reader, ahead_ms=20 * DAY_MS)
    for t in range(T0 + 8 * DAY_MS, T0 + 38 * DAY_MS, STEP):
        buffered.bars("binance", "perp", "15m", t - DAY_MS, t)
        buffered.bars("binance", "perp", "15m", t - 7 * DAY_MS, t)
    assert buffered.loads <= 4
    assert buffered.bars("binance", "perp", "15m", T0, T0) == ()


def value(ts_ms: int, raw: float | None) -> FactorValue:
    reason: Reason | None = None if raw is not None else "no_data"
    norm = None if raw is None else 0.0
    return FactorValue(
        "F_x", 1, ts_ms, True, raw, None, norm, 1.0, 0, 0.0, reason, None
    )  # fmt: skip


def row(ts_ms: int, raw: float | None) -> PanelRow:
    return PanelRow("BTC", ts_ms, True, "v", (value(ts_ms, raw),))


class History:
    """更早的历史；`T0` 之后也有样本，用来证明它们不会被重复计入。"""

    def samples(self, factor_id: str, version: int, start: int, end: int) -> list[BaselineSample]:
        grid = range(T0 - 3 * STEP, T0 + 3 * STEP, STEP)
        return [BaselineSample(ts, 9.0, "live") for ts in grid if start < ts < end]


def test_baseline_is_strictly_earlier_and_never_double_counts() -> None:
    baseline = RollingBaseline(History(), T0)
    for i, raw in enumerate((1.0, None, 3.0)):
        baseline.add(row(T0 + i * STEP, raw))
    t = T0 + 2 * STEP
    assert [s.raw for s in baseline.samples("F_x", 1, T0 - 10 * STEP, t)] == [9.0, 9.0, 9.0, 1.0]
    assert [s.raw for s in baseline.samples("F_x", 1, T0 - 1, t + 1)] == [1.0, 3.0]
    assert [s.raw for s in baseline.samples("F_x", 1, T0, t + 1)] == [3.0], "左端不含"
    assert baseline.samples("F_x", 2, T0 - 1, t) == [], "不同版本不混用"
    assert {s.origin for s in baseline.samples("F_x", 1, T0 - 1, t + 1)} == {"seed"}


def test_baseline_refuses_out_of_order_rows() -> None:
    baseline = RollingBaseline(NoBaseline(), T0)
    baseline.add(row(T0, 1.0))
    with pytest.raises(ValueError, match="升序"):
        baseline.add(row(T0, 1.0))
    with pytest.raises(ValueError, match="升序"):
        RollingBaseline(NoBaseline(), T0).add(row(T0 - STEP, 1.0))
    assert HOUR_MS * 4 == STEP
