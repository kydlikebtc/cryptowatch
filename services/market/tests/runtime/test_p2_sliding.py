"""滑动取数窗口（以强平桶为例）：与每轮整段读库逐条相等，平时只重读尾部；规则往回看多久由参数
决定。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

import pytest

from market.domain_p2 import ExpiryStat, LiqBucket
from market.runtime.p2.rule_windows import expiry_reference, liq_start_ms, liq_window
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0

SPAN = 6 * HOUR


def bucket(minute: int, *, venue: Any = "binance", usd: float = 1.0) -> LiqBucket:
    return LiqBucket(venue, "BTC", T0 + minute * MIN, usd, 0.0, 1, True, True)


def put(repo: MarketRepo, minutes: Sequence[int], *, usd: float = 1.0) -> None:
    repo.upsert_liq_buckets(
        [bucket(m, venue=venue, usd=usd) for m in minutes for venue in ("bybit", "binance")]
    )


class Counted:
    """包住仓储：记下每次读库的时间窗；`broken` 时抛读库失败。"""

    def __init__(self, repo: MarketRepo) -> None:
        self.repo = repo
        self.reads: list[tuple[int, int]] = []
        self.broken = False

    def liq_buckets(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqBucket, ...]:
        if self.broken:
            raise StorageError("库被锁住了")
        self.reads.append((start_ms, end_ms))
        return self.repo.liq_buckets(symbol, start_ms, end_ms)


class Live:
    """每一步都与直接读库对照的一段线上过程。"""

    def __init__(self, repo: MarketRepo) -> None:
        self.repo = repo
        self.store = Counted(repo)
        self.window = liq_window(cast("Any", self.store), "BTC")

    def check(self, now_ms: int, span_ms: int = SPAN) -> tuple[LiqBucket, ...]:
        start_ms, end_ms = now_ms - span_ms, now_ms + MIN
        got = self.window.read(start_ms, end_ms)
        assert got == self.repo.liq_buckets("BTC", start_ms, end_ms)
        return got

    @property
    def last_read_min(self) -> int:
        start_ms, end_ms = self.store.reads[-1]
        return int((end_ms - start_ms) // MIN)


@pytest.fixture
def live(repo: MarketRepo) -> Live:
    return Live(repo)


def test_every_round_equals_a_direct_read(live: Live) -> None:
    """桶在一分钟走完之后才到，之后两分钟内还会修订：每一轮都与直接读库逐条相等。"""
    put(live.repo, range(400))
    for minute in range(400, 440):
        now_ms = T0 + minute * MIN + 20_000
        put(live.repo, [minute - 1])
        put(live.repo, [minute - 2, minute - 3], usd=float(minute))  # 修订
        rows = live.check(now_ms)
        assert len(rows) == 2 * (SPAN // MIN - 1)  # 这一分钟的桶还没到
        assert [(b.open_ms, b.venue) for b in rows] == sorted((b.open_ms, b.venue) for b in rows)
    first, *rest = live.store.reads
    assert first == (T0 + 400 * MIN + 20_000 - SPAN, T0 + 401 * MIN + 20_000)
    assert {(end - start) // MIN for start, end in rest} == {11}  # 只重读尾部十来分钟


def test_after_a_gap_only_the_missing_stretch_is_read(live: Live) -> None:
    put(live.repo, range(400))
    live.check(T0 + 400 * MIN)
    put(live.repo, range(430, 440))  # 休眠了 40 分钟，中间没有桶
    live.check(T0 + 440 * MIN)
    assert live.last_read_min == 50


@pytest.mark.parametrize("jump_min", [-30, -400, 10_000])
def test_clock_jumps_fall_back_to_a_direct_read(live: Live, jump_min: int) -> None:
    put(live.repo, range(500))
    live.check(T0 + 500 * MIN)
    live.check(T0 + (500 + jump_min) * MIN)
    live.check(T0 + 501 * MIN)


def test_a_longer_window_is_read_in_full(live: Live) -> None:
    put(live.repo, range(1000))
    live.check(T0 + 1000 * MIN, HOUR)
    live.check(T0 + 1000 * MIN, 10 * HOUR)
    assert live.last_read_min == 10 * 60 + 1


def test_late_backfill_shows_up_within_the_hour(live: Live) -> None:
    """写库中断后很久才补上的桶落在尾部之外：每小时整段重读一次兜底。"""
    put(live.repo, [*range(300), *range(330, 400)])
    now_ms = T0 + 400 * MIN
    live.check(now_ms)
    put(live.repo, range(300, 330))
    behind = live.window.read(now_ms + MIN - SPAN, now_ms + 2 * MIN)
    assert len(behind) < len(live.repo.liq_buckets("BTC", now_ms + MIN - SPAN, now_ms + 2 * MIN))
    for minute in range(2, 60):
        live.window.read(now_ms + minute * MIN - SPAN, now_ms + (minute + 1) * MIN)
    live.check(now_ms + 60 * MIN)


def test_a_failed_read_leaves_the_cache_where_it_was(live: Live) -> None:
    put(live.repo, range(400))
    live.check(T0 + 400 * MIN)
    live.store.broken = True
    with pytest.raises(StorageError):
        live.window.read(T0 + 41 * MIN, T0 + 402 * MIN)
    live.store.broken = False
    put(live.repo, range(400, 420))
    live.check(T0 + 420 * MIN)
    assert live.last_read_min == 30  # 从上次读成的地方接着读


def test_an_empty_database_stays_empty(live: Live) -> None:
    assert live.check(T0) == ()
    put(live.repo, [0])
    assert len(live.check(T0 + MIN)) == 2


# ---------------------------------------------------------------- 规则往回看多久
def with_params(cfg: EngineCfg, rule_id: str, **params: float | None) -> EngineCfg:
    rule = cfg.rules[rule_id]
    merged = {k: v for k, v in {**rule.params, **params}.items() if v is not None}
    rules = {**cfg.rules, rule_id: rule.model_copy(update={"params": merged})}
    return cfg.model_copy(update={"rules": rules})


def test_the_window_covers_the_longest_baseline(sentinel_cfg: EngineCfg) -> None:
    """当前窗口之前还要有完整的最长基线（现行规则：5 分钟 + 30 天）。"""
    now_ms = T0 + 37_500
    params = sentinel_cfg.rules["liq_burst"].params
    longest = max(params["base_days"], params["base_long_days"])
    assert longest == 30
    assert liq_start_ms(sentinel_cfg, now_ms) == T0 - 5 * MIN - 30 * DAY

    short = with_params(sentinel_cfg, "liq_burst", base_long_days=None)
    assert liq_start_ms(short, now_ms) == T0 - 5 * MIN - 7 * DAY
    bare = with_params(short, "liq_burst", base_days=None)
    assert liq_start_ms(bare, now_ms) is None
    none = sentinel_cfg.model_copy(update={"rules": {}})
    assert liq_start_ms(none, now_ms) is None


def test_the_minimum_days_are_not_a_window(sentinel_cfg: EngineCfg) -> None:
    odd = with_params(sentinel_cfg, "liq_burst", min_base_long_days=90)
    assert liq_start_ms(odd, T0) == T0 - 5 * MIN - 30 * DAY


def stats(repo: MarketRepo, *offsets_min: int) -> None:
    """一天前的那一刻前后各记一笔；痛点里带着偏移，好认出取到的是哪一笔。"""
    day_ago = T0 - DAY
    repo.insert_expiry_stats(
        [ExpiryStat("BTC", day_ago + m * MIN, "2026-12-25", 90_000.0 + m, 1.0) for m in offsets_min]
    )


def test_the_reference_is_the_nearest_record_a_day_ago(
    repo: MarketRepo, sentinel_cfg: EngineCfg
) -> None:
    assert expiry_reference(repo, "BTC", sentinel_cfg, T0) == ()
    stats(repo, -31, 31)  # 容差 30 分钟之外
    assert expiry_reference(repo, "BTC", sentinel_cfg, T0) == ()
    stats(repo, -30, 30)  # 刚好在门槛上；一样近取早的
    assert [s.max_pain for s in expiry_reference(repo, "BTC", sentinel_cfg, T0)] == [89_970.0]
    stats(repo, -4, 5)
    assert [s.max_pain for s in expiry_reference(repo, "BTC", sentinel_cfg, T0)] == [89_996.0]


def test_the_reference_never_comes_from_the_future(
    repo: MarketRepo, sentinel_cfg: EngineCfg
) -> None:
    """回看时长若被配得比容差还短，窗口右端也不越过这一刻。"""
    odd = with_params(sentinel_cfg, "maxpain_shift", lookback_h=0.1, tolerance_min=30)
    repo.insert_expiry_stats([ExpiryStat("BTC", T0 + MIN, "2026-12-25", 1.0, 1.0)])
    assert expiry_reference(repo, "BTC", odd, T0) == ()
    gone = with_params(sentinel_cfg, "maxpain_shift", lookback_h=None)
    assert expiry_reference(repo, "BTC", gone, T0 + DAY) == ()
