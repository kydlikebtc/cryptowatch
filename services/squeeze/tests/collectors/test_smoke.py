"""冒烟脚本的编排逻辑（不连网，用桩采集器）。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from common.clock import FixedClock
from squeeze.collectors.smoke import run_smoke
from squeeze.domain import DeepRow, Kline, MarketRow, OiPoint, SourceHealth

M15 = 900_000


class StubCollector:
    name = "binance"

    def __init__(self, *, fail_universe: bool = False) -> None:
        self.fail_universe = fail_universe
        self.deep_requested: list[str] = []
        self.kline_range: tuple[str, int, int] | None = None
        self.closed = False

    async def fetch_universe(self) -> list[MarketRow]:
        if self.fail_universe:
            raise RuntimeError("boom")
        return [
            MarketRow("binance", f"C{i}", f"C{i}USDT", 1.0, float(i), float(i) * 1e6, -0.01)
            for i in range(1, 6)
        ]

    async def fetch_spot_bases(self) -> frozenset[str]:
        return frozenset({"C1", "C2"})

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        self.deep_requested = list(inst_ids)
        kline = Kline(0, 1.0, 1.0, 1.0, 1.0, 1.0)
        return [
            DeepRow(
                "binance",
                inst_id,
                oi_usd=5e6,
                oi_hist=(OiPoint(0, 1.0),),
                fr_int_h=4,
                klines_1d=(kline,),
                klines_4h=(kline,),
            )
            for inst_id in inst_ids
        ]

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self.kline_range = (inst_id, start_ms, end_ms)
        return [Kline(start_ms, 1.0, 1.0, 1.0, 1.0)]

    def health(self) -> SourceHealth:
        return SourceHealth(source="binance.rest", ok=True, last_ok_ms=1, latency_ms=2)

    def pop_errors(self) -> tuple[str, ...]:
        return ("binance:X:top_ls:HttpStatusError",)

    async def aclose(self) -> None:
        self.closed = True


async def test_run_smoke_summarises_top_volume_symbols() -> None:
    stub = StubCollector()
    summary = await run_smoke(stub, deep_n=3, clock=FixedClock(10 * M15 + 123))
    # 按成交额取前 3 个做深扫。
    assert stub.deep_requested == ["C5USDT", "C4USDT", "C3USDT"]
    assert summary["exchange"] == "binance"
    assert summary["ok"] is True
    assert summary["universe"] == 5
    assert summary["spot_bases"] == 2
    assert summary["no_spot"] == 3
    assert summary["with_funding"] == 5
    assert len(summary["deep"]) == 3
    assert summary["deep"][0]["inst_id"] == "C5USDT"
    assert summary["deep"][0]["oi_hist_points"] == 1
    assert summary["health"]["ok"] is True
    assert summary["errors"] == ["binance:X:top_ls:HttpStatusError"]
    # 15m K 线取「最近 8 根已收盘」：右边界对齐到当前 15 分钟周期的起点。
    assert stub.kline_range == ("C5USDT", 2 * M15, 10 * M15)
    assert summary["klines_15m"] == 1


async def test_run_smoke_reports_failure_instead_of_raising() -> None:
    summary = await run_smoke(StubCollector(fail_universe=True), deep_n=3)
    assert summary["ok"] is False
    assert "RuntimeError" in summary["error"]


@pytest.mark.parametrize(("fail", "expected"), [(False, 0), (True, 1)])
async def test_main_async_exit_code(
    monkeypatch: pytest.MonkeyPatch, fail: bool, expected: int
) -> None:
    from squeeze.collectors import smoke

    stubs = [StubCollector(), StubCollector(fail_universe=fail)]
    monkeypatch.setattr(smoke, "build_binance_collector", lambda _s: stubs[0])
    monkeypatch.setattr(smoke, "build_okx_collector", lambda _s: stubs[1])
    assert await smoke._main_async() == expected
    assert all(stub.closed for stub in stubs)
