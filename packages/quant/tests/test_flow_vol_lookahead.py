"""F / V 两族的防未来函数断言（P4 规格 4.6）：确定性、前缀不变、投毒、严格钳制。"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from quant.factors.registry import lookup
from quant.factors.spec import RawResult
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, Bar, Point, SeriesReader, Tf

from .fakes import FakeReader
from .flow_vol_helpers import FACTORS, FLOW_IDS, VOL_IDS, T, full_market, run

IDS = (*FLOW_IDS, *VOL_IDS)
NOW = T + OFFICIAL_STEP_MS
MARKET = full_market(NOW)
"""数据一直到 T 之后 4 小时；下面都在 T 及更早的格上取值。"""
GRID = (T - 28 * HOUR_MS, T - 5 * HOUR_MS, T)


def test_families_are_fully_implemented() -> None:
    assert len(FLOW_IDS) == 9
    assert len(VOL_IDS) == 6
    assert [i for i in IDS if lookup(FACTORS[i].fn) is None] == []


def _truncated(until_ms: int) -> FakeReader:
    return replace(
        MARKET,
        bar_series={
            k: tuple(b for b in v if b.close_ms <= until_ms) for k, v in MARKET.bar_series.items()
        },
        point_series={
            k: tuple(p for p in v if p.avail_ms <= until_ms) for k, v in MARKET.point_series.items()
        },
    )


def _poisoned(until_ms: int) -> FakeReader:
    """`until_ms` 之后的一切换成极端假数据。"""

    def bad_bar(b: Bar) -> Bar:
        if b.close_ms <= until_ms:
            return b
        return replace(b, open=1e9, high=2e9, low=1e-3, close=1e9, vol_base=1e12, buy_base=1e12,
                       sell_base=0.0)  # fmt: skip

    def bad_point(p: Point) -> Point:
        return p if p.avail_ms <= until_ms else replace(p, value=-1e12)

    return replace(
        MARKET,
        bar_series={k: tuple(map(bad_bar, v)) for k, v in MARKET.bar_series.items()},
        point_series={k: tuple(map(bad_point, v)) for k, v in MARKET.point_series.items()},
    )


@pytest.mark.parametrize("factor_id", IDS)
def test_values_depend_only_on_data_available_at_t(factor_id: str) -> None:
    for t_ms in GRID:
        full = run(factor_id, MARKET, t_ms)
        assert full.raw is not None, (factor_id, full.reason)
        assert full.as_of_ms is not None
        assert full.as_of_ms <= t_ms
        assert run(factor_id, MARKET, t_ms) == full  # 确定性
        assert run(factor_id, _truncated(t_ms), t_ms) == full  # 前缀不变
        assert run(factor_id, _poisoned(t_ms), t_ms) == full  # 投毒


@dataclass(frozen=True)
class Spy:
    """记录请求过的最晚右端。"""

    inner: SeriesReader
    ends: list[int]
    symbol: str = "BTC"

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        self.ends.append(end_ms)
        return self.inner.bars(venue, market, tf, start_ms, end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        self.ends.append(end_ms)
        return self.inner.points(metric, start_ms, end_ms)


@pytest.mark.parametrize("factor_id", IDS)
def test_every_read_stays_inside_the_cutoff(factor_id: str) -> None:
    spy = Spy(MARKET, [])
    run(factor_id, spy)  # strict=True：越界会直接抛 LookaheadError
    assert spy.ends
    assert max(spy.ends) <= T


@pytest.mark.parametrize("factor_id", IDS)
def test_no_inputs_never_reads_as_zero(factor_id: str) -> None:
    result = run(factor_id, FakeReader())
    assert result == RawResult.missing("no_data", coverage=result.coverage)
