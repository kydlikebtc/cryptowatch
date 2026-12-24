"""一轮扫描的限流开销估算：必须与采集器真实花掉的一致（加了请求却忘了改估算，这里会失败）。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from netkit.ratelimit import TokenBucket
from squeeze import collectors
from squeeze.collectors.config import CollectorSettings
from squeeze.domain import ScanLoad

SYMBOLS = 3


class _MeteredBucket(TokenBucket):
    """记下实际取走多少令牌的令牌桶；按速率区分是哪个分组。"""

    spent: dict[float, float]

    def __init__(self, rate_per_s: float, capacity: float, **extra: Any) -> None:
        super().__init__(rate_per_s, capacity, **extra)
        self._own_rate = rate_per_s
        self.spent.setdefault(rate_per_s, 0.0)

    async def acquire(self, cost: float = 1.0) -> float:
        self.spent[self._own_rate] += cost
        return await super().acquire(cost)


@pytest.fixture
def spent(monkeypatch: pytest.MonkeyPatch) -> dict[float, float]:
    meter: dict[float, float] = {}
    monkeypatch.setattr(_MeteredBucket, "spent", meter, raising=False)
    monkeypatch.setattr(collectors, "TokenBucket", _MeteredBucket)
    return meter


@pytest.fixture
def distinct(settings: CollectorSettings) -> CollectorSettings:
    """各分组的速率互不相同，才分得清钱花在哪个桶里。"""
    return settings.model_copy(
        update={
            "binance_weight_per_s": 1e6 + 1,
            "binance_data_rps": 1e6 + 2,
            "binance_spot_weight_per_s": 1e6 + 3,
            "okx_public_rps": 1e6 + 4,
            "okx_rubik_rps": 1e6 + 5,
        }
    )


async def _one_round(collector: Any) -> dict[float, float]:
    """按扫描编排的顺序走一轮，返回估算的开销（速率 → 令牌数）。"""
    try:
        await collector.fetch_universe()
        await collector.fetch_spot_bases()
        await collector.fetch_deep([f"SYM{i}" for i in range(SYMBOLS)])
        loads: tuple[ScanLoad, ...] = collector.scan_loads(SYMBOLS)
    finally:
        await collector.aclose()
    return {load.rate_per_s: load.cost for load in loads}


@respx.mock
async def test_binance_estimate_matches_what_a_round_really_spends(
    distinct: CollectorSettings,
    now_ms: int,
    fake_sleep: Any,
    load_fixture: Any,
    spent: dict[float, float],
) -> None:
    fapi, spot = "https://fapi.binance.com", "https://api.binance.com"
    for path, name in (
        ("/fapi/v1/exchangeInfo", "exchangeInfo"),
        ("/fapi/v1/ticker/24hr", "ticker_24hr"),
        ("/fapi/v1/premiumIndex", "premiumIndex"),
        ("/fapi/v1/fundingInfo", "fundingInfo"),
    ):
        respx.get(f"{fapi}{path}").respond(json=load_fixture("binance", name))
    respx.get(f"{spot}/api/v3/exchangeInfo").respond(
        json=load_fixture("binance", "spot_exchangeInfo")
    )
    # 单标的请求一律「合约不存在」：不重试，但令牌照花。
    respx.route(host="fapi.binance.com").respond(
        400, json=load_fixture("binance", "error_bad_symbol")
    )
    collector = collectors.build_binance_collector(
        distinct, clock=FixedClock(now_ms), sleep=fake_sleep
    )
    assert await _one_round(collector) == spent


@respx.mock
async def test_okx_estimate_matches_what_a_round_really_spends(
    distinct: CollectorSettings,
    now_ms: int,
    fake_sleep: Any,
    load_fixture: Any,
    spent: dict[float, float],
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        single = params.get("instId") not in (None, "ANY")
        return httpx.Response(
            200, json=load_fixture("okx", "rubik_error") if single else {"code": "0", "data": []}
        )

    respx.route(host="www.okx.com").mock(side_effect=reply)
    collector = collectors.build_okx_collector(distinct, clock=FixedClock(now_ms), sleep=fake_sleep)
    assert await _one_round(collector) == spent


def _slowest(collector: Any, symbols: int) -> tuple[str, float]:
    load = max(collector.scan_loads(symbols), key=lambda item: item.min_s)
    return load.group, load.min_s


def test_defaults_are_bound_by_the_statistics_endpoints() -> None:
    """默认限流下 150 个合约：币安 236 秒、OKX 148 秒，都卡在统计类端点上。"""
    s, clock = CollectorSettings(http_proxy=None), FixedClock(0)
    binance = collectors.build_binance_collector(s, clock=clock)
    okx = collectors.build_okx_collector(s, clock=clock)
    assert _slowest(binance, 150) == ("data", 236.0)
    assert _slowest(okx, 150) == ("rubik", 148.0)
    assert _slowest(okx, 0)[1] == 0.0  # 桶里的存量够用时不用等


def test_load_never_goes_negative() -> None:
    assert ScanLoad(group="x", cost=5, rate_per_s=2.0, burst=10).min_s == 0.0
    assert ScanLoad(group="x", cost=30, rate_per_s=2.0, burst=10).min_s == 10.0
