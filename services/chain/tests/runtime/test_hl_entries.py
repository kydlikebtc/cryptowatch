"""加仓明细的合并读取：合并前后算出来一样，反手只算新方向，尾部重读不重复。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.calc.panorama.entries import build_entry_stats
from chain.calc.panorama.grid import build_grid
from chain.domain import HlTrackedTrade, TakerSide
from chain.runtime.hl_entries import compact_entries
from chain.runtime.panorama_part import PanoramaPart
from chain.runtime.parts import Stamped
from chain.runtime.tuning import MINUTE_MS
from chain.testing import NOW_MS, FakeMarketReader, MemoryChainStore, synthetic_address
from contract.samples import build_hl_positions_block

from .harness import FAST, RULES, FakePublisher, clock_at, make_app
from .harness import trade as opened
from .test_hl_footprint import random_trades

RULE = RULES.panorama
MARK = 97_050.0


def trade(tid: int, side: TakerSide, size: float, prev: float, **fields: Any) -> HlTrackedTrade:
    base: dict[str, Any] = {
        "tid": tid, "address": synthetic_address(1), "symbol": "BTC", "ts_ms": NOW_MS + tid,
        "side": side, "action": "add", "size_base": size, "price": 97_000.0,
        "prev_size_base": prev,
    }  # fmt: skip
    return HlTrackedTrade(**{**base, **fields})


@pytest.mark.parametrize(
    ("side", "size", "prev", "expected"),
    [
        ("buy", 2.0, 0.0, [("long", 2.0)]),
        ("buy", 2.0, 3.0, [("long", 2.0)]),
        ("sell", 2.0, 3.0, []),
        ("sell", 2.0, 0.0, [("short", 2.0)]),
        ("buy", 2.0, -3.0, []),
        ("buy", 5.0, -3.0, [("long", 2.0)]),
        ("sell", 5.0, 3.0, [("short", 2.0)]),
        ("buy", 3.0, -3.0, []),
    ],
)
def test_only_the_added_part_counts(
    side: TakerSide, size: float, prev: float, expected: list[tuple[str, float]]
) -> None:
    got = compact_entries([trade(1, side, size, prev)])
    assert [(f.side, f.size_base) for f in got] == expected


def test_float_residue_of_a_close_is_not_an_entry() -> None:
    """0.3 − 0.1 − 0.2 剩下的浮点残差不能算成反手新开，否则会多出一户。"""
    assert 0.1 + 0.2 != 0.3
    assert compact_entries([trade(1, "buy", 0.1 + 0.2, -0.3)]) == ()


def test_same_minute_price_and_address_become_one_row() -> None:
    fills = [trade(i, "buy", 0.1, 5 + 0.1 * i) for i in range(100)]
    other = trade(100, "buy", 1.0, 0.0, address=synthetic_address(2))
    away = trade(101, "buy", 1.0, 0.0, price=97_001.0)
    rows = compact_entries([*fills, other, away])
    assert len(rows) == 3
    assert {r.ts_ms for r in rows} == {NOW_MS}
    assert sum(r.size_base for r in rows) == pytest.approx(12.0)


def test_merging_does_not_change_the_statistics() -> None:
    trades = random_trades(4_000)
    single = tuple(f for t in trades for f in compact_entries([t]))
    merged = compact_entries(trades)
    assert [f.ts_ms for f in merged] == sorted(f.ts_ms for f in merged)
    for view in RULE.views:
        grid = build_grid(view, NOW_MS)
        assert build_entry_stats(merged, grid, MARK, 5, 6) == build_entry_stats(
            single, grid, MARK, 5, 6
        )


def _part(store: MemoryChainStore, *, hl: bool = True) -> PanoramaPart:
    return PanoramaPart("BTC", (), store, FakeMarketReader(clock_at()), RULE, FAST, hl)


def test_running_and_restarted_service_agree() -> None:
    store = MemoryChainStore()
    store.insert_tracked_trades(random_trades(3_000, hours=6))
    running = _part(store)
    for minutes in (0, 0, 1, 2, 7, 40):
        now_ms = NOW_MS - 60 * MINUTE_MS + minutes * MINUTE_MS + 13_579
        views = running.build(now_ms, MARK).views
        fresh = _part(store).build(now_ms, MARK).views
        assert [v.hl_entry for v in views] == [v.hl_entry for v in fresh]
        assert all(v.hl_entry and v.hl_entry.ref_px == MARK for v in views)


def test_the_statistics_start_at_the_first_tracked_trade() -> None:
    """追踪从 30 小时前的一笔小额减仓开始：它不进足迹也不是加仓，但说明那一刻起就在追踪了。"""
    began = NOW_MS - 30 * 60 * MINUTE_MS
    store = MemoryChainStore()
    store.insert_tracked_trades(
        [
            trade(1, "sell", 0.01, 0.02, ts_ms=began + 20_000),
            *(opened(i, 1.0, 0.0, index=i, ts_ms=NOW_MS - i * MINUTE_MS) for i in range(2, 8)),
        ]
    )
    part = _part(store)
    for _ in range(2):  # 第二次只重读尾部，起点不能变
        views = {v.id: v for v in part.build(NOW_MS, MARK).views}
        assert views["24h"].hl_entry is not None
        assert views["7d"].hl_entry is not None
        assert views["24h"].hl_entry.since_ms == views["24h"].start_ms
        assert views["7d"].hl_entry.since_ms == began
        assert views["7d"].hl_entry.min_addresses == RULE.hl.entry_min_addresses


async def test_service_hands_over_a_fresh_mark_price_only() -> None:
    """参考价取本轮持仓块里的 HL 标记价；持仓块停更之后不能继续拿旧价格判盈亏。"""
    clock, publisher, store = clock_at(130_000), FakePublisher(), MemoryChainStore()
    store.insert_tracked_trades(
        [opened(i, 1.0, 0.0, index=i, ts_ms=NOW_MS - i * MINUTE_MS) for i in range(1, 6)]
    )
    app = make_app(clock, store, publisher)
    app.service.parts = replace(app.service.parts, hl=None)
    block = build_hl_positions_block()
    app.service.board.hl = Stamped(block, clock.now_ms())
    await app.service.fast_round()
    day = publisher.last("panorama").payload.views[3]
    assert (day.hl_entry.ref_px, day.hl_entry.long.n) == (block.price, 5)

    clock.advance(10 * MINUTE_MS)
    await app.service.fast_round()
    late = publisher.last("panorama").payload.views
    assert all((v.hl_entry, v.hl_entry_gap) == (None, "mark_stale") for v in late)


def test_null_when_hl_is_off_or_the_mark_is_unknown() -> None:
    store = MemoryChainStore()
    store.insert_tracked_trades(random_trades(3_000, hours=6))
    off = _part(store, hl=False).build(NOW_MS, MARK).views
    assert all((v.hl_entry, v.hl_entry_gap) == (None, "source_off") for v in off)
    unknown = _part(store).build(NOW_MS)
    assert all((v.hl_entry, v.hl_entry_gap) == (None, "mark_stale") for v in unknown.views)
    assert any(v.hl is not None and v.hl.cells for v in unknown.views)
