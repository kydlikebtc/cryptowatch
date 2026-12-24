"""P / O / S / E 四族全部因子（含第 2 版新增的）的共同约束：不看未来、缺数据给原因、结果可复现。"""

from __future__ import annotations

import pytest

from quant.asof import AsOf, LookaheadError
from quant.factors.panel import NoBaseline, build_row
from quant.factors.registry import lookup
from quant.factors.spec import RawResult
from quant.series import DAY_MS, HOUR_MS, Bar, Point, Tf

from .fakes import BarKey, FakeReader
from .pose_world import (
    FACTORS_V2,
    GRID,
    OFFICIAL,
    build_world,
    params_of,
    poisoned,
    run,
    spec_of,
    truncated,
    without,
)

IDS = tuple(s.id for s in FACTORS_V2.factors if s.family in "POSE")
CHAIN_IDS = {i for i in IDS if i.startswith(("P_hl_", "P_cex_lots"))}

# 缺了其中一条仍有值的输入：多所加权的费率按在场场所重新归一、缺 OI 改等权、QQQ 有备用场所、
# 批次三所里有两所就够。
REPLACEABLE = {
    "P_funding_8h": ("funding_8h_pct:", "oi_base:"),
    "P_funding_chg_24h": ("funding_8h_pct:", "oi_base:"),
    "P_funding_disp": ("funding_8h_pct:",),
    "E_btc_qqq": ("qqq_px:",),
    "P_cex_lots_skew": ("cex.lots_",),
}


class SpyReader(FakeReader):
    """记下被读过的序列名。"""

    def __init__(self, inner: FakeReader) -> None:
        super().__init__(bar_series=inner.bar_series, point_series=inner.point_series)
        object.__setattr__(self, "seen", set())

    seen: set[str | BarKey]

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        self.seen.add((venue, market, tf))
        return super().bars(venue, market, tf, start_ms, end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        self.seen.add(metric)
        return super().points(metric, start_ms, end_ms)


def _is_missing(result: RawResult) -> bool:
    return result.raw is None and result.cat is None and result.reason is not None


def test_every_factor_is_implemented() -> None:
    assert len(IDS) == 38 + 7, "第 1 版 38 个，第 2 版新增 7 个"
    assert len(CHAIN_IDS) == 6
    assert [i for i in IDS if lookup(spec_of(i).fn) is None] == []


@pytest.mark.parametrize("factor_id", IDS)
@pytest.mark.parametrize("t_ms", GRID)
def test_value_depends_only_on_data_available_at_t(factor_id: str, t_ms: int) -> None:
    world = build_world()
    full = run(factor_id, world, t_ms)
    assert full.reason is None, full
    assert full.as_of_ms is not None
    assert full.as_of_ms <= t_ms
    assert run(factor_id, world, t_ms) == full  # 可复现
    assert run(factor_id, truncated(world, t_ms), t_ms) == full  # 截断重算
    assert run(factor_id, poisoned(world, t_ms), t_ms) == full  # 投毒
    assert run(factor_id, world, t_ms, t_ms + DAY_MS) == full  # 不靠钳制器兜底


@pytest.mark.parametrize("factor_id", IDS)
def test_as_of_is_the_newest_input_actually_used(factor_id: str) -> None:
    world = build_world()
    full = run(factor_id, world, OFFICIAL)
    assert full.as_of_ms is not None
    assert run(factor_id, truncated(world, full.as_of_ms), OFFICIAL) == full
    earlier = run(factor_id, truncated(world, full.as_of_ms - 1), OFFICIAL)
    assert earlier.as_of_ms != full.as_of_ms


@pytest.mark.parametrize("factor_id", IDS)
def test_reading_past_the_cutoff_is_blocked(factor_id: str) -> None:
    with pytest.raises(LookaheadError):
        run(factor_id, build_world(), OFFICIAL, OFFICIAL - 1)


@pytest.mark.parametrize("factor_id", IDS)
def test_no_data_and_stale_data_give_a_reason_never_zero(factor_id: str) -> None:
    empty = run(factor_id, FakeReader(), OFFICIAL)
    assert _is_missing(empty)
    assert empty.reason == ("not_connected" if factor_id in CHAIN_IDS else "no_data")
    stale = run(factor_id, truncated(build_world(), OFFICIAL - 5 * DAY_MS), OFFICIAL)
    assert _is_missing(stale)
    assert stale.reason in ("no_data", "stale_input", "low_coverage")


@pytest.mark.parametrize("factor_id", IDS)
def test_losing_any_required_input_gives_a_reason(factor_id: str) -> None:
    world = build_world()
    spy = SpyReader(world)
    run(factor_id, spy, OFFICIAL)
    assert spy.seen
    for name in sorted(spy.seen, key=str):
        prefixes = REPLACEABLE.get(factor_id, ())
        result = run(factor_id, without(world, name), OFFICIAL)
        if isinstance(name, str) and name.startswith(prefixes):
            assert result.reason is None, name
            assert result != run(factor_id, world, OFFICIAL), name
        else:
            assert _is_missing(result), name
    if factor_id in REPLACEABLE:  # 可互相替代的那一组全没了，就没有值
        group = [n for n in world.point_series if n.startswith(REPLACEABLE[factor_id][0])]
        assert _is_missing(run(factor_id, without(world, *group), OFFICIAL))


def test_panel_row_accepts_every_result() -> None:
    """面板层会核对类别取值、可得时刻与 raw / cat 的互斥关系。"""
    row = build_row(AsOf(build_world(), OFFICIAL, strict=True), OFFICIAL, FACTORS_V2,
                    NoBaseline(),
                    lookup=lambda name: lookup(name) if name in _NAMES else None)  # fmt: skip
    values = {v.factor_id: v for v in row.values}
    for factor_id in IDS:
        value = values[factor_id]
        assert value.raw is not None or value.cat is not None, value
        assert value.reason in (None, "short_baseline"), value


_NAMES = {spec_of(i).fn for i in IDS}


def test_daily_series_are_invisible_until_published() -> None:
    """日度值在「日末 + 发布延迟」之前看不到：同一天里早几个小时只能用再前一天的。"""
    world = build_world()
    day = OFFICIAL // DAY_MS * DAY_MS
    for factor_id, lag_h in (("E_onchain_cdd", 3), ("E_stable_chg_7d", 6)):
        before = run(factor_id, world, day + (lag_h - 1) * HOUR_MS)
        after = run(factor_id, world, day + lag_h * HOUR_MS)
        assert (before.as_of_ms, after.as_of_ms) == (
            day - DAY_MS + lag_h * HOUR_MS, day + lag_h * HOUR_MS,
        )  # fmt: skip
        assert before.raw != after.raw


def test_params_come_from_the_rules_file() -> None:
    assert params_of("P_oi_chg_4h", change_h=1).integer("change_h") == 1
