"""因子集第 2 版与 `scorer_v0_2.json`：与第 1 版的差别只有登记过的那几处，得分逐值相同。"""

from __future__ import annotations

import dataclasses
import random
from pathlib import Path
from typing import Any

import pytest

from quant.asof import AsOf
from quant.factors.panel import PanelRow, build_row
from quant.factors.registry import unready
from quant.factors.spec import (
    DEFAULT_FACTORS_FILE,
    BaselineSample,
    FactorSpec,
    FactorValue,
    factors_filename,
    load_factor_set,
    load_factor_set_version,
)
from quant.rules import RulesError, read_rules
from quant.scorer.model import load_scorer
from quant.scorer.score import score_row
from quant.series import DAY_MS, HOUR_MS, OFFICIAL_STEP_MS

from .fakes import FakeReader
from .pose_world import FACTORS_V2, GRID, OFFICIAL, build_world, run, snap

V1 = load_factor_set()
GRADED = {
    "P_oi_chg_4h", "P_oi_chg_24h", "P_oi_to_vol", "S_range_pos_4h", "S_box_age_rel", "S_pivot_leg",
    "S_div_active",
}  # fmt: skip
SEEDED = {"P_oi_chg_4h", "P_oi_chg_24h", "P_oi_to_vol", "E_btc_qqq"}
CHAIN = ("P_hl_magnet", "P_hl_trap_skew", "P_hl_smart_chg", "P_hl_whale_chg", "P_cex_lots_skew",
         "P_hl_coverage")  # fmt: skip
ADDED = {"P_ls_acct", *CHAIN}


def _definition(spec: FactorSpec) -> dict[str, Any]:
    """决定取值的全部内容；级别、能否回灌、说明文字不影响取值。"""
    return spec.model_dump(exclude={"history_class", "seedable", "note"})


def test_the_online_default_is_still_the_first_version() -> None:
    assert DEFAULT_FACTORS_FILE == "factors_v1.json"
    assert V1.factor_set_version == "factors-v1"


def test_v2_only_differs_where_registered() -> None:
    old, new = V1.by_id(), FACTORS_V2.by_id()
    assert new.keys() - old.keys() == ADDED
    assert [i for i in FACTORS_V2.ids if i in old] == list(V1.ids), "相对顺序不变"
    assert all(_definition(new[i]) == _definition(old[i]) for i in old)
    assert {i for i in old if new[i].history_class != old[i].history_class} == GRADED
    assert {i for i in old if new[i].seedable != old[i].seedable} == SEEDED
    assert all(old[i].history_class == "B" and new[i].history_class == "A" for i in GRADED)
    assert all(new[i].seedable for i in SEEDED)


def test_grading_never_promotes_proxies_or_categories() -> None:
    old = V1.by_id()
    promoted = [s for s in FACTORS_V2.factors if s.id in GRADED | {"P_ls_acct"}]
    assert all(s.history_class == "A" and s.parity == "same" and not s.categories for s in promoted)
    remaining = [s for s in FACTORS_V2.factors if s.history_class == "B"]
    assert {s.id for s in remaining if s.id not in old} == set()


def test_new_factors_are_observation_only() -> None:
    specs = FACTORS_V2.by_id()
    assert specs["P_ls_acct"].seedable
    assert specs["P_ls_acct"].params.text("metric") == "ls.acct:bybit"
    for factor_id in ADDED:
        assert specs[factor_id].prior_sign == 0, factor_id
        assert (specs[factor_id].enabled, specs[factor_id].license_cleared) == (True, True)
    for factor_id in CHAIN:
        assert (specs[factor_id].history_class, specs[factor_id].seedable) == ("C", False)
    assert unready(FACTORS_V2) == ()


# ---------------------------------------------------------------- 按版本加载
def test_factor_sets_are_addressed_by_version(tmp_path: Path) -> None:
    assert factors_filename("factors-v2") == "factors_v2.json"
    assert load_factor_set_version("factors-v1") == V1
    for bad in ("factors_v2", "v2", "factors-v", "factors-v1/../x", ""):
        with pytest.raises(RulesError, match="写法不对"):
            load_factor_set_version(bad)
    with pytest.raises(RulesError, match="读不到"):
        load_factor_set_version("factors-v99")
    source = Path(__file__).parents[1] / "src/quant/rules/factors_v1.json"
    (tmp_path / "factors_v3.json").write_bytes(source.read_bytes())
    with pytest.raises(RulesError, match="应为 factors-v3"):
        load_factor_set_version("factors-v3", rules_dir=tmp_path)


# ---------------------------------------------------------------- scorer_v0_2
def test_scorer_v0_2_is_v0_1_bound_to_the_new_set() -> None:
    old, new = read_rules("scorer_v0_1.json"), read_rules("scorer_v0_2.json")
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    assert changed == {"scorer_version", "factor_set_version"}
    assert new["factor_set_version"] == "factors-v2"
    weighted = {w["factor"] for w in new["weights"] if w["weight"]}
    assert not weighted & ADDED, "新增因子一律只观察"


def _random_value(spec: FactorSpec, rng: random.Random, ts_ms: int) -> FactorValue:
    empty = FactorValue(spec.id, spec.version, ts_ms, True, None, None, None, None, 0, 0.0,
                        "no_data", None)  # fmt: skip
    if rng.random() < 0.15:
        return empty
    if spec.categories:
        return dataclasses.replace(empty, cat=rng.choice(spec.categories), reason=None)
    norm = rng.choice([-1.0, 1.0, 0.0, 0.3, 0.6, rng.uniform(-1, 1)])
    return dataclasses.replace(empty, raw=norm * 50, norm=norm, reason=None)


@pytest.mark.parametrize("seed", range(200))
def test_the_same_row_scores_identically_under_both_versions(seed: int) -> None:
    rng, ts_ms = random.Random(seed), 1_000 * OFFICIAL_STEP_MS  # noqa: S311 - 只为造数
    values = tuple(_random_value(spec, rng, ts_ms) for spec in FACTORS_V2.factors)
    known = set(V1.ids)
    old_row = PanelRow("BTC", ts_ms, True, V1.factor_set_version,
                       tuple(v for v in values if v.factor_id in known))  # fmt: skip
    new_row = PanelRow("BTC", ts_ms, True, FACTORS_V2.factor_set_version, values)
    old = score_row(old_row, load_scorer("scorer_v0_1", V1), V1)
    new = score_row(new_row, load_scorer("scorer_v0_2", FACTORS_V2), FACTORS_V2)
    assert old == dataclasses.replace(
        new,
        scorer_version=old.scorer_version,
        config_hash=old.config_hash,
        factor_set_version=old.factor_set_version,
    )


class _Seeded:
    """基线样本固定：两版因子集拿到的是同一批。"""

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> tuple[BaselineSample, ...]:
        first = -(-start_ms // OFFICIAL_STEP_MS) * OFFICIAL_STEP_MS
        return tuple(
            BaselineSample(ts, float(ts // OFFICIAL_STEP_MS % 17), "seed")
            for ts in range(first, end_ms, OFFICIAL_STEP_MS)
        )


# ---------------------------------------------------------------- 链上因子的边界
def _hourly(*values: float, end_ms: int = OFFICIAL) -> tuple[Any, ...]:
    """每小时一个点，最后一个恰好在 `end_ms`。"""
    first = end_ms - (len(values) - 1) * HOUR_MS
    return tuple(snap(first + i * HOUR_MS, v) for i, v in enumerate(values))


def test_net_change_is_a_difference_so_crossing_zero_is_fine() -> None:
    values = [-300.0 + 25 * i for i in range(25)]
    reader = FakeReader(point_series={"hl.smart_net_btc": _hourly(*values)})
    found = run("P_hl_smart_chg", reader, OFFICIAL)
    assert (found.raw, found.coverage, found.as_of_ms) == (600.0, 1.0, OFFICIAL)


def test_net_change_with_only_the_recent_end_is_low_coverage_not_disconnected() -> None:
    reader = FakeReader(point_series={"hl.whale_net_btc": _hourly(1.0, 2.0)})
    assert run("P_hl_whale_chg", reader, OFFICIAL).reason == "low_coverage"


def test_level_ages_out_exactly_past_the_limit() -> None:
    fresh = _hourly(0.5, end_ms=OFFICIAL - HOUR_MS)
    stale = _hourly(0.5, end_ms=OFFICIAL - 2 * HOUR_MS)
    assert run("P_hl_magnet", FakeReader(point_series={"hl.magnet_bias": fresh}),
               OFFICIAL).raw == 0.5  # fmt: skip
    assert run("P_hl_magnet", FakeReader(point_series={"hl.magnet_bias": stale}),
               OFFICIAL).reason == "stale_input"  # fmt: skip


def test_trap_skew_sign_and_empty_market() -> None:
    def skew(longs: float, shorts: float) -> Any:
        return run("P_hl_trap_skew", FakeReader(point_series={
            "hl.underwater_long_usd": _hourly(longs), "hl.underwater_short_usd": _hourly(shorts),
        }), OFFICIAL)  # fmt: skip

    assert skew(1e8, 3e8).raw == 0.5, "被套的空头更多为正"
    assert skew(0.0, 3e8).raw == 1.0
    assert skew(0.0, 0.0).reason == "zero_dispersion"


def test_trap_skew_is_not_connected_only_if_nothing_ever_came() -> None:
    """有一边来过数，来源就是接上了的：缺的那一边按缺数据说，不能说成没接入。"""
    one = FakeReader(point_series={"hl.underwater_long_usd": _hourly(1e8)})
    assert run("P_hl_trap_skew", one, OFFICIAL).reason == "no_data"
    aged = FakeReader(
        point_series={"hl.underwater_long_usd": _hourly(1e8, end_ms=OFFICIAL - DAY_MS)}
    )
    assert run("P_hl_trap_skew", aged, OFFICIAL).reason == "stale_input"
    assert run("P_hl_trap_skew", FakeReader(), OFFICIAL).reason == "not_connected"


def _lots(**sides: tuple[float, float]) -> FakeReader:
    series: dict[str, tuple[Any, ...]] = {}
    for venue, (longs, shorts) in sides.items():
        series[f"cex.lots_long_btc:{venue}"] = _hourly(longs)
        series[f"cex.lots_short_btc:{venue}"] = _hourly(shorts)
    return FakeReader(point_series=series)


def test_lots_skew_pools_quantities_and_needs_two_of_three_venues() -> None:
    both = run("P_cex_lots_skew", _lots(binance=(30.0, 10.0), okx=(10.0, 10.0)), OFFICIAL)
    assert both.raw == pytest.approx(20 / 60)
    assert both.coverage == pytest.approx(2 / 3)
    alone = run("P_cex_lots_skew", _lots(binance=(30.0, 10.0)), OFFICIAL)
    assert alone.reason == "low_coverage"
    assert alone.coverage == pytest.approx(1 / 3)
    assert run("P_cex_lots_skew", FakeReader(), OFFICIAL).reason == "not_connected"
    half = FakeReader(point_series={"cex.lots_long_btc:okx": _hourly(10.0)})
    assert run("P_cex_lots_skew", half, OFFICIAL).reason == "no_data", "来过数就不是没接入"
    flat = _lots(binance=(0.0, 0.0), okx=(0.0, 0.0))
    assert run("P_cex_lots_skew", flat, OFFICIAL).reason == "zero_dispersion"


@pytest.mark.parametrize("t_ms", GRID)
def test_shared_factors_compute_the_same_values_in_both_sets(t_ms: int) -> None:
    reader = AsOf(build_world(), t_ms, strict=True)
    old = {v.factor_id: v for v in build_row(reader, t_ms, V1, _Seeded()).values}
    new = {v.factor_id: v for v in build_row(reader, t_ms, FACTORS_V2, _Seeded()).values}
    assert {i: new[i] for i in old} == old
