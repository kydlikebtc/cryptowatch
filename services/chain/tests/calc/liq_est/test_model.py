"""模型推进：与逐 lot 实现对拍、手算用例、平仓分母、OI 上限、窗口、前缀与重放一致性。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise

import pytest

from chain.calc.liq_est import (
    Bucket5m,
    LiqEstState,
    build_liq_est_block,
    initial_liq_est_state,
    step_liq_est,
)
from chain.calc.liq_est._engine import Engine
from chain.calc.state_codec import dump_state, load_state
from contract import LiqProfileId, PositionSide

from .helpers import (
    DAY,
    HOUR,
    MMR,
    OI,
    PRICE,
    RULES,
    START_MS,
    STEP,
    NaiveModel,
    book_usd,
    bucket,
    liq_inputs,
    random_buckets,
)

EMPTY = initial_liq_est_state(RULES)
WEIGHTS = {name: {t.lev: t.w for t in rule.leverage} for name, rule in RULES.profiles.items()}
SIDES: tuple[PositionSide, ...] = ("long", "short")
PROFILES: tuple[LiqProfileId, ...] = ("short", "major")


def _step(state: LiqEstState, *buckets: Bucket5m) -> LiqEstState:
    return step_liq_est(state, buckets, MMR, RULES)


def test_opening_splits_by_taker_share_and_leverage() -> None:
    state = _step(EMPTY, bucket(0, 1_000.0, share=0.6))
    for profile in PROFILES:
        for side, share in (("long", 0.6), ("short", 0.4)):
            for tier in RULES.profiles[profile].leverage:
                (book,) = [b for b in state.books
                           if (b.profile, b.side, b.lev) == (profile, side, tier.lev)]  # fmt: skip
                sign = -1 if side == "long" else 1
                price = PRICE * (1 + sign / tier.lev) / (1 + sign * 0.004)
                ((index, _, cell_price, _),) = book.cells
                assert cell_price == pytest.approx(price)
                assert index == math.floor(price / 50)
                assert book.total_usd == pytest.approx(1_000 * share * price)


@pytest.mark.parametrize(
    ("share", "long_part"), [(0.95, 0.7), (0.05, 0.3), (None, 0.5), (0.5, 0.5)]
)
def test_taker_share_is_clipped(share: float | None, long_part: float) -> None:
    state = _step(EMPTY, bucket(0, 1_000.0, share=share))
    longs = [b for b in state.books if (b.profile, b.side, b.lev) == ("major", "long", 10)]
    price = PRICE * 0.9 / 0.996
    assert longs[0].total_usd == pytest.approx(1_000 * long_part * price)


def test_liquidation_distance_matches_the_documented_scale() -> None:
    state = _step(EMPTY, bucket(0, 1_000.0))
    distance = {
        b.lev: (1 - b.cells[0][2] / PRICE) * 100
        for b in state.books
        if (b.profile, b.side) == ("major", "long")
    }
    assert distance == pytest.approx({100: 0.6, 50: 1.6, 25: 3.6, 10: 9.6, 5: 19.7}, abs=0.05)


@pytest.mark.parametrize(
    ("d_oi", "opens"), [(10.0, True), (9.99, False), (-9.99, False)]
)  # fmt: skip
def test_noise_floor(d_oi: float, opens: bool) -> None:
    state = _step(EMPTY, bucket(0, d_oi, oi_start=40_000.0))  # 0.02% = 8 币，取 10 币
    assert bool(state.books) is opens


def test_noise_scales_with_oi() -> None:
    assert not _step(EMPTY, bucket(0, 19.9, oi_start=100_000.0)).books
    assert _step(EMPTY, bucket(0, 20.0, oi_start=100_000.0)).books


@pytest.mark.parametrize("oi_start", [0.0, -5.0])
def test_non_positive_oi_skips_open_and_close(oi_start: float) -> None:
    assert not _step(EMPTY, bucket(0, 1_000.0, oi_start=oi_start)).books


def test_closing_uses_total_oi_as_denominator() -> None:
    """回归：缩减比例 = 2(1 − r) × |ΔOI| ÷ **桶初全部 OI**；拿已跟踪 lot 当分母会缩过头。"""
    opened = _step(EMPTY, bucket(0, 1_000.0, share=0.5))
    closed = _step(opened, bucket(1, -5_000.0, oi_start=50_000.0, share=0.6))
    decay = {"short": 0.5 ** (5 / 60 / 72), "major": 0.5 ** (5 / 60 / 336)}
    for profile in PROFILES:
        for side, factor in (("long", 1 - 2 * 0.4 * 0.1), ("short", 1 - 2 * 0.6 * 0.1)):
            before = book_usd(opened.books, profile, "long" if side == "long" else "short")
            after = book_usd(closed.books, profile, "long" if side == "long" else "short")
            assert after == pytest.approx(before * decay[profile] * factor)


def test_closing_everything_empties_the_books() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0))
    assert _step(opened, bucket(1, -50_000.0, oi_start=50_000.0, share=0.5)).books == ()


def test_touch_removal_is_inclusive_and_recorded() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0))
    price = next(b for b in opened.books if (b.side, b.lev) == ("long", 100)).cells[0][2]
    above = _step(opened, bucket(1, low=price * 1.00001))
    assert above.swept == ()
    state = _step(opened, bucket(1, low=price))
    assert all((b.side, b.lev) != ("long", 100) for b in state.books)
    assert [(lot.profile, lot.side, lot.px) for lot in state.swept] == [
        ("major", "long", math.floor(price / 50) * 50),
        ("short", "long", math.floor(price / 50) * 50),
    ]
    short = state.swept[1]
    assert short.ts_ms == START_MS + 2 * STEP
    assert short.model_usd == pytest.approx(500 * 0.35 * price)  # 记的是衰减前的在场额
    # 归一以全图最大桶为 100：空头 50× 与多头 100× 权重相同，强平价更高所以名义额略大。
    assert short.rel == pytest.approx(price / (PRICE * 1.02 / 1.004) * 100)
    assert short.strength == "high"
    assert [(part.venue, part.lev) for part in short.parts] == [("binance", 100.0)]


def test_short_lots_are_swept_by_highs() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0))
    state = _step(opened, bucket(1, high=PRICE * 1.02))
    levs = {b.lev for b in state.books if (b.profile, b.side) == ("short", "short")}
    assert levs == {25}
    assert {lot.side for lot in state.swept} == {"short"}


def test_each_venue_sweeps_only_its_own_lots() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0), bucket(0, 1_000.0, venue="bybit"))
    state = _step(opened, bucket(1), bucket(1, low=PRICE * 0.9, venue="bybit"))
    left = {(b.venue, b.lev) for b in state.books if (b.profile, b.side) == ("short", "long")}
    assert left == {("binance", 25), ("binance", 50), ("binance", 100)}


def test_same_bin_sweeps_of_several_venues_are_combined() -> None:
    both = _step(EMPTY, bucket(0, 1_000.0), bucket(0, 1_000.0, venue="okx"))
    state = _step(both, bucket(1, low=PRICE * 0.99), bucket(1, low=PRICE * 0.99, venue="okx"))
    lots = [lot for lot in state.swept if lot.profile == "short"]
    assert len(lots) == 1
    assert [part.venue for part in lots[0].parts] == ["binance", "okx"]


@pytest.mark.parametrize(
    ("width", "tolerance"), [(50.0, 1e-2), (2.0, 3e-4)]
)  # fmt: skip
@pytest.mark.parametrize("seed", [11, 12, 13])
def test_matches_the_lot_by_lot_reference(seed: int, width: float, tolerance: float) -> None:
    """归并账本与逐 lot 直译在在场额、被扫额上一致；差别只来自归并粒度，桶越窄越接近。"""
    rules = RULES.model_copy(
        update={"bands": RULES.bands.model_copy(update={"model_bin_usd": width})}
    )
    engine = Engine(rules)
    naive = {profile: NaiveModel(profile, MMR["binance"]) for profile in PROFILES}
    expected, got = dict.fromkeys(PROFILES, 0.0), dict.fromkeys(PROFILES, 0.0)
    for item in random_buckets(700, seed):
        for sweep in engine.advance(item.open_ms, [item], MMR):
            got[sweep.profile] += WEIGHTS[sweep.profile][sweep.lev] * sweep.usd
        for profile in PROFILES:
            expected[profile] += math.fsum(naive[profile].step(item).values())
    books, _ = engine.freeze()
    for profile in PROFILES:
        assert expected[profile] > 0
        assert got[profile] == pytest.approx(expected[profile], rel=tolerance)
        for side in SIDES:
            assert book_usd(books, profile, side) == pytest.approx(
                naive[profile].usd(side), rel=tolerance
            )


def test_recorded_sweeps_add_up_to_what_left_the_books() -> None:
    """状态里的移除记录与引擎移除的名义额一致（没有漏记、没有重复）。"""
    buckets = random_buckets(500, 14)
    state, engine = EMPTY, Engine(RULES)
    for item in buckets:
        state = _step(state, item)
        removed = engine.advance(item.open_ms, [item], MMR)
        lots = [lot for lot in state.swept if lot.ts_ms == item.open_ms + STEP]
        assert math.fsum(lot.model_usd for lot in lots) == pytest.approx(
            math.fsum(WEIGHTS[s.profile][s.lev] * s.usd for s in removed)
        )
    assert state.swept


def test_model_notional_never_exceeds_oi() -> None:
    """对抗用例：OI 从近乎 0 开始全部被跟踪，之后连续以小于噪声门槛的步子回落。"""
    levels = [100.0 * 1.2**i for i in range(35)]
    levels += [levels[-1] * (1 - 0.00019) ** i for i in range(1, 2_000)]
    state = EMPTY
    worst = 0.0
    for i, (start, end) in enumerate(pairwise(levels)):
        state = _step(state, bucket(i, end - start, oi_start=start, share=0.3))
        for profile in PROFILES:
            worst = max(worst, book_usd(state.books, profile) / (end * PRICE))
    assert 0.9 < worst <= 1.0


@pytest.mark.parametrize("seed", range(4))
def test_model_share_stays_within_oi_on_random_history(seed: int) -> None:
    buckets = random_buckets(1_200, 100 + seed, venues=("binance", "bybit", "okx"), oi=3_000.0)
    state = step_liq_est(EMPTY, buckets, MMR, RULES)
    last = {b.venue: b for b in buckets}
    for profile in PROFILES:
        limit = sum((b.oi_end or 0) * b.minutes[-1].typical for b in last.values())
        assert 0 < book_usd(state.books, profile) <= limit


def test_lots_leave_after_the_window() -> None:
    state = _step(EMPTY, bucket(0, 1_000.0))
    hours = []
    for i in range(1, 80 * 12):
        state = _step(state, bucket(i))
        if any(b.profile == "short" for b in state.books):
            hours.append((state.cursor_ms - START_MS) / HOUR)
    assert 72 <= max(hours) <= 74.1
    assert any(b.profile == "major" for b in state.books)


def test_gap_decays_by_elapsed_time() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0))
    dense = opened
    for i in range(1, 25):
        dense = _step(dense, bucket(i))
    sparse = _step(opened, bucket(24))
    assert book_usd(sparse.books, "short") == pytest.approx(book_usd(dense.books, "short"))


def test_missing_oi_still_sweeps_and_decays() -> None:
    opened = _step(EMPTY, bucket(0, 1_000.0))
    state = _step(opened, bucket(1, None, low=PRICE * 0.99))
    assert state.swept
    assert 0 < book_usd(state.books, "major") < book_usd(opened.books, "major")
    assert state.tracks == opened.tracks


def test_repeated_feeding_changes_nothing() -> None:
    buckets = random_buckets(300, 21)
    state = step_liq_est(EMPTY, buckets, MMR, RULES)
    assert step_liq_est(state, buckets, MMR, RULES) is state
    assert step_liq_est(state, (), MMR, RULES) is state


def _chunks(buckets: Sequence[Bucket5m], size: int) -> list[Sequence[Bucket5m]]:
    return [buckets[i : i + size] for i in range(0, len(buckets), size)]


def test_incremental_steps_equal_one_shot_replay_exactly() -> None:
    buckets = random_buckets(500, 22, venues=("binance", "okx"), vol_bp=25)
    one_shot = step_liq_est(EMPTY, buckets, MMR, RULES)
    for size in (2, 14, 514):
        state = EMPTY
        for part in _chunks(buckets, size):
            state = step_liq_est(state, part, MMR, RULES)
        assert state == one_shot
    assert one_shot.swept


def test_truncated_replay_is_a_prefix_of_the_full_one() -> None:
    buckets = random_buckets(1_500, 23, vol_bp=25)
    full = step_liq_est(EMPTY, buckets, MMR, RULES)
    for cut in (900, 1_499):
        part = step_liq_est(EMPTY, buckets[:cut], MMR, RULES)
        seen = [lot for lot in full.swept if lot.ts_ms <= part.cursor_ms]
        window_start = full.cursor_ms - 72 * HOUR
        assert [lot for lot in part.swept if lot.ts_ms > window_start] == seen
        assert step_liq_est(part, buckets, MMR, RULES) == full


def test_state_survives_serialization() -> None:
    buckets = random_buckets(600, 24, vol_bp=25)
    half = step_liq_est(EMPTY, buckets[:400], MMR, RULES)
    restored = load_state(LiqEstState, dump_state(half))
    assert restored == half
    assert _step(restored, *buckets[400:]) == _step(half, *buckets[400:])


def test_swept_window_and_order() -> None:
    state = step_liq_est(EMPTY, random_buckets(2_000, 25, vol_bp=25), MMR, RULES)
    keys = [(lot.ts_ms, lot.profile, lot.side, lot.px) for lot in state.swept]
    assert keys == sorted(set(keys))
    assert min(lot.ts_ms for lot in state.swept) > state.cursor_ms - 72 * HOUR
    assert all(0 <= lot.rel <= 100 and lot.model_usd > 0 for lot in state.swept)
    assert all(bool(lot.parts) is (lot.strength is not None) for lot in state.swept)


def test_invalid_input_is_rejected() -> None:
    with pytest.raises(ValueError, match="升序"):
        _step(EMPTY, bucket(1), bucket(0))
    with pytest.raises(ValueError, match="升序"):
        _step(EMPTY, bucket(0, venue="okx"), bucket(0, venue="binance"))
    with pytest.raises(ValueError, match="okx"):
        step_liq_est(EMPTY, [bucket(0, venue="okx")], {"binance": 0.004}, RULES)


def test_zero_volume_minutes_split_evenly() -> None:
    item = bucket(0, 1_000.0, minutes=[(PRICE, 0.0), (PRICE, 0.0)])
    volume = bucket(0, 1_000.0, minutes=[(PRICE, 5.0), (PRICE, 5.0)])
    assert _step(EMPTY, item) == _step(EMPTY, volume)


def test_tiny_scale_is_rebased_without_losing_lots() -> None:
    state = _step(EMPTY, bucket(0, 1_000.0))
    tiny = replace(state, books=tuple(replace(b, scale=b.scale * 1e-12) for b in state.books))
    after = _step(tiny, bucket(1, 1_000.0))
    assert all(b.scale == 1.0 for b in after.books)
    assert book_usd(after.books, "major") == pytest.approx(book_usd(state.books, "major"), rel=1e-6)


def test_unknown_leverage_tiers_are_dropped_on_restore() -> None:
    state = _step(EMPTY, bucket(0, 1_000.0))
    odd = replace(state, books=(replace(state.books[0], lev=33.0), *state.books[1:]))
    assert {b.lev for b in _step(odd, bucket(1)).books} == {5, 10, 25, 50, 100}


def test_block_share_uses_all_participating_oi() -> None:
    buckets = random_buckets(30 * 288, 26, vol_bp=8, oi=OI)
    state = step_liq_est(EMPTY, buckets, MMR, RULES)
    assert state.cursor_ms == START_MS + 30 * DAY
    last = buckets[-1]
    block = build_liq_est_block(
        liq_inputs(state, last.minutes[-1].typical, oi_base={"binance": last.oi_end}), RULES
    )
    assert block.model_share_pct is not None
    assert 0 < block.model_share_pct <= 100
