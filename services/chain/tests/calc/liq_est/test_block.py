"""整块组装：参与场所、未校准不出金额、过期降级、已校准的金额、共振与归一。"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from typing import Any

import pytest

from chain.calc.liq_est import (
    CalibrationAttempt,
    CalibrationResult,
    LiqEstState,
    build_liq_est_block,
    initial_liq_est_state,
    step_liq_est,
)
from chain.calc.liq_est.types import LotBook, OiTrack
from chain.domain import CexVenue, LiqMinute
from chain.testing import assert_no_full_address
from contract import (
    LIQ_PROFILES,
    CalibrationStatus,
    LiqEstBlock,
    LiqProfileId,
    PositionSide,
    canonical_json,
)

from .helpers import DAY, MIN, MMR, OI, RULES, START_MS, book_usd, liq_inputs, random_buckets

DAYS = 26
NOW = START_MS + DAYS * DAY


@pytest.fixture(scope="module")
def state() -> LiqEstState:
    """三所 26 天历史（major 档要 24 天才够格）。"""
    buckets = random_buckets(DAYS * 288, 31, venues=("binance", "bybit", "okx"))
    return step_liq_est(initial_liq_est_state(RULES), buckets, MMR, RULES)


@pytest.fixture(scope="module")
def price(state: LiqEstState) -> float:
    return (
        random_buckets(DAYS * 288, 31, venues=("binance", "bybit", "okx"))[-1].minutes[-1].typical
    )


def _minutes() -> tuple[LiqMinute, ...]:
    return tuple(
        LiqMinute(venue, "BTC", NOW - i * MIN, 1_000.0, 2_000.0, True, venue == "binance")
        for i in range(72 * 60, 0, -1)
        for venue in ("binance", "bybit")
    )


def _result(**changes: Any) -> CalibrationResult:
    weights = tuple(
        (name, tuple((t.lev, 1 / len(rule.leverage)) for t in rule.leverage))
        for name, rule in RULES.profiles.items()
    )
    discounts: tuple[tuple[CexVenue, float], ...] = (("binance", 0.1), ("bybit", 0.5))
    fields: dict[str, Any] = {
        "status": "calibrated", "rule_version": RULES.rule_version, "as_of_ms": NOW - DAY,
        "days": 40, "lift": 1.812345, "spearman": 0.456789, "discounts": discounts,
        "weights": weights, "half_life_h": 336, "taker_clip": (0.3, 0.7), "noise_oi_pct": 0.02,
        "reasons": (), **changes,
    }  # fmt: skip
    return CalibrationResult(**fields)


def _block(
    state: LiqEstState | None, price: float | None, result: CalibrationResult | None = None,
    **extra: Any,
) -> LiqEstBlock:  # fmt: skip
    extra = {"now_ms": NOW, "liq_minutes": _minutes(), **extra}
    return build_liq_est_block(liq_inputs(state, price, calibration=result, **extra), RULES)


def _amounts(block: LiqEstBlock) -> list[float | None]:
    return [b.amount_m for p in block.profiles for b in p.bands] + [
        s.model_usd_m for s in block.swept
    ]


def test_block_shape(state: LiqEstState, price: float) -> None:
    block = _block(state, price)
    assert [p.id for p in block.profiles] == list(LIQ_PROFILES)
    assert [(p.window_h, p.half_life_h) for p in block.profiles] == [(72, 72), (720, 336)]
    assert block.venues_used == ("binance", "bybit", "okx")
    assert [(m.venue, m.mmr) for m in block.profiles[0].mmr] == list(MMR.items())
    assert (block.as_of_ms, block.price) == (NOW, price)
    assert [u.id for u in block.unavailable] == ["defi_liq"]
    assert block.model_share_pct is not None
    assert 0 < block.model_share_pct <= 100
    for profile in block.profiles:
        assert profile.bands
        for side in ("long", "short"):
            assert 0 < sum(1 for b in profile.bands if b.side == side) <= 5
        assert all((b.px_lo < price) is (b.side == "long") for b in profile.bands)
        assert max(max(b.long_rel, b.short_rel) for b in profile.bins) == 100
        assert all(abs(b.px / price - 1) < 0.155 for b in profile.bins)
    assert_no_full_address(block)


def test_strongest_band_is_the_peak_of_the_whole_map(state: LiqEstState, price: float) -> None:
    for profile in _block(state, price).profiles:
        assert max(b.rel for b in profile.bands) == 100


@pytest.mark.parametrize(
    "result",
    [
        None,
        _result(status="uncalibrated", reasons=("不足 30 天",)),
        _result(status="stale"),
        _result(rule_version="liq-est-rules-v0"),
        _result(as_of_ms=NOW - 46 * DAY),
    ],
    ids=["never-run", "uncalibrated", "stale", "other-rules", "too-old"],
)
def test_no_dollar_amount_unless_calibrated(
    state: LiqEstState, price: float, result: CalibrationResult | None
) -> None:
    block = _block(state, price, result)
    expected: CalibrationStatus = (
        "uncalibrated" if result is None or result.status == "uncalibrated" else "stale"
    )
    assert block.calibration.status == expected
    assert block.swept
    assert set(_amounts(block)) == {None}
    assert block.disclaimer == RULES.disclaimer
    # 相对图形也必须按先验权重来，不能混进没有过关的拟合值。
    baseline = _block(state, price)
    assert (block.profiles, block.swept) == (baseline.profiles, baseline.swept)
    dumped = json.loads(canonical_json(block))
    keys = {key for p in dumped["profiles"] for b in p["bands"] for key in b if b[key] is not None}
    assert "amount_m" not in keys


def test_calibrated_amounts_use_fitted_weights_and_discounts(
    state: LiqEstState, price: float
) -> None:
    block = _block(state, price, _result())
    assert block.calibration.status == "calibrated"
    assert (block.calibration.lift, block.calibration.spearman) == (1.8123, 0.4568)
    assert (block.calibration.days, block.calibration.as_of_ms) == (40, NOW - DAY)
    assert block.disclaimer == RULES.disclaimer_calibrated
    assert None not in _amounts(block)
    discount = {"binance": 0.1, "bybit": 0.5, "okx": 0.5}  # okx 没有自己的强平数据，沿用拟合场所
    for profile in block.profiles:
        count = len(profile.leverage)
        assert [tier.w for tier in profile.leverage] == [1 / count] * count
        for band in profile.bands:
            lo, hi = round(band.px_lo / 50), round(band.px_hi / 50)
            expected = math.fsum(
                usd * book.scale * discount[book.venue] / count
                for book in state.books
                if (book.profile, book.side) == (profile.id, band.side)
                for index, _, _, usd in book.cells
                if lo <= index < hi
            )
            assert band.amount_m == pytest.approx(expected / 1e6, abs=1e-4)


def test_each_profile_uses_its_own_discounts(state: LiqEstState, price: float) -> None:
    base = _block(state, price, _result())
    doubled: tuple[tuple[CexVenue, float], ...] = (("binance", 0.2), ("bybit", 1.0))
    block = _block(state, price, _result(profile_discounts=(("short", doubled),)))
    assert block.profiles[1] == base.profiles[1]
    for new, old in zip(block.profiles[0].bands, base.profiles[0].bands, strict=True):
        assert new.amount_m == pytest.approx((old.amount_m or 0) * 2, abs=2e-4)


def _attempt(**changes: Any) -> CalibrationAttempt:
    fields: dict[str, Any] = {
        "rule_version": RULES.rule_version, "last_try_ms": NOW - DAY, "days": 1.4,
        "volatile_days": 1, "blocked_by": ("days", "volatile_days"),
    }  # fmt: skip
    return CalibrationAttempt(**{**fields, **changes})


def test_progress_is_shown_while_data_accumulates(state: LiqEstState, price: float) -> None:
    calibration = _block(state, price, attempt=_attempt()).calibration
    progress = calibration.progress
    assert calibration.status == "uncalibrated"
    assert progress is not None
    assert (progress.days, progress.days_need) == (1.4, 30)
    assert (progress.volatile_days, progress.volatile_days_need) == (1, 5)
    assert (progress.last_try_ms, progress.blocked_by) == (NOW - DAY, ("days", "volatile_days"))


def test_a_failed_retry_does_not_block_a_result_still_in_use(
    state: LiqEstState, price: float
) -> None:
    """契约不许「已校准」与「没通过的原因」同时出现，否则整个块发不出去。"""
    failed = _attempt(days=40.0, blocked_by=("lift",))
    kept = _block(state, price, _result(), attempt=failed).calibration
    assert kept.status == "calibrated"
    assert kept.progress is not None
    assert (kept.progress.days, kept.progress.blocked_by) == (40.0, ())
    stale = _block(state, price, _result(as_of_ms=NOW - 46 * DAY), attempt=failed).calibration
    assert stale.status == "stale"
    assert stale.progress is not None
    assert stale.progress.blocked_by == ("lift",)


def test_progress_under_other_rules_is_not_shown(state: LiqEstState, price: float) -> None:
    """门槛可能换过：旧规则下的「没通过」不能配上新规则的门槛。"""
    assert _block(state, price).calibration.progress is None
    other = _attempt(rule_version="liq-est-rules-v0")
    assert _block(state, price, attempt=other).calibration.progress is None


def test_share_ignores_calibration(state: LiqEstState, price: float) -> None:
    plain, fitted = _block(state, price), _block(state, price, _result())
    assert plain.model_share_pct == fitted.model_share_pct
    expected = book_usd(state.books, "major") / (3 * OI * price) * 100
    assert plain.model_share_pct == pytest.approx(expected, abs=0.01)


def test_no_state_or_no_price(state: LiqEstState, price: float) -> None:
    empty = _block(None, price)
    assert (empty.venues_used, empty.swept, empty.model_share_pct) == ((), (), None)
    assert not any(p.bands or p.bins or p.mmr for p in empty.profiles)
    assert empty.as_of_ms == NOW
    fresh = _block(initial_liq_est_state(RULES), price)
    assert (fresh.as_of_ms, fresh.venues_used) == (NOW, ())
    blind = _block(state, None)
    assert blind.venues_used == ("binance", "bybit", "okx")
    assert blind.model_share_pct is None
    assert not any(p.bands or p.bins for p in blind.profiles)


def test_missing_oi_gives_no_share(state: LiqEstState, price: float) -> None:
    assert _block(state, price, oi_base={"binance": OI}).model_share_pct is None
    zero = dict.fromkeys(("binance", "bybit", "okx"), 0.0)
    assert _block(state, price, oi_base=zero).model_share_pct is None


def _short_history(state: LiqEstState, venue: CexVenue, ratio: float) -> LiqEstState:
    """把某所 major 档的 OI 桶数改成应有数量的 `ratio`。"""
    tracks = tuple(
        OiTrack(t.profile, t.venue, ((t.counts[-1][0], round(720 * 12 * ratio)),))
        if (t.profile, t.venue) == ("major", venue)
        else t
        for t in state.tracks
    )
    return replace(state, tracks=tracks)


def test_venue_without_enough_history_is_left_out(state: LiqEstState, price: float) -> None:
    block = _block(_short_history(state, "okx", 0.79), price)
    short, major = block.profiles
    assert [m.venue for m in short.mmr] == ["binance", "bybit", "okx"]
    assert [m.venue for m in major.mmr] == ["binance", "bybit"]
    assert block.venues_used == ("binance", "bybit", "okx")
    without = replace(state, books=tuple(b for b in state.books if b.venue != "okx"))
    assert major.bands == _block(without, price).profiles[1].bands
    assert _block(_short_history(state, "okx", 0.8), price) == _block(state, price)


def test_warming_model_is_empty(price: float) -> None:
    buckets = random_buckets(2 * 288, 32)
    young = step_liq_est(initial_liq_est_state(RULES), buckets, MMR, RULES)
    block = _block(young, price)
    assert (block.venues_used, block.swept) == ((), ())
    assert all(p.bands == () for p in block.profiles)


def _hand_state(cells: dict[LiqProfileId, dict[int, float]]) -> LiqEstState:
    """手工摆放的在场账本（只有多头、币安、25×）。"""
    side: PositionSide = "long"
    books = tuple(
        LotBook(
            name, "binance", side, 25, 1.0, sum(values.values()),
            tuple((index, 0, index * 50.0, usd) for index, usd in sorted(values.items())),
        )
        for name, values in cells.items()
    )  # fmt: skip
    tracks = tuple(OiTrack(name, "binance", ((0, 10_000),)) for name in LIQ_PROFILES)
    return LiqEstState(RULES.rule_version, NOW, (), books, tracks)


def test_resonance_needs_both_profiles_in_the_same_wide_bin() -> None:
    noise = {1_755 + 10 * i: 1.0 + i / 100 for i in range(20)}
    here, there = {1_900: 500.0}, {1_920: 500.0}
    both = _block(_hand_state({"short": noise | here, "major": noise | here | there}), 100_000.0)
    flags = [
        {b.px_lo: b.resonance for b in p.bands if b.rel > 50} for p in both.profiles
    ]  # fmt: skip
    assert flags[0] == {94_950.0: True}
    assert flags[1] == {94_950.0: True, 95_950.0: False}


def test_bins_are_summed_then_rescaled() -> None:
    cells = {1_900: 10.0, 1_901: 20.0, 1_904: 30.0, 1_905: 15.0, 1_600: 99.0}
    block = _block(_hand_state({"short": cells, "major": cells}), 100_000.0)
    assert [(b.px, b.long_rel, b.short_rel) for b in block.profiles[0].bins] == [
        (95_000.0, 100.0, 0.0),
        (95_250.0, 25.0, 0.0),
    ]


# ---------------------------------------------------------------- 断更与现价一侧
def test_lagging_venue_is_left_out_with_a_reason(state: LiqEstState, price: float) -> None:
    full = _block(state, price)
    assert full.venues_used == ("binance", "bybit", "okx")
    partial = _block(state, price, lagging=("okx",))
    assert partial.venues_used == ("binance", "bybit")
    assert [item.id for item in partial.unavailable][-1] == "venue_stale:okx"
    assert all("okx" not in [m.venue for m in profile.mmr] for profile in partial.profiles)


def test_bands_and_bins_stay_on_the_right_side_of_the_price(
    state: LiqEstState, price: float
) -> None:
    """现价跳到仓位的另一侧（例如断更期间）：多头强平只画在下方、空头只画在上方。"""
    width, out = RULES.bands.model_bin_usd, RULES.bands.out_bin_usd
    for moved in (price * 0.95, price, price * 1.05):
        block = _block(state, moved)
        for profile in block.profiles:
            assert profile.bands
            for band in profile.bands:
                if band.side == "long":
                    assert band.px_hi <= moved + width
                else:
                    assert band.px_lo >= moved - width
            for item in profile.bins:
                assert item.px <= moved or item.long_rel == 0
                assert item.px + out >= moved or item.short_rel == 0
