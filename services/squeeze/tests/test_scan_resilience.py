"""扫描的故障面：健康如实（真实采集器 + 录制响应）、单所超时不拖住另一所。"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze.app import OUTAGE_RETRY_S
from squeeze.attribution import BackfillConfig
from squeeze.collecting import ScanBudget
from squeeze.collectors import CollectorSettings, build_binance_collector
from squeeze.scan import SourcesDownError, run_scan
from squeeze.storage import SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_scenario

FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "exchanges" / "binance"
NOW = 1_797_650_200_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)


def _load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'scan.db'}"))
    yield repo
    repo.close()


async def _no_sleep(_seconds: float) -> None:
    return None


def _settings() -> CollectorSettings:
    return CollectorSettings(
        http_proxy=None,
        http_max_retries=1,
        http_backoff_base_s=0.0,
        http_backoff_max_s=0.0,
        binance_weight_per_s=1e6,
        binance_weight_burst=1e6,
        binance_data_rps=1e6,
        binance_data_burst=1e6,
        binance_spot_weight_per_s=1e6,
        binance_spot_weight_burst=1e6,
    )


def _mock_healthy_round(exchange_info: httpx.Response | None = None) -> None:
    """全市场与现货清单正常；深扫只有持仓量取得到，其余子项按「合约不存在」返回 400
    （不影响数据源健康）。

    `exchange_info` 给了就只把 exchangeInfo 换成它（其余端点照常）。
    """
    respx.get(f"{FAPI}/fapi/v1/exchangeInfo").mock(
        return_value=exchange_info or httpx.Response(200, json=_load("exchangeInfo"))
    )
    respx.get(f"{FAPI}/fapi/v1/ticker/24hr").respond(json=_load("ticker_24hr"))
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(json=_load("premiumIndex"))
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(json=_load("fundingInfo"))
    respx.get(f"{SPOT}/api/v3/exchangeInfo").respond(json=_load("spot_exchangeInfo"))
    respx.get(f"{FAPI}/fapi/v1/openInterest").respond(json=_load("openInterest_BTCUSDT"))
    respx.route(host="fapi.binance.com").respond(400, json=_load("error_bad_symbol"))


def _mock_all(response: httpx.Response) -> None:
    respx.route(host__in=["fapi.binance.com", "api.binance.com"]).mock(return_value=response)


async def _health_after_failure(
    repo: SqueezeRepo, rules: SqueezeRules, failure: httpx.Response, *, exchange_info_only: bool
) -> tuple[Any, Any]:
    """先跑一轮正常的，再跑一轮故障的；返回两轮 core.data_health 里的 binance.rest。"""
    collector = build_binance_collector(_settings(), clock=FixedClock(NOW), sleep=_no_sleep)
    try:
        with respx.mock:
            _mock_healthy_round()
            first = await run_scan([collector], repo, rules, FixedClock(NOW), CFG)
        with respx.mock:
            if exchange_info_only:
                _mock_healthy_round(failure)
            else:
                _mock_all(failure)
            with pytest.raises(SourcesDownError) as down:
                await run_scan([collector], repo, rules, FixedClock(NOW), CFG)
    finally:
        await collector.aclose()
    return first.core.data_health[0], down.value.core.data_health[0]


@pytest.mark.parametrize(
    ("failure", "exchange_info_only", "needle"),
    [
        (httpx.Response(403, text="Forbidden"), False, "403"),
        (httpx.Response(451, text="Unavailable For Legal Reasons"), False, "451"),
        (httpx.Response(500), False, "500"),
        (httpx.Response(418, headers={"Retry-After": "7200"}), False, "418"),
        (httpx.Response(200, json={"symbols": "not-a-list"}), True, "ResponseFormatError"),
        (httpx.Response(200, json={"symbols": []}), True, "全市场行情为空"),
    ],
)
async def test_real_collector_health_is_truthful_when_universe_fails(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    failure: httpx.Response,
    exchange_info_only: bool,
    needle: str,
) -> None:
    """R-02 / R-04：真实 HttpClient + HealthTracker 经过 run_scan，故障当轮就必须如实上报。"""
    before, after = await _health_after_failure(
        repo, rules, failure, exchange_info_only=exchange_info_only
    )
    assert (before.source, before.ok, before.error) == ("binance.rest", True, None)
    assert after.ok is False
    assert after.error is not None
    assert needle in after.error
    assert after.last_ok_ms == NOW  # 上一轮成功的时刻保留，前端据此显示「上次成功 xx 前」


async def test_real_collector_first_round_failure_reports_real_reason(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    collector = build_binance_collector(_settings(), clock=FixedClock(NOW), sleep=_no_sleep)
    try:
        with respx.mock:
            _mock_all(httpx.Response(403))
            with pytest.raises(SourcesDownError) as down:
                await run_scan([collector], repo, rules, FixedClock(NOW), CFG)
    finally:
        await collector.aclose()
    (health,) = down.value.core.data_health
    assert health.ok is False
    assert health.error is not None
    assert "尚未发出请求" not in health.error
    assert health.last_ok_ms is None


# ---------------------------------------------------------------- R-01：时间预算


class _HangingCollector(FakeCollector):
    """`hang` 里列出的方法永远不返回（模拟网络黑洞）。"""

    hang: frozenset[str] = frozenset()

    async def _maybe_hang(self, method: str) -> None:
        if method in self.hang:
            await asyncio.Event().wait()

    async def fetch_universe(self):  # type: ignore[no-untyped-def]
        await self._maybe_hang("fetch_universe")
        return await super().fetch_universe()

    async def fetch_deep(self, inst_ids):  # type: ignore[no-untyped-def]
        await self._maybe_hang("fetch_deep")
        return await super().fetch_deep(inst_ids)


def _hanging(base: FakeCollector, *methods: str) -> _HangingCollector:
    fields = {f.name: getattr(base, f.name) for f in dataclasses.fields(base)}
    collector = _HangingCollector(**fields)
    collector.hang = frozenset(methods)
    return collector


@pytest.mark.parametrize("method", ["fetch_universe", "fetch_deep"])
async def test_slow_exchange_is_cut_off_and_the_other_still_publishes(
    repo: SqueezeRepo, rules: SqueezeRules, method: str
) -> None:
    binance, okx = make_scenario(NOW)
    stuck = _hanging(binance, method)
    result = await asyncio.wait_for(
        run_scan(
            [stuck, okx], repo, rules, FixedClock(NOW), CFG, budget=ScanBudget(exchange_s=0.05)
        ),
        timeout=5,
    )
    assert [(c.exchange, c.sym) for c in result.squeeze.candidates] == [("okx", "HOT")]
    assert any(e.startswith("binance") and "超时" in e for e in result.squeeze.run.errors)
    health = {h.source: h for h in result.core.data_health}
    assert health["binance.rest"].ok is False
    assert "超时" in (health["binance.rest"].error or "")
    assert health["okx.rest"].ok is True


async def test_no_budget_means_no_timeout(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    result = await run_scan(list(make_scenario(NOW)), repo, rules, FixedClock(NOW), CFG)
    assert len(result.squeeze.candidates) == 3


def test_scan_budget_rejects_non_positive() -> None:
    with pytest.raises(ValueError, match="exchange_s"):
        ScanBudget(exchange_s=0)


# ---------------------------------------------------------------- R-03：封禁期内整所停手


@respx.mock
async def test_deep_scan_stops_hitting_a_banned_host() -> None:
    """全程 418 + Retry-After: 7200：150 个标的的深扫不能再发出上千个请求把封禁越续越长。"""
    route = respx.route(host="fapi.binance.com").respond(418, headers={"Retry-After": "7200"})
    collector = build_binance_collector(_settings(), clock=FixedClock(NOW), sleep=_no_sleep)
    try:
        rows = await collector.fetch_deep([f"SYM{i}USDT" for i in range(150)])
        health = collector.health()
    finally:
        await collector.aclose()
    assert rows == []
    assert route.call_count <= 2  # 只有最先并发出去的两个共享请求真正出网
    assert health.ok is False
    assert "418" in (health.error or "")


@respx.mock
async def test_early_retries_do_not_knock_on_a_banned_host(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """一所都采不到时约一分钟就重试：封禁记录跨轮保留，封禁期内的重试一个请求都不出网。"""
    route = respx.route(host__in=["fapi.binance.com", "api.binance.com"]).respond(
        418, headers={"Retry-After": "7200"}
    )
    clock = _TickingClock(NOW)
    collector = build_binance_collector(_settings(), clock=clock, sleep=_no_sleep)
    counts: list[int] = []
    try:
        for _ in range(4):
            with pytest.raises(SourcesDownError):
                await run_scan([collector], repo, rules, clock, CFG)
            counts.append(route.call_count)
            clock.now += int(OUTAGE_RETRY_S * 1000)
    finally:
        await collector.aclose()
    assert counts == [counts[0]] * 4


class _TickingClock:
    def __init__(self, now: int) -> None:
        self.now = now

    def now_ms(self) -> int:
        return self.now
