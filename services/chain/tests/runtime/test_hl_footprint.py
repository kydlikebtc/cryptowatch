"""被追踪大户足迹的压缩读取：合并前后画出来的必须一模一样。"""

from __future__ import annotations

import random

from chain.calc.panorama.footprints import build_hl
from chain.calc.panorama.grid import build_grid
from chain.domain import HlTrackedTrade, TakerSide
from chain.runtime.hl_footprint import compact_trades
from chain.runtime.panorama_part import PanoramaPart
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from chain.testing import NOW_MS, FakeMarketReader, MemoryChainStore, synthetic_address

from .harness import FAST, RULES, clock_at

RULE = RULES.panorama
FLOOR = RULE.hl.min_pos_usd


def random_trades(count: int, hours: int = 30) -> list[HlTrackedTrade]:
    """仓位在门槛两侧来回、偶有反手的随机成交。"""
    dice = random.Random(11)  # noqa: S311 —— 可复现的测试数据
    rows: list[HlTrackedTrade] = []
    for tid in range(count):
        side: TakerSide = dice.choice(("buy", "sell"))
        rows.append(
            HlTrackedTrade(
                tid, synthetic_address(tid % 7), "BTC",
                NOW_MS - dice.randrange(hours * HOUR_MS), side, "add",
                dice.choice((0.01, 1.7, 12.0)), 97_000 + dice.uniform(-900, 900),
                dice.uniform(-25, 25),
            )
        )  # fmt: skip
    return sorted(rows, key=lambda t: (t.ts_ms, t.tid))


def test_compacted_trades_draw_exactly_the_same_cells() -> None:
    trades = random_trades(4_000)
    small = compact_trades(trades, "BTC", min_pos_usd=FLOOR, bin_usd=RULE.big.store_bin_usd)
    assert [t.ts_ms for t in small] == sorted(t.ts_ms for t in small)
    assert {t.address for t in small} == {""}
    for view in RULE.views:
        grid = build_grid(view, NOW_MS)
        # 大小相同的单元谁在前只差在浮点尾数上，所以比集合
        assert sorted(build_hl(small, grid, FLOOR, RULE.sig_digits)) == sorted(
            build_hl(trades, grid, FLOOR, RULE.sig_digits)
        )


def test_many_fills_in_one_minute_collapse_to_a_few_rows() -> None:
    fills = [
        HlTrackedTrade(i, synthetic_address(1), "BTC", NOW_MS + i, "buy", "add", 0.1, 97_010.0,
                       20 + 0.1 * i)
        for i in range(5_000)
    ]  # fmt: skip
    (row,) = compact_trades(fills, "BTC", min_pos_usd=FLOOR, bin_usd=50)
    assert round(row.size_base, 6) == 500
    assert row.ts_ms == NOW_MS


def test_tail_reload_does_not_count_a_minute_twice() -> None:
    """尾部每轮重读：与重启后一次读完的结果一致。"""
    clock, store = clock_at(), MemoryChainStore()
    store.insert_tracked_trades(random_trades(3_000, hours=6))

    def part() -> PanoramaPart:
        return PanoramaPart("BTC", (), store, FakeMarketReader(clock), RULE, FAST, True)

    running = part()
    for minutes in (0, 1, 2, 7, 40):
        now_ms = NOW_MS - 60 * MINUTE_MS + minutes * MINUTE_MS + 13_579
        views = running.build(now_ms).views
        fresh = part().build(now_ms).views
        assert [view.hl for view in views] == [view.hl for view in fresh]
        assert any(view.hl for view in views)
