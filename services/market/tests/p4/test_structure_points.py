"""P2 一步输出 → `p2.*` 序列：各序列的取值定义、缺项不写、随时刻变化的量按整点重算。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import samples
from contract.samples.data import GENERATED_MS
from market.domain_p2 import Divergence, Trap
from market.p4.structure_points import GridInputs, structure_points
from market.rules.structure_model import StructureRules
from market.runtime.p2.step import StepOutput
from quant.factors.metrics import BREAKOUT_STATES, METRICS, WAVE_PHASES, metric_spec

from .helpers import HOUR, MIN

H = GENERATED_MS // HOUR * HOUR
RANGE = samples.build_range_block()
PIVOTS = samples.build_pivots_block()
OI = {"binance": 60_000.0, "bybit": 30_000.0, "okx": 10_000.0}


def step(**changes: Any) -> StepOutput:
    base = StepOutput(
        now_ms=H + 30_000, price=1.0, range_4h=RANGE.range_4h, range_1h=RANGE.range_1h,
        wave=RANGE.wave, pivots=PIVOTS, divergences=(), traps=(),
    )  # fmt: skip
    return replace(base, **changes)


def grid(price: float | None = 97_000.0, **changes: Any) -> GridInputs:
    return replace(GridInputs(price, OI), **changes)  # type: ignore[arg-type]


def values(out: StepOutput, inputs: GridInputs, rules: StructureRules) -> dict[str, Any]:
    points = structure_points(out, H, inputs, rules)
    for name, (point,) in points.items():
        assert (point.ts_ms, point.avail_ms) == (H, H)
        assert (metric_spec(name).kind == "text") == (point.value is None)
    return {name: p.text if p.value is None else p.value for name, (p,) in points.items()}


def broken(brk_ago_h: float, **changes: Any) -> StepOutput:
    """4H 在破位后流程里：借样例的 1H 视图（无箱体、带破位跟踪）当 4H 用。"""
    info = RANGE.range_1h
    assert info.breakout is not None
    brk = info.breakout.model_copy(update={"brk_ms": H - round(brk_ago_h * HOUR), **changes})
    wave = RANGE.wave.wave.model_copy(update={"phase": 3, "phase_code": "breakout", "dir": brk.dir})
    return step(
        range_4h=info.model_copy(update={"breakout": brk}),
        wave=RANGE.wave.model_copy(update={"wave": wave, "breakout": brk}),
    )


def divergence(direction: int, detected_h: float, verdict: str = "pending") -> Divergence:
    detected = H - round(detected_h * HOUR)
    return Divergence(
        f"k:{detected}", "bullish" if direction == 1 else "bearish", direction,  # type: ignore[arg-type]
        0, 1.0, 0.0, 0, 1.0, 0.0, detected, None, verdict, detected, detected + 6 * HOUR,  # type: ignore[arg-type]
    )  # fmt: skip


def trap(side: str, oi: float, status: str = "trapped") -> Trap:
    return Trap(f"binance:{side}:{oi}", "binance", side, 0, H, 1.0, 2.0, oi, 1.0, 1.0, None,  # type: ignore[arg-type]
                None, status, H, None, H + 72 * HOUR)  # type: ignore[arg-type]  # fmt: skip


def test_every_registered_p2_series_can_be_produced(structure_rules: StructureRules) -> None:
    got = values(step(), grid(), structure_rules)
    expected = {spec.name for spec in METRICS if spec.name.startswith("p2.")}
    available = {f"p2.booster.{b.id}" for b in RANGE.wave.boosters if b.available}
    missing = {name for name in expected if name.startswith("p2.booster.")} - available
    assert set(got) == expected - missing


def test_box_position_age_and_distance_are_taken_at_the_grid(
    structure_rules: StructureRules,
) -> None:
    box = RANGE.range_4h
    assert box.high is not None
    assert box.low is not None
    assert box.start_ms is not None
    assert box.duration_stats.median_h is not None
    price = box.low + 0.25 * (box.high - box.low)
    got = values(step(price=1.0), grid(price), structure_rules)  # 步进时的现价不参与
    assert got["p2.range4h.in_range"] == 1.0
    assert got["p2.range4h.pos_pct"] == pytest.approx(25.0)
    age_h = (H - box.start_ms) / HOUR
    assert got["p2.range4h.age_rel"] == pytest.approx(age_h / box.duration_stats.median_h)
    atr = PIVOTS.levels[0].unit_usd
    assert atr is not None
    assert got["p2.range4h.edge_dist_atr"] == pytest.approx((price - box.low) / atr)
    assert got["p2.breakout4h.state"] == "none"
    assert got["p2.wave.phase"] in WAVE_PHASES


def test_distance_uses_targets_beyond_the_box(structure_rules: StructureRules) -> None:
    box, atr = RANGE.range_4h, PIVOTS.levels[0].unit_usd
    assert box.high is not None
    assert box.low is not None
    assert atr is not None
    tp1 = box.high + 0.75 * (box.high - box.low)
    got = values(step(), grid(tp1 + 10), structure_rules)
    assert got["p2.range4h.edge_dist_atr"] == pytest.approx(10 / atr)


def test_missing_price_or_history_leaves_those_series_out(structure_rules: StructureRules) -> None:
    got = values(step(), grid(None), structure_rules)
    assert "p2.range4h.pos_pct" not in got
    assert "p2.range4h.edge_dist_atr" not in got
    assert got["p2.range4h.in_range"] == 1.0
    stats = RANGE.range_4h.duration_stats.model_copy(update={"median_h": None})
    young = step(range_4h=RANGE.range_4h.model_copy(update={"duration_stats": stats}))
    assert "p2.range4h.age_rel" not in values(young, grid(), structure_rules)


@pytest.mark.parametrize(
    ("age_h", "window"), [(7.99, "normal"), (8, "golden"), (24, "golden"), (24.01, "normal")]
)
def test_golden_window_is_judged_at_the_grid(
    structure_rules: StructureRules, age_h: float, window: str
) -> None:
    out = broken(age_h, in_golden_window=window != "golden")  # 块里的值按现在算，不可取
    got = values(out, grid(), structure_rules)
    assert got["p2.breakout4h.state"] == f"up.warm.{window}.active"
    assert got["p2.breakout4h.state"] in BREAKOUT_STATES
    assert got["p2.range4h.in_range"] == 0.0
    assert "p2.range4h.pos_pct" not in got
    assert "p2.range4h.edge_dist_atr" in got


def test_unknown_volume_and_failure_show_in_the_state(structure_rules: StructureRules) -> None:
    out = broken(4, vol_rel=None, vol_tag=None, failed=True)
    assert values(out, grid(), structure_rules)["p2.breakout4h.state"] == "up.na.normal.failed"


def test_no_box_and_no_breakout(structure_rules: StructureRules) -> None:
    idle_phase = RANGE.wave.wave.model_copy(update={"phase": None, "phase_code": None, "dir": 0})
    out = step(
        range_4h=RANGE.range_1h.model_copy(update={"breakout": None}),
        wave=RANGE.wave.model_copy(update={"wave": idle_phase}),
    )
    got = values(out, grid(), structure_rules)
    assert (got["p2.breakout4h.state"], got["p2.wave.phase"]) == ("none", "none")
    assert got["p2.range4h.in_range"] == 0.0
    assert "p2.range4h.edge_dist_atr" not in got


def test_mid_leg_sign_and_cap(structure_rules: StructureRules) -> None:
    def leg(kind: str, retrace: float) -> float:
        mid = PIVOTS.levels[1]
        assert mid.pending is not None
        pending = mid.pending.model_copy(
            update={"kind": kind, "retrace_atr": retrace, "need_atr": 2.0}
        )
        levels = (PIVOTS.levels[0], mid.model_copy(update={"pending": pending}), PIVOTS.levels[2])
        out = step(pivots=PIVOTS.model_copy(update={"levels": levels}))
        found = values(out, grid(), structure_rules)["p2.pivot.mid.leg"]
        assert isinstance(found, float)
        return found

    assert leg("low", 0.5) == 0.25
    assert leg("high", 0.5) == -0.25
    assert leg("high", 9.0) == -1.0


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ((), 0.0),
        ((divergence(-1, 3), divergence(1, 1)), 1.0),
        ((divergence(-1, 6),), 0.0),  # 正好到期
        ((divergence(1, 1, "expired"),), 0.0),
        ((divergence(1, 1, "confirmed"),), 1.0),
    ],
)
def test_active_divergence_direction(
    structure_rules: StructureRules, found: tuple[Divergence, ...], expected: float
) -> None:
    got = values(step(divergences=found), grid(), structure_rules)
    assert got["p2.div.active_dir"] == expected


def test_trapped_share_counts_only_trapped_positions(structure_rules: StructureRules) -> None:
    traps = (trap("short", 3_000), trap("long", 1_000), trap("long", 9_000, "open"))
    out = step(traps=traps)
    assert values(out, grid(), structure_rules)["p2.trap.net_share"] == pytest.approx(0.02)
    assert values(step(), grid(), structure_rules)["p2.trap.net_share"] == 0.0
    two = {k: v for k, v in OI.items() if k != "okx"}
    assert "p2.trap.net_share" not in values(out, grid(oi_base=two), structure_rules)


def test_failed_parts_are_simply_absent(structure_rules: StructureRules) -> None:
    out = step(range_4h=None, wave=None, divergences=None, failed=("structure", "divergence"))
    got = values(out, grid(), structure_rules)
    assert set(got) == {"p2.pivot.mid.leg", "p2.trap.net_share"}


def test_boosters_fed_by_a_lagging_series_are_dropped(structure_rules: StructureRules) -> None:
    def shown(**lag: Any) -> set[str]:
        got = values(step(), grid(**lag), structure_rules)
        return {name.removeprefix("p2.booster.") for name in got if "booster" in name}

    everything = shown()
    assert "E_btc_qqq" not in everything
    assert everything - shown(lagging=frozenset({("binance", "spot")})) == {"F_spot_perp24"}
    assert everything - shown(lagging=frozenset({("okx", "perp")})) == {"V_mkt24h"}


def test_grid_must_be_an_hour_the_step_has_reached(structure_rules: StructureRules) -> None:
    with pytest.raises(ValueError, match="整点"):
        structure_points(step(), H + MIN, grid(), structure_rules)
    with pytest.raises(ValueError, match="整点"):
        structure_points(step(now_ms=H - 1), H, grid(), structure_rules)
