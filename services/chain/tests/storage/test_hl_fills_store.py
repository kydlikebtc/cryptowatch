"""成交明细与按小时的汇总：折叠要么全成要么全不成，折过的时段不再收明细，两段合起来不重不漏。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlFillHour
from chain.ports import ChainStore
from chain.storage.repo import ChainRepo
from chain.testing import NOW_MS, make_fill, synthetic_address

HOUR = FOLD_HOUR_MS
DAY = 24 * HOUR
H0 = NOW_MS // DAY * DAY - 3 * DAY
A, B = synthetic_address(1), synthetic_address(2)
FOREVER = 2**62


def _fill(tid: int, ts_ms: int, index: int = 1) -> HlFill:
    return make_fill(index, tid, "buy", 1.0, 0.0, ts_ms=ts_ms)


def _row(hour_ms: int, symbol: str = "BTC", **fields: Any) -> HlFillHour:
    return HlFillHour(symbol, hour_ms, 3, 300.0, 120.5, -1.25, **fields)


FULL_ROW = _row(
    H0 + HOUR, head="closed", head_pnl_usd=-7.5, head_liq=True, rounds_n=4, wins_n=2,
    rounds_pnl_usd=12.25, rounds_liq_n=1, tail_pnl_usd=-0.5, tail_liq=True,
)  # fmt: skip


def _folded(store: ChainStore) -> ChainStore:
    """三笔明细，前两笔折进两行汇总，折叠点是 `H0 + 2 小时`。"""
    store.upsert_fills([_fill(1, H0 + 5), _fill(2, H0 + HOUR + 5), _fill(3, H0 + 2 * HOUR)])
    rows = [_row(H0), FULL_ROW]
    assert store.fold_fills(A, rows, from_ms=None, to_ms=H0 + 2 * HOUR, fills_n=2)
    return store


def test_folding_replaces_fills_with_rows(store: ChainStore) -> None:
    _folded(store)
    assert store.fill_history(A, 0, FOREVER) == FillHistory(
        H0 + 2 * HOUR, (_row(H0), FULL_ROW), (_fill(3, H0 + 2 * HOUR),)
    )
    assert store.fills(A, 0, FOREVER) == (_fill(3, H0 + 2 * HOUR),)
    assert store.oldest_fill_ms(A) == H0 + 2 * HOUR


def test_folding_twice_appends_and_moves_the_mark(store: ChainStore) -> None:
    _folded(store)
    later = _row(H0 + 2 * HOUR, "ETH")
    assert store.fold_fills(A, [later], from_ms=H0 + 2 * HOUR, to_ms=H0 + DAY, fills_n=1)
    history = store.fill_history(A, 0, FOREVER)
    assert (history.folded_to_ms, history.hours) == (H0 + DAY, (_row(H0), FULL_ROW, later))
    assert history.fills == ()
    assert store.oldest_fill_ms(A) is None


def test_window_start_takes_the_nearest_hour(store: ChainStore) -> None:
    _folded(store)
    for start_ms, hours_n in ((H0, 2), (H0 + HOUR // 2, 2), (H0 + HOUR // 2 + 1, 1), (H0 + DAY, 0)):
        assert len(store.fill_history(A, start_ms, FOREVER).hours) == hours_n
    assert store.fill_history(A, 0, H0 + HOUR).hours == (_row(H0),)


def test_only_spot_fills_still_move_the_mark(store: ChainStore) -> None:
    """现货不进汇总，但明细照样删，折叠点照样推进。"""
    store.upsert_fills([_fill(1, H0)])
    assert store.fold_fills(A, [], from_ms=None, to_ms=H0 + DAY, fills_n=1)
    assert store.fill_history(A, 0, FOREVER) == FillHistory(H0 + DAY)


@pytest.mark.parametrize(
    ("from_ms", "fills_n"), [(None, 2), (H0 + HOUR, 1), (H0 + 2 * HOUR, 0), (H0 + 2 * HOUR, 2)]
)
def test_stale_plans_change_nothing(store: ChainStore, from_ms: int | None, fills_n: int) -> None:
    """计算期间折叠点动过，或者这一段多了、少了明细：放弃，留给下一轮。"""
    before = _folded(store).fill_history(A, 0, FOREVER)
    rows = [_row(H0 + 2 * HOUR)]
    assert not store.fold_fills(A, rows, from_ms=from_ms, to_ms=H0 + DAY, fills_n=fills_n)
    assert store.fill_history(A, 0, FOREVER) == before


def test_unknown_address(store: ChainStore) -> None:
    assert store.fill_history(B, 0, FOREVER) == FillHistory()
    assert store.oldest_fill_ms(B) is None
    assert not store.fold_fills(B, [], from_ms=None, to_ms=H0, fills_n=0)
    store.upsert_fills([_fill(1, H0, index=2)])
    assert store.fill_history(B, 0, FOREVER).folded_to_ms is None


@pytest.mark.parametrize("to_ms", [H0 + 2 * HOUR, H0 + HOUR, H0 + 3 * HOUR + 1])
def test_the_mark_must_be_a_later_whole_hour(store: ChainStore, to_ms: int) -> None:
    _folded(store)
    with pytest.raises(ValueError, match="整点且向后推进"):
        store.fold_fills(A, [], from_ms=H0 + 2 * HOUR, to_ms=to_ms, fills_n=0)


def test_late_fills_of_a_folded_period_are_dropped(store: ChainStore) -> None:
    """接口还给得出折过的时段（例如画像丢了、整个窗口重取）：再收一遍就重复计了。"""
    before = _folded(store).fill_history(A, 0, FOREVER)
    offered = [_fill(1, H0 + 5), _fill(2, H0 + 2 * HOUR - 1), _fill(3, H0 + 2 * HOUR)]
    other = _fill(9, H0 + 5, index=2)
    assert store.upsert_fills([*offered, other]) == 2
    assert store.fill_history(A, 0, FOREVER) == before
    assert store.fills(B, 0, FOREVER) == (other,)


def test_rewriting_a_fill_replaces_it(store: ChainStore) -> None:
    first = _fill(1, H0)
    assert store.upsert_fills([first, replace(first, fee_usd=None)]) in (1, 2)
    assert store.upsert_fills([replace(first, price=5.0)]) == 1
    assert store.fills(A, 0, FOREVER) == (replace(first, price=5.0),)


# ---------------------------------------------------------------- 清理


def test_prune_drops_fills_and_rows_of_every_address(store: ChainStore) -> None:
    _folded(store)
    store.upsert_fills([_fill(1, H0 - 9 * DAY, 2), _fill(2, H0 + 1, 2), _fill(3, H0 + DAY, 2)])
    assert store.prune({"hl_fills": H0 + HOUR}) == {"hl_fills": 2}, "行数只算明细"
    assert store.fill_history(A, 0, FOREVER) == FillHistory(
        H0 + 2 * HOUR, (FULL_ROW,), (_fill(3, H0 + 2 * HOUR),)
    )
    assert store.fills(B, 0, FOREVER) == (_fill(3, H0 + DAY, 2),)
    assert store.prune({"hl_fills": H0 + 2 * HOUR - 1}) == {"hl_fills": 0}
    assert store.fill_history(A, 0, FOREVER).hours == (FULL_ROW,), "这一小时还没有整个过期"
    assert store.prune({"hl_fills": FOREVER}) == {"hl_fills": 2}
    assert store.fill_history(A, 0, FOREVER) == FillHistory(H0 + 2 * HOUR)


def test_prune_uses_short_transactions(repo: ChainRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    """按地址、每段最多一天；中间没有明细的日子不空转。"""
    days = (0, 1, 2, 9, 10)
    repo.upsert_fills([_fill(i, H0 + day * DAY + 1) for i, day in enumerate(days)])
    sizes: list[int] = []
    write = repo._db.write

    def spy(op: str, fn: Any) -> Any:
        done = write(op, fn)
        if op == "prune":
            sizes.append(done)
        return done

    monkeypatch.setattr(repo._db, "write", spy)
    assert repo.prune({"hl_fills": H0 + 10 * DAY}) == {"hl_fills": 4}
    assert max(sizes) == 1


# ---------------------------------------------------------------- 真实现


def test_a_failed_fold_leaves_everything_in_place(repo: ChainRepo) -> None:
    """汇总写到一半出错：明细没删、折叠点没动。"""
    repo.upsert_fills([_fill(1, H0)])
    before = repo.fill_history(A, 0, FOREVER)
    with pytest.raises(Exception, match="fold_fills"):
        repo.fold_fills(A, [_row(H0), _row(H0)], from_ms=None, to_ms=H0 + DAY, fills_n=1)
    assert repo.fill_history(A, 0, FOREVER) == before


def test_addresses_are_stored_once(repo: ChainRepo, tmp_path: Path) -> None:
    repo.upsert_fills([_fill(i, H0 + i, index) for index in (1, 2) for i in range(50)])
    with closing(sqlite3.connect(tmp_path / "chain.db")) as raw:
        assert raw.execute("SELECT id, address FROM hl_fill_addresses ORDER BY id").fetchall() in (
            [(1, A), (2, B)], [(1, B), (2, A)],
        )  # fmt: skip
        plans = [
            [row[3] for row in raw.execute(f"EXPLAIN QUERY PLAN {sql}")]
            for sql in (
                "SELECT * FROM hl_fills WHERE addr_id=1 AND ts_ms>=1 ORDER BY ts_ms, tid",
                "SELECT min(ts_ms) FROM hl_fills WHERE addr_id=1",
                "DELETE FROM hl_fills WHERE addr_id=1 AND ts_ms<9",
                "SELECT * FROM hl_fill_hours WHERE addr_id=1 AND hour_ms>1 ORDER BY hour_ms",
            )
        ]
    assert all(len(plan) == 1 and plan[0].startswith("SEARCH") for plan in plans), plans
