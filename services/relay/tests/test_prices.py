"""内存最新价 `PriceBoard`：新旧判定、标的上限、快照顺序、汇总节流。"""

from __future__ import annotations

import pytest

from contract import BLOCK_SPECS, PriceTick
from relay.prices import PRICE_BLOCK, PriceBoard, PriceBoardFullError, PriceUpdate


def _tick(symbol: str = "BTC", price: float = 100.0, ts_ms: int = 1_000) -> PriceTick:
    return PriceTick(symbol=symbol, price=price, ts_ms=ts_ms)


def test_price_block_name_does_not_collide_with_a_registered_block() -> None:
    assert PRICE_BLOCK == "price"
    assert PRICE_BLOCK not in BLOCK_SPECS


def test_empty_board() -> None:
    board = PriceBoard(max_symbols=2)
    assert board.get("BTC") is None
    assert board.snapshot() == ()
    assert len(board) == 0


def test_offer_accepts_newer_and_keeps_only_latest() -> None:
    board = PriceBoard(max_symbols=2)
    assert board.offer(_tick(ts_ms=1_000)) is PriceUpdate.ACCEPTED
    assert board.offer(_tick(price=101.0, ts_ms=2_000)) is PriceUpdate.ACCEPTED
    assert board.get("BTC") == _tick(price=101.0, ts_ms=2_000)
    assert len(board) == 1


def test_offer_duplicate_and_stale_do_not_change_the_board() -> None:
    board = PriceBoard(max_symbols=2)
    board.offer(_tick(ts_ms=2_000))
    assert board.offer(_tick(ts_ms=2_000)) is PriceUpdate.DUPLICATE
    assert board.offer(_tick(price=55.0, ts_ms=1_999)) is PriceUpdate.STALE
    assert board.get("BTC") == _tick(ts_ms=2_000)


def test_same_ts_with_different_price_wins() -> None:
    board = PriceBoard(max_symbols=1)
    board.offer(_tick(ts_ms=2_000))
    assert board.offer(_tick(price=100.5, ts_ms=2_000)) is PriceUpdate.ACCEPTED
    assert board.get("BTC") == _tick(price=100.5, ts_ms=2_000)


def test_symbol_cap_bounds_memory() -> None:
    board = PriceBoard(max_symbols=2)
    board.offer(_tick("BTC"))
    board.offer(_tick("ETH"))
    with pytest.raises(PriceBoardFullError):
        board.offer(_tick("SOL"))
    assert board.offer(_tick("ETH", ts_ms=5_000)) is PriceUpdate.ACCEPTED  # 已有标的照常更新
    assert [t.symbol for t in board.snapshot()] == ["BTC", "ETH"]


def test_snapshot_is_immutable_view() -> None:
    board = PriceBoard(max_symbols=2)
    board.offer(_tick())
    snap = board.snapshot()
    board.offer(_tick(ts_ms=9_000))
    assert snap == (_tick(),)


def test_rejects_bad_config() -> None:
    with pytest.raises(ValueError, match="必须为正"):
        PriceBoard(max_symbols=0)


def test_take_summary_is_throttled() -> None:
    board = PriceBoard(max_symbols=2)
    board.offer(_tick(ts_ms=1))
    board.offer(_tick(ts_ms=2))
    assert board.take_summary(now_ms=10_000, interval_ms=60_000) == 2  # 第一次立即汇总
    board.offer(_tick(ts_ms=3))
    assert board.take_summary(now_ms=20_000, interval_ms=60_000) is None
    assert board.take_summary(now_ms=70_000, interval_ms=60_000) == 1
    assert board.take_summary(now_ms=200_000, interval_ms=60_000) is None  # 没有新价不汇总
