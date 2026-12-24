"""永续基差：多所对比、24h 序列、30 日均值 / 标准差 / z 值手算对照、告警档边界与双价核对。"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable

import pytest

from contract import BasisInfo
from market.calc.basis import basis_info
from market.calc.types import BasisInputs
from market.domain import ClosePoint, PriceSnap, Venue
from market.rules import MarketRules
from market.rules.model import BasisRules

NOW = 1_800_000_000_000
HOUR_MS = 3_600_000
MIN_MS = 60_000
STEP_MS = 5 * MIN_MS  # 默认 series_step_min = 5
DAY_STEPS = 288
SPOT = 100_000.0


def _snap(venue: Venue, basis_pct: float | None, spot: float | None = SPOT) -> PriceSnap:
    """标记价与永续最新价相同（两者没有时间差）的快照。"""
    mark = None if basis_pct is None or spot is None else spot * (1 + basis_pct / 100)
    if basis_pct is not None and spot is None:
        mark = SPOT
    return PriceSnap(venue, "BTC", NOW, mark, None, mark, spot)


def _history(
    steps: int, basis_pct: Callable[[int], float] = lambda _: 0.02
) -> tuple[list[ClosePoint], list[ClosePoint]]:
    """截至 NOW 的最近 `steps` 个抽样点；回调参数是「距现在多少步」（1 = 最近一点）。"""
    perp, spot = [], []
    for ago in range(steps, 0, -1):
        ts = NOW - ago * STEP_MS
        spot.append(ClosePoint(ts, SPOT))
        perp.append(ClosePoint(ts, SPOT * (1 + basis_pct(ago) / 100)))
    return perp, spot


def _calc(
    rules: MarketRules,
    current_pct: float | None = 0.05,
    history: tuple[list[ClosePoint], list[ClosePoint]] | None = None,
    basis_rules: BasisRules | None = None,
) -> BasisInfo:
    perp, spot = history if history is not None else ([], [])
    prices = {"binance": _snap("binance", current_pct)}
    return basis_info(BasisInputs(prices, perp, spot), NOW, basis_rules or rules.basis)


def test_venue_rows_and_primary_value(rules: MarketRules) -> None:
    prices = {
        "okx": _snap("okx", -0.03),
        "binance": PriceSnap("binance", "BTC", NOW, 100_050.0, None, None, 100_000.0),
        "bybit": _snap("bybit", 0.1, spot=None),  # 没有现货价
    }
    info = basis_info(BasisInputs(prices, [], []), NOW, rules.basis)
    assert [v.venue for v in info.venues] == ["binance", "bybit", "okx"]
    assert info.venues[0].val_pct == pytest.approx(0.05)
    assert info.venues[1].val_pct is None
    assert info.venues[2].val_pct == pytest.approx(-0.03)
    assert info.val_pct == pytest.approx(0.05)


def test_primary_venue_follows_the_rules(rules: MarketRules) -> None:
    prices = {"binance": _snap("binance", 0.05), "okx": _snap("okx", -0.03)}
    okx_rules = rules.basis.model_copy(update={"primary_venue": "okx"})
    assert basis_info(BasisInputs(prices, [], []), NOW, okx_rules).val_pct == pytest.approx(-0.03)


@pytest.mark.parametrize(
    "snap",
    [
        None,
        PriceSnap("binance", "BTC", NOW, None, None, 100_000.0, 100_000.0),
        PriceSnap("binance", "BTC", NOW, 100_000.0, None, None, None),
        PriceSnap("binance", "BTC", NOW, 100_000.0, None, None, 0.0),
    ],
)
def test_everything_is_null_without_current_prices(
    rules: MarketRules, snap: PriceSnap | None
) -> None:
    prices = {} if snap is None else {"binance": snap}
    info = basis_info(BasisInputs(prices, [], []), NOW, rules.basis)
    assert [v.val_pct for v in info.venues] == [None, None, None]
    assert (info.val_pct, info.z30, info.mean30_pct, info.std30_pct) == (None,) * 4
    assert (info.d1, info.d4, info.d24, info.min24_pct, info.max24_pct) == (None,) * 5
    assert info.alert == "none"
    assert info.series_24h == ()


def test_series_is_aligned_ascending_and_ends_with_the_current_value(rules: MarketRules) -> None:
    perp, spot = _history(2 * DAY_STEPS, lambda ago: 0.01 * (ago % 7))
    spot = [p for p in spot if p.ts_ms != NOW - 3 * STEP_MS]  # 现货缺一点：该点不进序列
    perp = [p for p in perp if p.ts_ms != NOW - 9 * STEP_MS]
    info = _calc(rules, 0.05, (perp, spot))
    stamps = [p.ts_ms for p in info.series_24h]
    assert stamps == sorted(set(stamps))
    assert stamps[0] == NOW - 24 * HOUR_MS
    assert stamps[-1] == NOW
    assert len(stamps) == DAY_STEPS - 2 + 1
    assert NOW - 3 * STEP_MS not in stamps
    assert NOW - 9 * STEP_MS not in stamps
    assert info.series_24h[-1].val_pct == pytest.approx(0.05)
    assert info.series_24h[-2].val_pct == pytest.approx(0.01)


def test_series_keeps_history_when_current_value_is_missing(rules: MarketRules) -> None:
    info = _calc(rules, None, _history(DAY_STEPS))
    assert len(info.series_24h) == DAY_STEPS
    assert info.series_24h[-1].ts_ms == NOW - STEP_MS
    assert (info.val_pct, info.d1, info.z30, info.alert) == (None, None, None, "none")


def test_deltas_match_hand_calculation(rules: MarketRules) -> None:
    def basis(ago: int) -> float:
        return {12: 0.03, 48: 0.01, 288: 0.08}.get(ago, 0.02)

    info = _calc(rules, 0.05, _history(DAY_STEPS + 6, basis))
    assert info.d1 == pytest.approx(0.05 - 0.03)
    assert info.d4 == pytest.approx(0.05 - 0.01)
    assert info.d24 == pytest.approx(0.05 - 0.08)


@pytest.mark.parametrize(("offset_ms", "has_value"), [(STEP_MS, True), (STEP_MS + 1, False)])
def test_delta_needs_a_point_within_one_step(
    rules: MarketRules, offset_ms: int, has_value: bool
) -> None:
    ts = NOW - HOUR_MS - offset_ms
    history = ([ClosePoint(ts, SPOT * 1.0002)], [ClosePoint(ts, SPOT)])
    info = _calc(rules, 0.05, history)
    assert (info.d1 is not None) is has_value
    assert (info.d4, info.d24) == (None, None)


def test_min_and_max_cover_the_series_including_the_current_value(rules: MarketRules) -> None:
    def basis(ago: int) -> float:
        return {30: -0.04, 100: 0.07, 400: 0.9}.get(ago, 0.02)

    info = _calc(rules, 0.05, _history(2 * DAY_STEPS, basis))
    assert info.min24_pct == pytest.approx(-0.04)
    assert info.max24_pct == pytest.approx(0.07)  # 0.9 在 24h 之外
    spike = _calc(rules, 0.3, _history(2 * DAY_STEPS, basis))
    assert spike.max24_pct == pytest.approx(0.3)


@pytest.mark.parametrize(("steps", "has_value"), [(288, True), (260, True), (259, False)])
def test_min_max_need_a_covered_24h_window(rules: MarketRules, steps: int, has_value: bool) -> None:
    # 24h 应有 288 点，覆盖度 0.9 → 至少 260 点（259.2 向上取整）。
    info = _calc(rules, 0.05, _history(steps))
    assert (info.min24_pct is not None) is has_value
    assert (info.max24_pct is not None) is has_value
    assert len(info.series_24h) == steps + 1  # 序列本身照常给出（前端按实际点数画）


def test_stats_match_hand_calculation(rules: MarketRules) -> None:
    # 两个值各占一半：均值 = 中点，总体标准差 = 半差。
    info = _calc(rules, 0.07, _history(30 * DAY_STEPS, lambda ago: 0.01 if ago % 2 else 0.03))
    assert info.mean30_pct == pytest.approx(0.02)
    assert info.std30_pct == pytest.approx(0.01)
    assert info.z30 == pytest.approx(5.0)


def test_stats_use_population_std_and_only_the_stats_window(rules: MarketRules) -> None:
    values = [0.01, 0.02, 0.03, 0.06]
    short = rules.basis.model_copy(update={"stats_days": 1, "min_stats_coverage": 0.9})

    def basis(ago: int) -> float:
        return 5.0 if ago > DAY_STEPS else values[ago % 4]

    info = _calc(rules, 0.03, _history(3 * DAY_STEPS, basis), short)
    mean = sum(values) / 4
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / 4)
    assert info.mean30_pct == pytest.approx(mean)
    assert info.std30_pct == pytest.approx(std)
    assert info.z30 == pytest.approx((0.03 - mean) / std)


def test_z_is_shift_and_scale_invariant(rules: MarketRules) -> None:
    def base(ago: int) -> float:
        return 0.01 * ((ago * 7) % 11)

    plain = _calc(rules, 0.2, _history(30 * DAY_STEPS, base))
    moved = _calc(rules, 0.2 * 3 + 0.5, _history(30 * DAY_STEPS, lambda ago: base(ago) * 3 + 0.5))
    assert plain.z30 is not None
    assert moved.z30 == pytest.approx(plain.z30, rel=1e-6)


@pytest.mark.parametrize(("steps", "has_value"), [(8640, True), (7776, True), (7775, False)])
def test_stats_coverage_boundary(rules: MarketRules, steps: int, has_value: bool) -> None:
    # 30 日应有 8640 点，覆盖度 0.9 → 至少 7776 点；不足时三项都为 null，不许用残缺窗口冒充。
    info = _calc(rules, 0.07, _history(steps, lambda ago: 0.01 if ago % 2 else 0.03))
    assert (info.mean30_pct is not None) is has_value
    assert (info.std30_pct is not None) is has_value
    assert (info.z30 is not None) is has_value
    if not has_value:
        assert info.alert == "none"


def test_zero_std_gives_null_stats(rules: MarketRules) -> None:
    perp = [ClosePoint(NOW - ago * STEP_MS, SPOT) for ago in range(30 * DAY_STEPS, 0, -1)]
    info = _calc(rules, 0.07, (perp, list(perp)))
    assert (info.mean30_pct, info.std30_pct, info.z30) == (None, None, None)
    assert info.alert == "none"


def test_mean_and_std_survive_a_missing_current_value(rules: MarketRules) -> None:
    info = _calc(rules, None, _history(30 * DAY_STEPS, lambda ago: 0.01 if ago % 2 else 0.03))
    assert info.mean30_pct == pytest.approx(0.02)
    assert info.std30_pct == pytest.approx(0.01)
    assert info.z30 is None


def _alert_case(rules: MarketRules, val_pct: float, z: float) -> str:
    """造一段均值 0、标准差 `|val| ÷ |z|` 的历史，让当前值的 z 值恰为 `z`。"""
    std = abs(val_pct / z)
    history = _history(30 * DAY_STEPS, lambda ago: std if ago % 2 else -std)
    info = _calc(rules, val_pct, history)
    assert info.z30 == pytest.approx(z, rel=1e-6)
    return info.alert


@pytest.mark.parametrize(
    ("val_pct", "z", "alert"),
    [
        (0.081, 2.21, "regular"),
        (-0.081, -2.21, "regular"),
        (0.079, 5.0, "none"),  # 幅度不够
        (0.3, 2.19, "none"),  # z 不够
        (0.151, 3.51, "super"),
        (-0.151, -3.51, "super"),
        (0.149, 3.51, "regular"),  # 幅度只到 regular
        (0.151, 3.49, "regular"),  # z 只到 regular
        (0.0, 1.0, "none"),
    ],
)
def test_alert_levels(rules: MarketRules, val_pct: float, z: float, alert: str) -> None:
    if val_pct == 0.0:
        assert (
            _calc(rules, 0.0, _history(30 * DAY_STEPS, lambda a: 0.01 if a % 2 else -0.01)).alert
            == alert
        )
    else:
        assert _alert_case(rules, val_pct, z) == alert


@pytest.mark.parametrize(
    ("val_pct", "z", "alert"),
    [
        (0.08, 2.2, "regular"), (-0.08, -2.2, "regular"), (0.0799, 2.2, "none"),
        (0.08, 2.1999, "none"), (0.15, 3.5, "super"), (-0.15, 3.5, "super"),
        (0.1499, 3.5, "regular"), (0.15, 3.4999, "regular"), (None, 9.0, "none"),
        (0.5, None, "none"),
    ],
)  # fmt: skip
def test_alert_threshold_boundaries_are_inclusive(
    rules: MarketRules, val_pct: float | None, z: float | None, alert: str
) -> None:
    from market.calc.basis import _alert_level

    assert _alert_level(val_pct, z, rules.basis) == alert


def _history_with(mean: float, std: float) -> tuple[list[ClosePoint], list[ClosePoint]]:
    """均值、总体标准差恰为给定值的 30 日历史（两个值各占一半）。"""
    return _history(30 * DAY_STEPS, lambda ago: mean + std if ago % 2 else mean - std)


def _alert_with_last(
    rules: MarketRules, mark_pct: float, last_pct: float | None, mean: float = 0.0
) -> BasisInfo:
    """标记价基差与最新价基差分别为给定值；历史标准差 0.02，均值默认 0。"""
    last = None if last_pct is None else SPOT * (1 + last_pct / 100)
    snap = PriceSnap("binance", "BTC", NOW, SPOT * (1 + mark_pct / 100), None, last, SPOT)
    perp, spot = _history_with(mean, 0.02)
    return basis_info(BasisInputs({"binance": snap}, perp, spot), NOW, rules.basis)


def test_a_lagging_mark_price_does_not_alert_on_the_real_numbers(rules: MarketRules) -> None:
    """2026-12-24 06:12 UTC 的真实一轮：现货急涨、标记价没跟上，当时误报 super。

    价格取自库里那份快照，均值与标准差是那一刻的 30 日统计；最新价基差只有 −0.053%。
    """
    snap = PriceSnap("binance", "BTC", NOW, 47790.0, 47806.4626087, 47841.9, 47867.47)
    perp, spot = _history_with(-0.040899043615773345, 0.023366720825280272)
    info = basis_info(BasisInputs({"binance": snap}, perp, spot), NOW, rules.basis)
    assert info.val_pct == pytest.approx(-0.16184268773762334)
    assert info.z30 == pytest.approx(-5.17589288741799)
    assert info.alert == "none"


@pytest.mark.parametrize(
    ("mark_pct", "last_pct", "alert"),
    [
        (-0.16, -0.05, "none"),  # 标记价滞后：最新价没到告警档
        (-0.05, -0.16, "none"),  # 反过来，只有最新价到了也不算
        (-0.16, -0.10, "regular"),  # 都到了，取较低的一档
        (-0.10, -0.16, "regular"),
        (-0.16, -0.17, "super"),
        (0.16, 0.17, "super"),
        (0.16, -0.17, "none"),  # 方向相反
        (-0.10, 0.10, "none"),
        (-0.16, None, "none"),  # 没有永续最新价，无从核对
    ],
)
def test_alert_is_the_lower_of_the_mark_and_last_price_readings(
    rules: MarketRules, mark_pct: float, last_pct: float | None, alert: str
) -> None:
    info = _alert_with_last(rules, mark_pct, last_pct)
    assert info.alert == alert
    # 展示的数值始终是标记价口径，不随核对结果变
    assert info.val_pct == pytest.approx(mark_pct)
    assert info.z30 == pytest.approx(mark_pct / 0.02)
    assert info.series_24h[-1].val_pct == pytest.approx(mark_pct)


def test_readings_on_opposite_sides_of_the_mean_do_not_alert(rules: MarketRules) -> None:
    """两个基差同为正，却一个远高于均值、一个远低于均值：异常的方向相反，不报。"""
    assert _alert_with_last(rules, 0.60, 0.20, mean=0.4).alert == "none"
    assert _alert_with_last(rules, 0.60, 0.62, mean=0.4).alert == "super"


def test_alert_log_is_debug_and_carries_both_readings(
    rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="market.calc.basis"):
        _alert_with_last(rules, -0.16, -0.05)
    record = next(r for r in caplog.records if r.getMessage() == "basis_alert")
    assert record.levelno == logging.DEBUG
    ctx = record.ctx  # type: ignore[attr-defined]
    assert (ctx["alert"], ctx["mark_alert"]) == ("none", "super")
    assert ctx["val_pct"] == pytest.approx(-0.16)
    assert ctx["last_val_pct"] == pytest.approx(-0.05)
    assert ctx["last_z30"] == pytest.approx(-2.5)

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="market.calc.basis"):
        _alert_with_last(rules, -0.05, -0.05)
    assert "basis_alert" not in {r.getMessage() for r in caplog.records}


def test_duplicate_and_unordered_history_points_are_tolerated(rules: MarketRules) -> None:
    perp, spot = _history(DAY_STEPS)
    info = _calc(rules, 0.05, ([*reversed(perp), perp[-1]], [*spot, spot[-1]]))
    stamps = [p.ts_ms for p in info.series_24h]
    assert stamps == sorted(set(stamps))
    assert len(stamps) == DAY_STEPS + 1


def test_future_history_points_are_ignored(rules: MarketRules) -> None:
    perp, spot = _history(DAY_STEPS)
    future = NOW + STEP_MS
    info = _calc(
        rules, 0.05, ([*perp, ClosePoint(future, SPOT)], [*spot, ClosePoint(future, SPOT)])
    )
    assert info.series_24h[-1].ts_ms == NOW


def test_series_is_capped_at_the_contract_limit_with_one_minute_steps(rules: MarketRules) -> None:
    minute = rules.basis.model_copy(update={"series_step_min": 1, "stats_days": 1})
    perp, spot = [], []
    for ago in range(1500, 0, -1):
        spot.append(ClosePoint(NOW - ago * MIN_MS, SPOT))
        perp.append(ClosePoint(NOW - ago * MIN_MS, SPOT * 1.0002))
    info = _calc(rules, 0.05, (perp, spot), minute)
    assert len(info.series_24h) == 1440
    assert info.series_24h[0].ts_ms == NOW - 1439 * MIN_MS  # 丢掉最旧的一点，保留当前值
    assert info.series_24h[-1].ts_ms == NOW
    assert info.d1 == pytest.approx(0.05 - 0.02)
