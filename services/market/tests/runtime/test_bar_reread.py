"""评审 L-07：线上缓存要跟上「先到 K 线、后到成交桶」与修订桶，不能把第一次读到的买卖量存死。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from market.calc._bars import aggregate_bars
from market.domain import TradeBucket
from market.runtime.barcache import BarCache
from market.runtime.p2.aggcache import AggCache
from market.storage.repo import MarketRepo

from .p2_fakes import MIN, T0, bar_1m


def _bucket(minute: int, *, complete: bool = True) -> TradeBucket:
    return TradeBucket("bybit", "perp", "BTC", T0 + minute * MIN, 6.0, 2.0, 9, complete)


def _window(cache: BarCache, minutes: int = 600) -> tuple:  # type: ignore[type-arg]
    return cache.window("bybit", "perp", "BTC", T0, T0 + minutes * MIN)


def test_trade_bucket_that_lands_after_the_bar_was_cached_is_picked_up(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar_1m("bybit", "perp", m) for m in range(30)])
    cache = BarCache(repo, reread_min=5)
    assert _window(cache)[-1].buy_base is None  # 成交桶还没落库

    repo.upsert_trade_buckets([_bucket(29)])
    got = _window(cache)
    assert (got[-1].buy_base, got[-1].sell_base) == (6.0, 2.0)
    assert got == repo.bars_1m("bybit", "perp", "BTC", T0, T0 + 600 * MIN)  # 与整段重读逐条相同


def test_bucket_revised_to_incomplete_is_dropped_from_the_cache(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar_1m("bybit", "perp", m) for m in range(30)])
    repo.upsert_trade_buckets([_bucket(27)])
    cache = BarCache(repo, reread_min=5)
    assert _window(cache)[27].buy_base == 6.0

    repo.upsert_trade_buckets([_bucket(27, complete=False)])  # 事后发现这一分钟断过线
    assert _window(cache)[27].buy_base is None


def test_only_the_tail_is_read_again(repo: MarketRepo) -> None:
    """重读有界：只重读最近 `reread_min` 分钟，更早的条不再碰（成交桶的修订期只有两三分钟）。"""
    calls: list[tuple[int, int]] = []
    original = repo.bars_1m

    def spying(venue: str, market: str, symbol: str, start_ms: int, end_ms: int) -> tuple:  # type: ignore[type-arg]
        calls.append((start_ms, end_ms))
        return original(venue, market, symbol, start_ms, end_ms)  # type: ignore[arg-type]

    repo.bars_1m = spying  # type: ignore[method-assign]
    repo.upsert_bars_1m([bar_1m("bybit", "perp", m) for m in range(30)])
    cache = BarCache(repo, reread_min=5)
    _window(cache)
    repo.upsert_bars_1m([bar_1m("bybit", "perp", 30)])
    repo.upsert_trade_buckets([_bucket(10), _bucket(26)])
    got = _window(cache)
    assert calls[-1] == (T0 + 25 * MIN, T0 + 600 * MIN)  # 最后 5 根（25…29）连同新的一起重读
    assert got[26].buy_base == 6.0
    assert got[10].buy_base is None  # 窗口之外：不重读（重启后的重建会读到）
    assert len(got) == 31


def test_reread_window_must_be_positive(repo: MarketRepo) -> None:
    with pytest.raises(ValueError, match="reread_min"):
        BarCache(repo, reread_min=0)


# ---------------------------------------------------------------- 聚合缓存跟着失效
def test_aggregate_is_recomputed_when_a_tail_bar_changed_in_an_earlier_bucket() -> None:
    """尾部某根 1m 条的买卖量变了、而它所在的桶上次已经收盘：这个桶必须重算，不能沿用旧结果。"""
    cache = AggCache()
    bars = [bar_1m("bybit", "perp", m) for m in range(122)]
    until_ms = T0 + 122 * MIN
    first = cache.aggregate(bars, "1h", until_ms=until_ms, min_coverage=0.9)
    assert [b.open_ms for b in first] == [T0, T0 + 60 * MIN]
    assert first[1].net_base is None  # 有一根没有买卖量，整根不给净量

    filled = [replace(b, buy_base=6.0, sell_base=2.0) for b in bars]
    changed = [*bars[:60], *filled[60:119], bars[119], *bars[120:]]
    cache.aggregate(changed, "1h", until_ms=until_ms, min_coverage=0.9)  # 119 仍缺：照旧为 None
    late = [*changed[:119], filled[119], *changed[120:], bar_1m("bybit", "perp", 122)]
    got = cache.aggregate(late, "1h", until_ms=until_ms + MIN, min_coverage=0.9)
    assert got == aggregate_bars(late, "1h", until_ms=until_ms + MIN, min_coverage=0.9)
    assert got[1].net_base == pytest.approx(60 * 4.0)


def test_unchanged_tail_still_extends_incrementally() -> None:
    cache = AggCache()
    bars = [bar_1m("binance", "perp", m) for m in range(200)]
    cache.aggregate(bars[:150], "1h", until_ms=T0 + 150 * MIN, min_coverage=0.9)
    got = cache.aggregate(bars, "1h", until_ms=T0 + 200 * MIN, min_coverage=0.9)
    assert got == aggregate_bars(bars, "1h", until_ms=T0 + 200 * MIN, min_coverage=0.9)
