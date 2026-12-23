"""冒烟检查与命令入口：全部用假实现，不连网。"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

import chain.collectors.hl as hl
from chain.collectors.hl import __main__ as command
from chain.collectors.hl import probe, transport
from chain.collectors.hl.leaderboard import HlLeaderboardClient
from chain.collectors.hl.probe import run_checks
from chain.collectors.hl.stream import HlWsStream
from chain.collectors.hl.ws_transport import WsConfig, WsConnect, WsConnection, WsTransportError
from chain.domain import SRC_HL_LEADERBOARD, SmokeResult, StreamGap
from chain.ports import HlBudget, HlInfoSource, HlLeaderboardSource, HlStream
from chain.testing import (
    NOW_MS,
    FakeBudget,
    FakeHlInfo,
    FakeHlStream,
    ManualClock,
    assert_no_full_address,
    default_rules,
    make_account,
    make_ctx,
    make_settings,
    make_trade,
    synthetic_address,
)
from netkit import HealthTracker, RetryPolicy

from .hl_replay import FIXTURES

NAMES = [
    "hl.ws.trades",
    "hl.ws.activeAssetCtx",
    "hl.ws.clearinghouseState",
    "hl.clearinghouseState",
    "hl.userFillsByTime",
    "hl.metaAndAssetCtxs",
    "hl.leaderboard",
]


def _leaderboard(status: int = 200) -> HlLeaderboardClient:
    text = (FIXTURES / "leaderboard" / "leaderboard_sample.json").read_text(encoding="utf-8")
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text=text))
    return HlLeaderboardClient(
        httpx.AsyncClient(transport=transport),
        policy=RetryPolicy(0, 0.0, 0.0, 0.0, 0.0),
        health=HealthTracker(SRC_HL_LEADERBOARD, fail_threshold=3),
        clock=ManualClock(NOW_MS),
    )


def _by_name(results: tuple[SmokeResult, ...]) -> dict[str, SmokeResult]:
    assert [result.name for result in results] == NAMES
    for result in results:
        assert_no_full_address(result.detail)
    return {result.name: result for result in results}


async def test_all_checks_pass_and_use_an_address_from_the_stream() -> None:
    clock = ManualClock(NOW_MS)
    budget = FakeBudget(clock)
    trade = make_trade(tid=1, buyer=1, seller=2)
    stream = FakeHlStream(
        clock,
        trade_items=(StreamGap("BTC", 0, 1), trade),
        ctx_items=(make_ctx(),),
        account_items={trade.buyer: (make_account(1),)},
    )
    info = FakeHlInfo(clock, budget)
    results = await run_checks(
        info, stream, _leaderboard(), symbol="BTC", clock=clock, timeout_s=1.0
    )
    assert all(result.ok for result in _by_name(results).values())
    assert all(result.latency_ms is not None for result in results)
    assert stream.base.calls[-1] == ("accounts", (trade.buyer,))
    assert budget.spent == [(2, "cold"), (20, "cold"), (20, "cold")]


async def test_one_failure_does_not_stop_the_others() -> None:
    clock = ManualClock(NOW_MS)
    info = FakeHlInfo(clock, FakeBudget(clock), fail_addresses={probe.ZERO_ADDRESS})
    results = _by_name(
        await run_checks(
            info, FakeHlStream(clock), _leaderboard(403), symbol="BTC", clock=clock, timeout_s=0.05
        )
    )
    assert {name for name, result in results.items() if result.ok} == {"hl.metaAndAssetCtxs"}
    assert "没有结果" in results["hl.ws.trades"].detail
    assert "HttpStatusError" in results["hl.leaderboard"].detail
    assert results["hl.leaderboard"].latency_ms is None


async def test_failure_details_are_redacted() -> None:
    result = await probe._check("x", lambda: _raise(synthetic_address(5)), 1.0)
    assert not result.ok
    assert_no_full_address(result.detail)


async def _raise(address: str) -> str:
    raise RuntimeError(f"bad user {address}")


async def test_streams_that_end_early_are_failures() -> None:
    server_side_closed = HlWsStream(
        url="wss://example.test",
        connect=None,  # type: ignore[arg-type]
        config=None,  # type: ignore[arg-type]
        clock=ManualClock(NOW_MS),
        symbol="BTC",
    )
    await server_side_closed.aclose()
    with pytest.raises(RuntimeError, match="提前结束"):
        await probe._first_trade(server_side_closed, "BTC")
    with pytest.raises(RuntimeError, match="提前结束"):
        await probe._first(server_side_closed.ctx("BTC"))


# ---------------------------------------------------------------- 工厂
async def test_factories_build_the_ports() -> None:
    settings, clock = make_settings(), ManualClock(NOW_MS)
    weights = default_rules().universe.budget.weights
    info = hl.build_info_source(settings, FakeBudget(clock), weights, clock)
    stream = hl.build_stream(settings, clock)
    leaderboard = hl.build_leaderboard_source(settings, clock)
    assert isinstance(info, HlInfoSource)
    assert isinstance(stream, HlStream)
    assert isinstance(leaderboard, HlLeaderboardSource)
    for source in (info, stream, leaderboard):
        assert not source.health().ok
        await source.aclose()


async def test_smoke_never_raises_when_everything_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    def _no_ws(_: WsConfig) -> WsConnect:
        async def _connect(url: str) -> WsConnection:
            raise WsTransportError("连接失败: no route")

        return _connect

    def _client(**_: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(_down))

    monkeypatch.setattr(hl, "_SMOKE_TIMEOUT_S", 0.1)
    monkeypatch.setattr(hl, "websockets_connect", _no_ws)
    monkeypatch.setattr(hl, "build_async_client", _client)
    monkeypatch.setattr(transport, "PostJsonClient", _client)
    clock = ManualClock(NOW_MS)
    results = await hl.smoke(make_settings(http_max_retries=0), FakeBudget(clock), clock)
    assert [result.name for result in results] == NAMES
    assert not any(result.ok for result in results)


# ---------------------------------------------------------------- 命令入口
@pytest.fixture
def _restore_logging() -> Iterator[None]:
    """`main()` 会改进程级日志配置；不还原的话，别的包里检查日志内容的测试会跟着失败。"""
    root, httpx_log = logging.getLogger(), logging.getLogger("httpx")
    handlers, level, httpx_level = list(root.handlers), root.level, httpx_log.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    httpx_log.setLevel(httpx_level)


def _run(monkeypatch: pytest.MonkeyPatch, results: tuple[SmokeResult, ...]) -> int:
    async def _smoke(settings: Any, budget: HlBudget, clock: Any) -> tuple[SmokeResult, ...]:
        await budget.acquire(2, "cold")
        return results

    monkeypatch.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    monkeypatch.setattr(command, "smoke", _smoke)
    return command.main()


@pytest.mark.usefixtures("_restore_logging")
def test_exit_codes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    good, bad = SmokeResult("a", ok=True, detail="", latency_ms=1), SmokeResult("b", False, "x")
    assert _run(monkeypatch, (good,)) == 0
    assert _run(monkeypatch, (good, bad)) == 1
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (summary["event"], summary["failed"], summary["weight"]) == (
        "hl_smoke_summary",
        ["b"],
        2,
    )
    monkeypatch.delenv("RELAY_INGEST_SECRET")
    assert command.main() == 2


async def test_small_budget() -> None:
    budget = command.SmallBudget(ManualClock(NOW_MS))
    assert isinstance(budget, HlBudget)
    await budget.acquire(20, "cold")
    await budget.acquire(2, "hot")
    budget.note_rate_limited()
    usage = budget.usage()
    assert (usage.used_60s, dict(usage.by_category)) == (22, {"cold": 20, "hot": 2})
    assert usage.n_429_24h == 1
    for cost, category in ((0, "cold"), (61, "cold"), (1, "nope")):
        with pytest.raises(ValueError, match="预算参数非法"):
            await budget.acquire(cost, category)
