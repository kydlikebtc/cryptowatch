"""仓位变动表按地址汇总：首末两次变化、左闭右开、不全表扫。"""

from __future__ import annotations

from sqlalchemy import Connection, text

from chain.domain import HlPositionChange, PositionEdge
from chain.ports import ChainStore
from chain.storage.hl_flow import edge_statements
from chain.storage.repo import ChainRepo
from chain.testing import NOW_MS, synthetic_address

T0, T1, T2, T3 = (NOW_MS + i * 60_000 for i in range(4))
A, B = sorted((synthetic_address(1), synthetic_address(2)))


def _change(
    ts_ms: int, address: str, prev: float, new: float, symbol: str = "BTC"
) -> HlPositionChange:
    return HlPositionChange(ts_ms, address, symbol, prev, new, None, None, 97_000.0, None, "trade")


def test_edges_take_the_first_and_the_last_change(store: ChainStore) -> None:
    """乱序写入、最大最小的数量都在中间：取的是时刻的首末，不是数量的首末。"""
    store.insert_position_changes([
        _change(T2, A, 9.0, 3.0), _change(T0, A, 1.0, -5.0), _change(T1, A, -5.0, 9.0),
        _change(T1, B, 0.0, -2.0), _change(T1, A, 7.0, 8.0, "ETH"),
    ])  # fmt: skip
    assert store.position_edges("BTC", T0, T3) == (
        PositionEdge(A, T0, 1.0, -5.0, 3.0, 3),
        PositionEdge(B, T1, 0.0, -2.0, -2.0, 1),
    )


def test_edges_window_is_half_open_and_may_be_empty(store: ChainStore) -> None:
    store.insert_position_changes([_change(T0, A, 0.0, 1.0), _change(T1, A, 1.0, 2.0)])
    assert store.position_edges("BTC", T0, T1) == (PositionEdge(A, T0, 0.0, 1.0, 1.0, 1),)
    assert store.position_edges("BTC", T1, T1) == ()
    assert store.position_edges("BTC", T2, T3) == ()


def test_edges_only_read_the_time_window(repo: ChainRepo) -> None:
    """保留期内有近千万行：两条语句都必须按主键的时刻段定位，不许整表扫。"""

    def plan(conn: Connection) -> list[list[str]]:
        steps = []
        for statement in edge_statements("BTC", T0, T3):
            sql = statement.compile(conn.engine, compile_kwargs={"literal_binds": True})
            steps.append([row[3] for row in conn.execute(text(f"EXPLAIN QUERY PLAN {sql}"))])
        return steps

    for steps in repo._db.read("explain", plan):
        assert any("SEARCH" in s and "ts_ms>" in s and "ts_ms<" in s for s in steps), steps
        assert not any(s.startswith("SCAN") for s in steps), steps
