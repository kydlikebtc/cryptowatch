"""深扫编排工具：受控并发、单项失败隔离、错误收集。"""

from __future__ import annotations

import asyncio

import pytest

from squeeze.collectors.deep import ErrorLog, guarded, map_bounded
from squeeze.collectors.errors import CollectorError


async def test_map_bounded_caps_concurrency_and_keeps_order() -> None:
    in_flight = 0
    peak = 0

    async def work(n: int) -> int:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.005)
        in_flight -= 1
        return n * 2

    assert await map_bounded(list(range(10)), work, concurrency=3) == [n * 2 for n in range(10)]
    assert peak == 3


async def test_map_bounded_rejects_bad_concurrency() -> None:
    async def work(n: int) -> int:
        return n

    with pytest.raises(ValueError, match="concurrency"):
        await map_bounded([1], work, concurrency=0)


async def test_guarded_returns_default_on_collector_error() -> None:
    seen: list[Exception] = []

    async def boom() -> int:
        raise CollectorError("x")

    async def fine() -> int:
        return 7

    assert await guarded(boom(), default=-1, on_error=seen.append) == -1
    assert await guarded(fine(), default=-1, on_error=seen.append) == 7
    assert len(seen) == 1


async def test_guarded_lets_programming_errors_through() -> None:
    async def bug() -> int:
        raise TypeError("bug")

    with pytest.raises(TypeError):
        await guarded(bug(), default=0, on_error=lambda _e: None)


def test_error_log_pop_clears_and_caps() -> None:
    log = ErrorLog(limit=2)
    log.add("a")
    log.add("b")
    log.add("c")
    assert log.pop() == ("a", "b")
    assert log.dropped == 0
    assert log.pop() == ()


async def test_scan_symbols_survives_unexpected_exception_and_dedupes() -> None:
    from common.logging import get_logger
    from squeeze.collectors.deep import scan_symbols
    from squeeze.domain import DeepRow

    calls: list[str] = []

    async def scan_one(inst_id: str) -> tuple[DeepRow | None, dict[str, CollectorError]]:
        calls.append(inst_id)
        if inst_id == "BAD":
            raise RuntimeError("意外")
        if inst_id == "EMPTY":
            return None, {}
        return DeepRow("okx", inst_id), {"top_ls": CollectorError("x")}

    errors = ErrorLog(limit=10)
    rows = await scan_symbols(
        ["A", "BAD", "A", "EMPTY"],
        scan_one,
        exchange="okx",
        concurrency=2,
        errors=errors,
        log=get_logger("test"),
    )
    assert calls.count("A") == 1
    assert [r.inst_id for r in rows] == ["A"]
    popped = errors.pop()
    assert any(e.startswith("okx:BAD:unexpected:RuntimeError") for e in popped)
    assert any(e.startswith("okx:EMPTY:all_parts_failed:无数据") for e in popped)
    assert any(e.startswith("okx:A:top_ls:") for e in popped)
