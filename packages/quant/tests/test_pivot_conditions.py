"""12 个条件：逐条阈值与边界、缺数据的原因、镜像对称、防未来函数（规格 6.2 / 4.6）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import pytest

from quant.asof import AsOf
from quant.factors.panel import PanelRow
from quant.factors.spec import Reason, load_factor_set
from quant.pivots._panel_rules import Z_CLIP
from quant.pivots.conditions import CONDITION_IDS, evaluate_conditions
from quant.pivots.models import parse_pivot_rules
from quant.rules import RulesError
from quant.series import HOUR_MS, Bar, Point

from .fakes import FakeReader
from .pivot_world import (
    BAR_MS,
    DIV,
    EDGE,
    H4,
    OI,
    PERP_4H,
    RULES,
    T,
    World,
    candle,
    factor,
    flat_bars,
    liq_points,
    mirrored,
    oi_points,
    panel,
    point,
    top_world,
)

TOP = top_world()


def _with_last(last: Bar) -> World:
    return World(flat_bars(last))


def _with_points(**series: tuple[Point, ...]) -> World:
    names = {"oi": OI, "div": DIV, "edge": EDGE}
    return replace(TOP, points={**TOP.points, **{names[k]: v for k, v in series.items()}})


def test_all_conditions_hold_at_a_textbook_top() -> None:
    values = TOP.evaluate("high")
    assert {cid: v.hit for cid, v in values.items()} == dict.fromkeys(CONDITION_IDS, True)
    assert all(v.reason is None and v.value is not None for v in values.values())


def test_low_side_is_the_exact_mirror() -> None:
    flipped = mirrored(TOP)
    assert [v.hit for v in flipped.evaluate("low").values()] == [True] * 12
    # 每个世界里的两侧都要镜像：不只是「全中」这一种情形。
    for world in (TOP, _with_last(candle(1, high=101.0, close=99.5, vol=25.0, net=3.0))):
        other = mirrored(world)
        for kind, opposite in (("high", "low"), ("low", "high")):
            mine = world.evaluate(kind)  # type: ignore[arg-type]
            theirs = other.evaluate(opposite)  # type: ignore[arg-type]
            assert [(v.hit, v.reason) for v in mine.values()] == [
                (v.hit, v.reason) for v in theirs.values()
            ]


def test_top_conditions_do_not_hold_on_the_low_side() -> None:
    values = TOP.evaluate("low")
    same_both_sides = {"X2", "X7", "X10", "X11"}
    assert {cid for cid, v in values.items() if v.hit} == same_both_sides


@pytest.mark.parametrize(("high", "hit"), [(101.0, False), (101.01, True), (100.5, False)])
def test_x1_needs_a_strictly_new_extreme(high: float, hit: bool) -> None:
    value = _with_last(candle(1, high=high)).evaluate()["X1"]
    assert value.hit is hit
    assert value.value == pytest.approx((high / 101.0 - 1) * 100)


def test_x1_only_looks_at_the_last_twelve_bars() -> None:
    last = candle(1, high=102.0)
    old_peak = [candle(k, high=500.0) if k == 13 else candle(k) for k in range(260, 1, -1)]
    assert World((*old_peak, last)).evaluate()["X1"].hit is True
    peak = [candle(k, high=500.0) if k == 12 else candle(k) for k in range(260, 1, -1)]
    assert World((*peak, last)).evaluate()["X1"].hit is False


@pytest.mark.parametrize(("vol", "hit"), [(20.0, True), (19.9, False)])
def test_x2_compares_with_the_average_before_this_bar(vol: float, hit: bool) -> None:
    value = _with_last(candle(1, vol=vol)).evaluate()["X2"]
    assert value.hit is hit
    assert value.value == pytest.approx(vol / 10)


def test_x3_uses_a_body_floor_from_atr() -> None:
    # 实体为 0：分母取 0.05 × ATR14。ATR 从 2 走到 (2 × 13 + 3) ÷ 14。
    atr = (2 * 13 + 3) / 14
    value = _with_last(candle(1, open_=100.0, close=100.0, high=102.0, low=99.0)).evaluate()["X3"]
    assert value.hit is True
    assert value.value == pytest.approx(2 / (0.05 * atr))
    small = _with_last(candle(1, open_=100.0, close=102.0, high=104.9, low=100.0)).evaluate()["X3"]
    assert small.hit is False
    assert small.value == pytest.approx(1.45)


def test_x4_sign_of_net_taker_volume() -> None:
    assert _with_last(candle(1, net=-0.1)).evaluate("high")["X4"].hit is True
    assert _with_last(candle(1, net=0.0)).evaluate("high")["X4"].hit is False
    assert _with_last(candle(1, net=0.0)).evaluate("low")["X4"].hit is False
    assert _with_last(candle(1, net=0.1)).evaluate("low")["X4"].hit is True
    lost = _with_last(candle(1, net=None)).evaluate()["X4"]
    assert (lost.hit, lost.value, lost.reason) == (None, None, "no_data")


def test_x5_reads_only_the_point_of_this_cell() -> None:
    assert _with_points(div=(point(T, 0.0),)).evaluate()["X5"].hit is False
    old = _with_points(div=(point(T - H4, -1.0),)).evaluate()["X5"]
    assert (old.hit, old.reason) == (None, "stale_input")
    assert _with_points(div=()).evaluate()["X5"].reason == "no_data"


@pytest.mark.parametrize(
    ("norms", "cid", "hit", "value"),
    [
        ({"F_zspot_4h": -0.5}, "X6", True, -1.5),
        ({"F_zspot_4h": -0.49}, "X6", False, -1.47),
        ({"P_funding_8h": 0.8}, "X8", True, 90.0),
        ({"P_funding_8h": 0.78}, "X8", False, 89.0),
        ({"P_basis_z30": 2.0}, "X9", True, 2.0),
        ({"P_basis_z30": 1.99}, "X9", False, 1.99),
        ({"P_basis_z30": 4.2}, "X9", True, 4.2),
        ({"O_dvol_chg_24h": 0.7}, "X11", True, 2.1),
        ({"O_dvol_chg_24h": -0.9}, "X11", False, -2.7),
    ],
)
def test_panel_conditions(norms: dict[str, float], cid: str, hit: bool, value: float) -> None:
    got = replace(TOP, row=panel(**norms)).evaluate()[cid]  # type: ignore[index]
    assert got.hit is hit
    assert got.value == pytest.approx(value)


def test_panel_conditions_keep_the_original_reason() -> None:
    row = PanelRow("BTC", T, True, "factors-v1", (
        factor("F_zspot_4h", norm=None, reason="short_baseline"),
        factor("P_basis_z30", raw=None, norm=None, reason="low_coverage"),
    ))  # fmt: skip
    values = replace(TOP, row=row).evaluate()
    assert values["X6"].reason == "short_baseline"
    assert values["X9"].reason == "low_coverage"
    assert values["X8"].reason == values["X11"].reason == "no_data"
    without_row = replace(TOP, row=None).evaluate()
    assert {c: without_row[c].reason for c in ("X6", "X8", "X9", "X11")} == dict.fromkeys(
        ("X6", "X8", "X9", "X11"), "no_data"
    )
    assert without_row["X2"].hit is True


def test_z_clip_matches_the_factor_rules() -> None:
    specs = load_factor_set().by_id()
    assert {specs[i].norm.clip for i in ("F_zspot_4h", "O_dvol_chg_24h")} == {Z_CLIP}
    assert specs["P_funding_8h"].norm.method == "pctile"
    assert specs["P_basis_z30"].raw_unit == "z"


def test_x7_percentile_among_all_recent_changes() -> None:
    def drop_at(k: int) -> float:
        # 过去 180 格里每 20 格有一格跌 3%：第 9–10 大的降幅大约落在 P95。
        return -0.03 if k % 20 == 7 else 0.001

    big = _with_points(oi=oi_points(lambda k: -0.04 if k == 0 else drop_at(k))).evaluate()["X7"]
    assert big.hit is True
    assert big.value == pytest.approx(100.0)
    small = _with_points(oi=oi_points(lambda k: -0.02 if k == 0 else drop_at(k))).evaluate()["X7"]
    assert small.hit is True
    assert small.value == pytest.approx(95.0, abs=0.6)
    # 所有时候都在跌，当前跌得最少：分位很低。
    calm = _with_points(oi=oi_points(lambda k: -0.001 if k == 0 else -0.01)).evaluate()["X7"]
    assert calm.hit is False
    assert calm.value == pytest.approx(0.0)


def test_x7_needs_an_actual_fall() -> None:
    rising = _with_points(oi=oi_points(lambda k: 0.001 if k == 0 else 0.02)).evaluate()["X7"]
    assert rising.value == pytest.approx(100.0)
    assert rising.hit is False, "OI 在涨，涨得慢不算骤降"


@pytest.mark.parametrize(
    ("points", "reason"),
    [
        ((), "no_data"),
        (oi_points(lambda _k: 0.0, cells=60), "short_baseline"),
        (oi_points(lambda _k: 0.0)[:-1], "stale_input"),
        ((*oi_points(lambda _k: 0.0)[:-2], oi_points(lambda _k: 0.0)[-1]), "low_coverage"),
    ],
)
def test_x7_missing_reasons(points: tuple[Point, ...], reason: Reason) -> None:
    got = _with_points(oi=points).evaluate()["X7"]
    assert (got.hit, got.value, got.reason) == (None, None, reason)


@pytest.mark.parametrize(("dist", "hit"), [(0.25, True), (0.26, False)])
def test_x10_distance_to_structure(dist: float, hit: bool) -> None:
    world = _with_points(edge=(point(T, dist),))
    assert (world.evaluate("high")["X10"].hit, world.evaluate("low")["X10"].hit) == (hit, hit)


def _liq(long_usd: float, short_usd: float, base: float = 50.0, **kw: int) -> World:
    series = {
        f"liq_{side}_usd:{venue}": liq_points(value, base, **kw)
        for venue in ("binance", "bybit")
        for side, value in (("long", long_usd), ("short", short_usd))
    }
    return replace(TOP, points={**TOP.points, **series})


def test_x12_burst_and_side_share() -> None:
    hit = _liq(60.0, 240.0).evaluate("high")["X12"]
    assert hit.hit is True
    assert hit.value == pytest.approx(3.0)
    assert _liq(60.0, 239.0).evaluate("high")["X12"].hit is False
    # 放量够了但多空各半：不算空头被清。
    assert _liq(300.0, 300.0).evaluate("high")["X12"].hit is False
    assert _liq(240.0, 60.0).evaluate("high")["X12"].hit is False
    assert _liq(240.0, 60.0).evaluate("low")["X12"].hit is True


def test_x12_quiet_window_is_a_real_zero() -> None:
    quiet = _liq(0.0, 0.0).evaluate()["X12"]
    assert (quiet.hit, quiet.value, quiet.reason) == (False, 0.0, None)
    assert _liq(5.0, 5.0, base=0.0).evaluate()["X12"].reason == "zero_dispersion"


def test_x12_missing_reasons() -> None:
    assert _liq(1.0, 1.0, days=2).evaluate()["X12"].reason == "short_baseline"
    assert _liq(1.0, 1.0, skip=60).evaluate()["X12"].reason == "low_coverage"
    none = replace(TOP, points={k: v for k, v in TOP.points.items() if k != "liq_short_usd:bybit"})
    assert none.evaluate()["X12"].reason == "no_data"


def test_bar_conditions_without_usable_bars() -> None:
    def reasons(world: World) -> set[str | None]:
        return {world.evaluate()[c].reason for c in ("X1", "X2", "X3", "X4")}

    assert reasons(World(())) == {"no_data"}
    assert reasons(World(TOP.bars[:-1])) == {"stale_input"}
    assert reasons(World((*TOP.bars[:-1], replace(TOP.bars[-1], coverage=0.5)))) == {"low_coverage"}


def test_gaps_in_the_history() -> None:
    gap = World(tuple(b for b in TOP.bars if b.open_ms != T - 6 * H4)).evaluate()
    assert gap["X1"].reason == "low_coverage", "12 根里缺一根就判不了新高"
    assert gap["X3"].reason == "low_coverage", "ATR 要一段连续的条"
    assert gap["X2"].hit is True, "均量少一根不影响"
    short = World(TOP.bars[-40:]).evaluate()
    assert (short["X1"].hit, short["X2"].reason) == (True, "short_baseline")
    dead = World((*(replace(b, vol_base=0.0, buy_base=0.0, sell_base=0.0) for b in TOP.bars[:-1]),
                  TOP.bars[-1])).evaluate()  # fmt: skip
    assert dead["X2"].reason == "zero_dispersion"
    still = World(tuple(candle(k, high=100.0, low=100.0) for k in range(260, 0, -1))).evaluate()
    assert still["X3"].reason == "zero_dispersion"


def test_quality_params_can_be_set_in_the_rules_file() -> None:
    data = RULES.model_dump(mode="json")
    data["conditions"][1]["params"]["min_base_share"] = 0.1
    rules = parse_pivot_rules(data)
    assert World(TOP.bars[-40:]).evaluate(rules=rules)["X2"].hit is True


def test_a_missing_required_param_is_a_rules_error() -> None:
    data = RULES.model_dump(mode="json")
    del data["conditions"][1]["params"]["vol_rel_gte"]
    with pytest.raises(RulesError, match="vol_rel_gte"):
        TOP.evaluate(rules=parse_pivot_rules(data))


def test_count_params_must_be_positive_integers() -> None:
    data = RULES.model_dump(mode="json")
    data["conditions"][6]["params"]["change_h"] = 0.5
    with pytest.raises(RulesError, match="正整数"):
        TOP.evaluate(rules=parse_pivot_rules(data))


def test_inputs_must_belong_to_the_same_cell() -> None:
    reader = AsOf(TOP.reader(), T + HOUR_MS, strict=True)
    with pytest.raises(ValueError, match="截止时刻"):
        evaluate_conditions(reader, BAR_MS, "high", TOP.row, RULES)
    assert TOP.row is not None
    other = replace(TOP, row=replace(TOP.row, ts_ms=T - H4))
    with pytest.raises(ValueError, match="面板"):
        other.evaluate()
    with pytest.raises(ValueError, match="4H"):
        evaluate_conditions(AsOf(TOP.reader(), T, strict=True), BAR_MS + 1, "high", None, RULES)


def test_future_data_never_leaks_in() -> None:
    """防未来函数：把 T 之后接上极端假数据，结果逐位相同；`strict` 下也没有越界请求。"""
    poison_bars = tuple(
        replace(candle(1, end_ms=T + n * H4), high=1e9, low=1e-3, vol_base=1e12, buy_base=1e12,
                sell_base=0.0) for n in range(1, 4)
    )  # fmt: skip
    poison: Mapping[str, tuple[Point, ...]] = {
        name: (*series, point(T + 1, -1e12), point(T + H4, 1e12))
        for name, series in TOP.points.items()
    }
    dirty = FakeReader("BTC", {PERP_4H: (*TOP.bars, *poison_bars)}, poison)
    for kind in ("high", "low"):
        seen = evaluate_conditions(AsOf(dirty, T, strict=True), BAR_MS, kind, TOP.row, RULES)
        assert seen == tuple(TOP.evaluate(kind).values())
