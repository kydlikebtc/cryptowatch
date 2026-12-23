"""新鲜度、覆盖率与每分钟汇总。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from chain.calc.hl import build_agg_sample, build_coverage, split_fresh
from chain.domain import HlCtx, HlTier, TrackedPosition
from chain.testing import NOW_MS, make_ctx
from contract import HlCoverage

from .support import FRESHNESS, PRICE, RULES, logged, tracked

CTX = make_ctx(PRICE, oi_base=1_000.0)


def _coverage(
    fresh: list[TrackedPosition],
    stale: list[TrackedPosition] | None = None,
    ctx: HlCtx | None = CTX,
    *,
    was_ok: bool = False,
) -> HlCoverage:
    return build_coverage(
        fresh, stale or [], ctx, hot_n=300, universe_n=23_874, was_ok=was_ok, rules=RULES
    )


@pytest.mark.parametrize(
    ("tier", "age_s", "is_fresh"),
    [
        ("hot", 180, True), ("hot", 180.001, False),
        ("warm", 900, True), ("warm", 901, False),
        ("tail", 2_700, True), ("tail", 2_701, False),
        ("cold", 0, False),
    ],
)  # fmt: skip
def test_fresh_limit_depends_on_tier(tier: HlTier, age_s: float, is_fresh: bool) -> None:
    row = tracked(1, 1.0, tier=tier, age_s=age_s)
    fresh, stale = split_fresh([row], NOW_MS, FRESHNESS)
    assert (fresh, stale) == (((row,), ()) if is_fresh else ((), (row,)))


def test_split_keeps_input_order() -> None:
    rows = [tracked(i, 1.0, age_s=0 if i % 2 else 999) for i in range(6)]
    fresh, stale = split_fresh(rows, NOW_MS, FRESHNESS)
    assert fresh == tuple(rows[1::2])
    assert stale == tuple(rows[0::2])


def test_pct_sums_absolute_sizes_over_two_sided_oi() -> None:
    cov = _coverage([tracked(1, 500.0), tracked(2, -300.0)], [tracked(3, 50.0)])
    assert cov.pct == 80.0
    assert cov.oi_basis == "two_sided"
    assert cov.tracked_usd_m == round(800 * PRICE / 1e6, 3)
    assert cov.oi_usd_m == round(1_000 * PRICE / 1e6, 3)
    assert (cov.tracked_n, cov.stale_n, cov.hot_n, cov.universe_n) == (2, 1, 300, 23_874)
    assert cov.state == "ok"


@pytest.mark.parametrize(
    ("size", "state"),
    [(299.9, "census"), (300.0, "warming"), (699.9, "warming"), (700.0, "ok"), (0.0, "census")],
)
def test_state_thresholds(size: float, state: str) -> None:
    assert _coverage([tracked(1, size)] if size else []).state == state


def test_state_follows_the_published_two_decimal_pct() -> None:
    # 69.997 对外显示 70.0：状态与磁力都按显示值判定，不会出现「70% 却在预热」。
    cov = _coverage([tracked(1, 699.97)])
    assert (cov.pct, cov.state) == (70.0, "ok")


@pytest.mark.parametrize(
    ("fresh_btc", "stale_btc", "was_ok", "state"),
    [
        (720.0, 181.0, True, "degraded"),
        (720.0, 180.0, True, "ok"),  # 恰好 20% 不算超过
        (720.0, 181.0, False, "ok"),  # 从没有 ok 过
        (400.0, 400.0, True, "degraded"),
        (400.0, 50.0, True, "warming"),
        (250.0, 600.0, True, "census"),  # census 不会被 degraded 盖掉
    ],
)
def test_degraded_needs_a_previous_ok_and_too_much_stale(
    fresh_btc: float, stale_btc: float, was_ok: bool, state: str
) -> None:
    cov = _coverage([tracked(1, fresh_btc)], [tracked(2, -stale_btc)], was_ok=was_ok)
    assert cov.state == state


@pytest.mark.parametrize("ctx", [None, dataclasses.replace(CTX, oi_base=0.0)])
def test_without_ctx_or_oi_everything_derived_is_null(ctx: HlCtx | None) -> None:
    cov = _coverage([tracked(1, 500.0)], ctx=ctx, was_ok=True)
    assert (cov.pct, cov.oi_usd_m, cov.tracked_usd_m, cov.state) == (None, None, None, "census")
    assert cov.tracked_n == 1


def test_over_100_is_published_as_is_and_warned(caplog: pytest.LogCaptureFixture) -> None:
    cov = _coverage([tracked(1, 1_012.0)])
    assert cov.pct == 101.2
    (ctx,) = logged(caplog, "hl_coverage_over_100")
    assert (ctx["pct"], ctx["tracked_n"]) == (101.2, 1)


def test_liq_px_missing_counts_only_positions_over_the_threshold() -> None:
    rows = [
        tracked(1, 3.0, liq=90_000.0),
        tracked(2, 1.0, liq=None),
        tracked(3, 0.1, liq=None),  # 不到 5 万美元，分子分母都不算
    ]
    assert _coverage(rows).liq_px_missing_pct == 25.0


def test_liq_px_missing_is_null_when_nothing_reaches_the_threshold() -> None:
    assert _coverage([tracked(1, 0.1)]).liq_px_missing_pct is None
    assert _coverage([]).liq_px_missing_pct is None


def test_input_order_does_not_change_the_result() -> None:
    rows = [tracked(i, 0.1 * i * (-1) ** i, liq=None if i % 7 == 0 else 1.0) for i in range(1, 80)]
    assert _coverage(rows) == _coverage(rows[::-1])


def test_agg_sample_is_aligned_to_the_minute() -> None:
    rows = [tracked(1, 500.0), tracked(2, 40.0), tracked(3, -300.0)]
    sample = build_agg_sample(rows, CTX, symbol="BTC", now_ms=NOW_MS + 59_999)
    assert (sample.ts_ms, sample.symbol, sample.tracked_n) == (NOW_MS, "BTC", 3)
    assert (sample.long_base, sample.short_base) == (540.0, 300.0)
    assert (sample.coverage_pct, sample.mark_price, sample.oi_base) == (84.0, PRICE, 1_000.0)


def test_agg_sample_without_ctx() -> None:
    sample = build_agg_sample([tracked(1, 5.0)], None, symbol="BTC", now_ms=NOW_MS)
    nulls: tuple[Any, ...] = (sample.coverage_pct, sample.mark_price, sample.oi_base)
    assert nulls == (None, None, None)
    assert sample.long_base == 5.0
