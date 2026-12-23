"""衍生品类规则：基差告警档变化、现货主动净量极端。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import pytest

from market.domain_p2 import BarAgg
from market.sentinel.rules.derivatives import basis_extreme, spot_cvd_extreme
from market.sentinel.types import (
    SERIES_PERP_4H,
    SERIES_SPOT_4H,
    Candidate,
    EngineCfg,
    Snapshot,
)

from .factories import DAY, MIN, T0, H, bar, derivatives, snapshot, with_rule

Alert = Literal["none", "regular", "super"]
SLOT = T0 - 4 * H


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


# ---------------------------------------------------------------- basis_extreme
def _basis_snap(alert: Alert, val_pct: float | None = 0.0912, z30: float | None = 2.4) -> Snapshot:
    return snapshot(derivatives=derivatives(alert, val_pct, z30))


def test_basis_entering_the_regular_tier(cfg: EngineCfg) -> None:
    prev, now = _basis_snap("none", 0.05, 1.1), _basis_snap("regular")
    (cand,) = basis_extreme(now, prev, cfg.rule("basis_extreme"))
    assert cand.rule_id == "basis_extreme"
    assert cand.dedup_key == "basis_extreme:regular"
    assert (cand.dir, cand.severity) == (1, "warn")
    assert "基差" in cand.title
    text = _text(cand)
    assert "+0.091%" in text
    assert "+2.40" in text


@pytest.mark.parametrize("before", ["none", "regular"])
def test_basis_reaching_the_super_tier_is_an_alert(cfg: EngineCfg, before: Alert) -> None:
    prev, now = _basis_snap(before), _basis_snap("super", 0.171, 3.9)
    (cand,) = basis_extreme(now, prev, cfg.rule("basis_extreme"))
    assert cand.dedup_key == "basis_extreme:super"
    assert cand.severity == "alert"
    assert "+0.171%" in _text(cand)


def test_negative_basis_points_down(cfg: EngineCfg) -> None:
    prev, now = _basis_snap("none"), _basis_snap("regular", -0.094, -2.6)
    (cand,) = basis_extreme(now, prev, cfg.rule("basis_extreme"))
    assert cand.dir == -1
    text = _text(cand)
    assert "-0.094%" in text
    assert "-2.60" in text


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("regular", "regular"),
        ("super", "super"),
        ("super", "regular"),
        ("regular", "none"),
        ("super", "none"),
        ("none", "none"),
    ],
)
def test_basis_holding_or_easing_stays_quiet(cfg: EngineCfg, before: Alert, after: Alert) -> None:
    got = basis_extreme(_basis_snap(after), _basis_snap(before), cfg.rule("basis_extreme"))
    assert got == []


def test_basis_needs_both_snapshots(cfg: EngineCfg) -> None:
    rule = cfg.rule("basis_extreme")
    hot = _basis_snap("super", 0.171, 3.9)
    assert basis_extreme(hot, None, rule) == []  # 重启时的存量告警档不算新事件
    assert basis_extreme(hot, snapshot(derivatives=None), rule) == []
    assert basis_extreme(snapshot(derivatives=None), hot, rule) == []


# ---------------------------------------------------------------- spot_cvd_extreme
def _flow(
    market: Literal["spot", "perp"],
    last_net: float | None,
    *,
    days: int = 30,
    swing: float = 100.0,
) -> list[BarAgg]:
    """过去 `days` 天同一时段的 4H 条（净量 ±swing 交替：均值 0、标准差 swing）加最后一根。"""
    history = [
        bar("4h", SLOT - d * DAY, net=swing if d % 2 else -swing, vol=1_000.0, market=market)
        for d in reversed(range(1, days + 1))
    ]
    return [*history, bar("4h", SLOT, net=last_net, vol=1_000.0, market=market)]


def _flow_snap(
    spot: Sequence[BarAgg], perp: Sequence[BarAgg] | None = None, ts: int = T0 + MIN
) -> Snapshot:
    series = {SERIES_SPOT_4H: spot}
    if perp is not None:
        series[SERIES_PERP_4H] = perp
    return snapshot(ts, bars=series)


def test_spot_buying_extreme_with_perp_comparison(cfg: EngineCfg) -> None:
    snap = _flow_snap(_flow("spot", 300.0), _flow("perp", 150.0))
    (cand,) = spot_cvd_extreme(snap, None, cfg.rule("spot_cvd_extreme"))
    assert cand.rule_id == "spot_cvd_extreme"
    assert cand.dedup_key == f"spot_cvd_extreme:buy:{SLOT}"
    assert (cand.dir, cand.severity) == (1, "warn")
    assert "现货" in cand.title
    text = _text(cand)
    for part in ("+3.00", "+1.50", "+300 BTC", "+150 BTC", "4 小时", "30"):
        assert part in text, part  # 现货 z、永续 z、两边净量、窗口、基线天数


def test_spot_selling_extreme_points_down(cfg: EngineCfg) -> None:
    snap = _flow_snap(_flow("spot", -320.0), _flow("perp", 40.0))
    (cand,) = spot_cvd_extreme(snap, None, cfg.rule("spot_cvd_extreme"))
    assert cand.dedup_key == f"spot_cvd_extreme:sell:{SLOT}"
    assert cand.dir == -1
    text = _text(cand)
    assert "-3.20" in text
    assert "+0.40" in text


@pytest.mark.parametrize(("net", "fires"), [(250.0, True), (249.0, False), (-250.0, True)])
def test_z_threshold_is_inclusive(cfg: EngineCfg, net: float, fires: bool) -> None:
    got = spot_cvd_extreme(_flow_snap(_flow("spot", net)), None, cfg.rule("spot_cvd_extreme"))
    assert bool(got) is fires


def test_z_threshold_comes_from_the_rule_file(cfg: EngineCfg) -> None:
    strict = with_rule(cfg, "spot_cvd_extreme", params={"abs_z": 3.5})
    snap = _flow_snap(_flow("spot", 300.0))
    assert spot_cvd_extreme(snap, None, strict.rule("spot_cvd_extreme")) == []


def test_baseline_needs_enough_same_slot_days(cfg: EngineCfg) -> None:
    rule = cfg.rule("spot_cvd_extreme")
    # 两两成对保证均值为 0；18 天不足 20 天不判，20 天够了。
    assert spot_cvd_extreme(_flow_snap(_flow("spot", 300.0, days=18)), None, rule) == []
    assert len(spot_cvd_extreme(_flow_snap(_flow("spot", 300.0, days=20)), None, rule)) == 1


def test_bars_without_flow_are_not_guessed(cfg: EngineCfg) -> None:
    rule = cfg.rule("spot_cvd_extreme")
    assert spot_cvd_extreme(_flow_snap(_flow("spot", None)), None, rule) == []
    spotty = _flow("spot", 300.0, days=24)
    holes = [
        bar("4h", b.open_ms, net=None, market="spot") if i < 6 else b for i, b in enumerate(spotty)
    ]
    assert spot_cvd_extreme(_flow_snap(holes), None, rule) == []  # 有净量的只剩 18 天


def test_flat_baseline_gives_no_z(cfg: EngineCfg) -> None:
    flat = _flow("spot", 300.0, swing=0.0)
    assert spot_cvd_extreme(_flow_snap(flat), None, cfg.rule("spot_cvd_extreme")) == []


def test_other_time_slots_do_not_enter_the_baseline(cfg: EngineCfg) -> None:
    spot = _flow("spot", 300.0)
    spot += [bar("4h", SLOT - d * DAY + 8 * H, net=9_000.0, market="spot") for d in range(1, 31)]
    spot.sort(key=lambda b: b.open_ms)
    (cand,) = spot_cvd_extreme(_flow_snap(spot), None, cfg.rule("spot_cvd_extreme"))
    assert "+3.00" in _text(cand)


@pytest.mark.parametrize("perp_days", [0, 10])
def test_perp_side_missing_or_thin_reads_accumulating(cfg: EngineCfg, perp_days: int) -> None:
    perp = _flow("perp", 150.0, days=perp_days) if perp_days else None
    (cand,) = spot_cvd_extreme(
        _flow_snap(_flow("spot", 300.0), perp), None, cfg.rule("spot_cvd_extreme")
    )
    text = _text(cand)
    assert "+3.00" in text
    assert "积累中" in text


def test_stale_or_missing_spot_bars(cfg: EngineCfg) -> None:
    rule, spot = cfg.rule("spot_cvd_extreme"), _flow("spot", 300.0)
    assert len(spot_cvd_extreme(_flow_snap(spot, ts=T0 + 4 * H - 1), None, rule)) == 1
    assert spot_cvd_extreme(_flow_snap(spot, ts=T0 + 4 * H), None, rule) == []
    assert spot_cvd_extreme(snapshot(T0 + MIN), None, rule) == []


def test_spot_flow_does_not_need_a_previous_snapshot(cfg: EngineCfg) -> None:
    snap, rule = (
        _flow_snap(_flow("spot", 300.0), _flow("perp", 150.0)),
        cfg.rule("spot_cvd_extreme"),
    )
    assert spot_cvd_extreme(snap, None, rule) == spot_cvd_extreme(snap, snap, rule)


def test_basis_statistics_still_accumulating(cfg: EngineCfg) -> None:
    block = derivatives("regular")
    young = block.basis.model_copy(
        update={"min24_pct": None, "max24_pct": None, "mean30_pct": None}
    )
    now = snapshot(derivatives=block.model_copy(update={"basis": young}))
    (cand,) = basis_extreme(now, _basis_snap("none"), cfg.rule("basis_extreme"))
    assert _text(cand).count("积累中") >= 2  # 24 小时区间与 30 日均值
    assert "+0.039%" in _text(cand)
