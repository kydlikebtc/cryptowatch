"""归因回填：窗口在主机休眠时过了放弃期限，也要真的试过一次才放弃；老窗口不挤占新窗口。"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from contract import SqueezeRules
from netkit.errors import ExchangeApiError, HttpRequestError, HttpStatusError
from squeeze.attribution import BackfillConfig, backfill
from squeeze.domain import Kline
from squeeze.storage import SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_klines

from .test_attribution import (
    ALL_EXPIRED,
    CFG,
    HOUR_MS,
    M15,
    T0,
    _collector,
    _signal,
    _StuckCollector,
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'a.db'}"))
    yield repo
    repo.close()


async def test_window_that_expired_during_a_long_sleep_is_tried_before_giving_up(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """触发后睡了 60 小时：4h 窗口从没试过，而给 24h 取的 K 线本来就覆盖它。"""
    _signal(repo)
    collector = _collector(80)
    now = T0 + 60 * HOUR_MS
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    assert (report.filled, report.given_up, report.errors) == (3, 0, ())
    assert collector.calls == [("fetch_klines_15m", ("AAAUSDT", T0, T0 + 48 * HOUR_MS))]
    assert [w for w, _ in repo.recent_signals(1)[0].outcomes] == [4, 24, 48]
    assert repo.given_up_windows(0) == frozenset()


@pytest.mark.parametrize("trouble", ["request_failed", "timed_out", "over_quota", "breaker"])
async def test_expired_window_that_was_not_really_tried_waits_for_the_next_round(
    repo: SqueezeRepo, rules: SqueezeRules, trouble: str
) -> None:
    signal_id = _signal(repo)
    limits: dict[str, object] = {}
    collector: FakeCollector = _collector(80, fail=frozenset({"fetch_klines_15m"}))
    if trouble == "timed_out":
        collector, limits = _StuckCollector(name="binance"), {"budget_s": 0.05}
    elif trouble == "over_quota":
        fresh_ms = ALL_EXPIRED - 5 * HOUR_MS
        _signal(repo, inst_id="NEWUSDT", triggered_ms=fresh_ms)
        collector = FakeCollector(
            name="binance", klines={"NEWUSDT": make_klines(fresh_ms, [100.0] * 16)}
        )
        limits = {"max_signals": 1}
    elif trouble == "breaker":
        _signal(repo)
        limits = {"max_consecutive_failures": 1}
    cfg = dataclasses.replace(CFG, **limits)  # type: ignore[arg-type]
    first = await asyncio.wait_for(
        backfill(repo, {"binance": collector}, rules.signals, now_ms=ALL_EXPIRED, cfg=cfg),
        timeout=5,
    )
    assert first.given_up == 0
    assert len(collector.calls) == 1
    assert repo.given_up_windows(0) == frozenset()

    back = _collector(80)
    await backfill(repo, {"binance": back}, rules.signals, now_ms=ALL_EXPIRED + M15, cfg=CFG)
    stored = next(s for s in repo.recent_signals(9) if s.id == signal_id)
    assert [w for w, _ in stored.outcomes] == [4, 24, 48, 72]


async def test_expired_windows_only_use_what_the_live_ones_leave(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """名额不够时先给还在期限内的；同一所里也排在它们后面，时间预算用完了先丢老的。"""
    for i in range(3):
        _signal(repo, inst_id=f"OLD{i}USDT", triggered_ms=T0 + i)
    live = [f"NEW{i}USDT" for i in range(2)]
    for inst_id in live:
        _signal(repo, inst_id=inst_id, triggered_ms=ALL_EXPIRED - 5 * HOUR_MS)
    collector = FakeCollector(name="binance")
    cfg = BackfillConfig(give_up_h=48.0, max_signals=4)
    await backfill(repo, {"binance": collector}, rules.signals, now_ms=ALL_EXPIRED, cfg=cfg)
    asked = [arg[0] for _, arg in collector.calls]  # type: ignore[index]
    assert asked == [*live, "OLD0USDT", "OLD1USDT"]


_GONE = [
    HttpStatusError("Invalid symbol", path="/fapi/v1/klines", status=400, body="{}"),
    ExchangeApiError("Instrument ID doesn't exist", path="/api/v5/market", code="51001"),
]
_PASSING = [
    HttpStatusError("Forbidden", path="/fapi/v1/klines", status=403, body=""),
    ExchangeApiError("Service temporarily unavailable", path="/api/v5/market", code="50001"),
    HttpRequestError("网络错误", path="/fapi/v1/klines", attempts=4),
]


class _RefusingCollector(FakeCollector):
    """K 线请求一律以给定的异常告终。"""

    error: Exception

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self.calls.append(("fetch_klines_15m", inst_id))
        raise self.error


@pytest.mark.parametrize("error", _GONE)
async def test_contract_the_exchange_no_longer_has_is_settled_at_once(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """交易所明确说没有这个合约：过了期限就了结，不每轮再问，也不算故障去触发熔断。"""
    for i in range(4):
        _signal(repo, inst_id=f"GONE{i}USDT")
    caplog.set_level(logging.WARNING)
    collector = _RefusingCollector(name="binance")
    collector.error = error
    cfg = dataclasses.replace(CFG, max_consecutive_failures=2)
    for _ in range(2):
        await backfill(repo, {"binance": collector}, rules.signals, now_ms=ALL_EXPIRED, cfg=cfg)
    assert len(collector.calls) == 4
    assert len(repo.given_up_windows(0)) == 4 * 4
    logged = [vars(r)["ctx"] for r in caplog.records if r.getMessage() == "backfill_given_up"]
    assert {e["cause"] for e in logged} == {type(error).__name__}


@pytest.mark.parametrize("error", _GONE)
async def test_live_window_of_a_missing_contract_is_still_a_failure(
    repo: SqueezeRepo, rules: SqueezeRules, error: Exception
) -> None:
    """4h 已过期、24h 还在期限内：前者了结，后者照旧报错、下一轮再试。"""
    signal_id = _signal(repo)
    collector = _RefusingCollector(name="binance")
    collector.error = error
    now = T0 + 60 * HOUR_MS
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    assert repo.given_up_windows(0) == frozenset({(signal_id, 4)})
    assert any("AAAUSDT" in e for e in report.errors)


class _PartlyGoneCollector(FakeCollector):
    """`GONE` 开头的合约交易所已经没有了，其余照常。"""

    error: Exception

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        if inst_id.startswith("GONE"):
            raise self.error
        return await super().fetch_klines_15m(inst_id, start_ms, end_ms)


@pytest.mark.parametrize("error", _GONE)
async def test_a_batch_of_delistings_does_not_block_the_contracts_behind_it(
    repo: SqueezeRepo, rules: SqueezeRules, error: Exception
) -> None:
    """下架合约的窗口还在期限内，每轮都排在最前面：计入熔断的话，后面正常的合约要被堵上好几天。"""
    for i in range(3):
        _signal(repo, inst_id=f"GONE{i}USDT")
    alive = _signal(repo, inst_id="LIVEUSDT", triggered_ms=T0 + M15)
    collector = _PartlyGoneCollector(
        name="binance", klines={"LIVEUSDT": make_klines(T0 + M15, [100.0] * 16)}
    )
    collector.error = error
    cfg = dataclasses.replace(CFG, max_consecutive_failures=2)
    now = T0 + 5 * HOUR_MS
    report = await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=cfg)
    assert (report.filled, len(report.errors)) == (1, 3)
    stored = next(s for s in repo.recent_signals(9) if s.id == alive)
    assert [w for w, _ in stored.outcomes] == [4]
    assert repo.given_up_windows(0) == frozenset()  # 还在期限内，不提前放弃


@pytest.mark.parametrize("error", _PASSING)
async def test_refusals_that_may_pass_do_not_settle_anything(
    repo: SqueezeRepo, rules: SqueezeRules, error: Exception
) -> None:
    _signal(repo)
    collector = _RefusingCollector(name="binance")
    collector.error = error
    report = await backfill(
        repo, {"binance": collector}, rules.signals, now_ms=ALL_EXPIRED, cfg=CFG
    )
    assert (report.given_up, len(report.errors)) == (0, 1)
    assert repo.given_up_windows(0) == frozenset()
