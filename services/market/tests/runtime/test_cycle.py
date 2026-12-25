"""一轮编排：六个块的发布、健康如实上报、周期门控、发布失败与重启恢复。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from contract import BlockEnvelope, parse_envelope
from market.domain import LastPrice, SourceHealth
from market.rules import MarketRules
from market.runtime.cycle import Cadences, Service, retention_ms
from market.runtime.testing import ManualClock
from market.runtime.tuning import DAY_MS, MINUTE_MS, Tuning, floor_minute
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo
from publish import Publisher

from .conftest import CalcSpy, Relay, Venues

SIX = ["options", "derivatives", "structure", "market", "ladder", "macro"]
MAIN = ["derivatives", "structure", "market", "ladder"]


def service(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, **overrides: object,
) -> Service:  # fmt: skip
    options: dict[str, object] = {"tuning": Tuning(catchup_max_min=30), **overrides}
    return Service(
        sources=venues.sources(),
        store=repo,
        rules=rules,
        clock=clock,
        publisher=publisher,
        cadences=Cadences(60, 300, 3600),
        symbol="BTC",
        book_depth_pct=3.0,
        stablecoin_days=14,
        **options,  # type: ignore[arg-type]
    )


async def test_first_cycle_publishes_all_six_blocks_with_their_cadence(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    report = await service(venues, repo, rules, clock, publisher).run_cycle()

    assert report.ok
    assert report.published
    assert list(report.blocks) == SIX == relay.names()
    cadence = {b["block"]: b["cadence_s"] for b in relay.blocks}
    assert cadence == {"options": 300, "macro": 3600, "derivatives": 60, "structure": 60,
                       "market": 60, "ladder": 60}  # fmt: skip
    for body in relay.blocks:
        envelope = parse_envelope(body["block"], body)  # 含 content_hash 校验
        assert envelope.generated_ms == clock.now_ms()
    assert all(h["X-Signature"] for h in relay.headers)
    assert set(calcs.seen["structure"].bars_by_venue) == {"binance", "bybit", "okx"}
    assert calcs.seen["market"].price is not None  # 没有实时价流时用 REST 快照


async def test_failed_collector_shows_up_in_published_data_health(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    venues.bybit.fail = {"fetch_oi"}
    venues.coinbase.ok = False
    venues.okx.hang = {"fetch_prices"}
    tuning = Tuning(catchup_max_min=30, collect_budget_ratio=0.005, cycle_budget_ratio=0.9)

    report = await service(venues, repo, rules, clock, publisher, tuning=tuning).run_cycle()

    assert report.ok  # 整轮照常完成并发布
    assert set(report.collect_errors) == {"bybit", "okx"}
    health = {h["source"]: h for h in relay.last("market")["payload"]["data_health"]}
    assert health["bybit.rest"]["ok"] is False
    assert "oi: CollectorError" in health["bybit.rest"]["error"]
    assert health["okx.rest"]["ok"] is False
    assert "时间预算" in health["okx.rest"]["error"]
    assert health["coinbase.rest"] == {"source": "coinbase.rest", "ok": False, "last_ok_ms": None,
                                       "latency_ms": None, "error": "连续失败"}  # fmt: skip
    assert health["binance.rest"]["ok"] is True
    assert set(health) >= {"hyperliquid.rest", "deribit.rest", "defillama.rest"}


async def test_options_and_macro_follow_their_own_cadence(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    svc = service(venues, repo, rules, clock, publisher)
    seen: list[list[str]] = []
    for _ in range(6):
        report = await svc.run_cycle()
        seen.append(list(report.blocks))
        clock.advance(MINUTE_MS - 50)  # 调度有抖动：每轮略早于整 60 秒
    assert seen == [SIX, MAIN, MAIN, MAIN, MAIN, ["options", *MAIN]]
    assert len(venues.deribit.called("fetch_chain")) == 2
    assert len(venues.defillama.calls) == 1
    assert calcs.seen["market"].options is not None  # 中间几轮沿用上一份 options


async def test_failed_options_round_is_retried_next_cycle(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    venues.deribit.fail = {"fetch_chain"}
    venues.defillama.fail = {"fetch_stablecoin_caps"}
    svc = service(venues, repo, rules, clock, publisher)

    first = await svc.run_cycle()
    assert "options" not in first.blocks
    assert "macro" in first.blocks
    assert "CollectorError" in calcs.seen["macro"].stablecoin_error
    assert calcs.seen["market"].options is None

    venues.deribit.fail = set()
    venues.defillama.fail = set()
    clock.advance(MINUTE_MS)
    second = await svc.run_cycle()
    assert list(second.blocks) == SIX
    assert calcs.seen["macro"].stablecoin_error is None


async def test_publish_failure_does_not_affect_the_next_cycle(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    svc = service(venues, repo, rules, clock, publisher)
    relay.status = 503
    failed = await svc.run_cycle()
    assert failed.published is False
    assert not failed.ok
    assert relay.blocks == []

    relay.status = 200
    clock.advance(MINUTE_MS)
    recovered = await svc.run_cycle()
    assert recovered.ok
    assert set(MAIN) <= set(relay.names())


async def test_broken_calculator_fails_the_report_but_other_blocks_still_publish(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    calcs.broken = {"structure"}
    report = await service(venues, repo, rules, clock, publisher).run_cycle()
    assert report.failed == ("structure",)
    assert report.published
    assert not report.ok
    assert "structure" not in relay.names()
    assert "market" in relay.names()


async def test_live_price_and_extra_health_are_wired_in(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy,
) -> None:  # fmt: skip
    note = SourceHealth("binance.ws", ok=False, error="行情流中断，已退回 REST 轮询")
    svc = service(
        venues, repo, rules, clock, publisher,
        live_price=lambda: LastPrice("binance", "BTC", 98_765.0, clock.now_ms()),
        extra_health=lambda: (note,),
    )  # fmt: skip
    await svc.run_cycle()
    assert calcs.seen["market"].price == 98_765.0
    assert note in calcs.seen["market"].health


async def test_prune_runs_with_retention_and_tolerates_storage_errors(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    cutoffs: list[int] = []

    def prune(cutoff_ms: int) -> int:
        cutoffs.append(cutoff_ms)
        raise StorageError("磁盘满了")

    monkeypatch.setattr(repo, "prune_before", prune)
    report = await service(venues, repo, rules, clock, publisher, retention_ms=DAY_MS).run_cycle()
    assert report.ok
    assert cutoffs == [clock.now_ms() - DAY_MS]


async def test_restart_resumes_from_the_database_without_refetching(
    venues: Venues, rules: MarketRules, clock: ManualClock, publisher: Publisher,
    relay: Relay, calcs: CalcSpy, tmp_path: Path,
) -> None:  # fmt: skip
    url = f"sqlite:///{tmp_path / 'market.db'}"
    first = open_repo(url)
    await service(venues, first, rules, clock, publisher).run_cycle()
    first.close()
    venues.bybit.calls.clear()
    venues.binance.calls.clear()

    clock.advance(2 * MINUTE_MS)
    second = open_repo(url)  # 进程重启：新仓储、新 Service
    try:
        report = await service(venues, second, rules, clock, publisher).run_cycle()
    finally:
        second.close()

    assert report.ok
    (call,) = venues.bybit.called("fetch_klines_1m")
    end_ms = floor_minute(clock.now_ms())
    assert call[2:] == (end_ms - 2 * MINUTE_MS, end_ms)  # 只拉停机期间的两根，不重拉已有的
    assert venues.binance.called("fetch_klines_htf") == []  # 高周期 K 线也没到新一根
    assert len(calcs.seen["structure"].bars_by_venue["bybit"]) == 32


def test_retention_never_drops_below_what_calculators_look_back(rules: MarketRules) -> None:
    floor_days = (rules.vp.month.naked_lookback + 1) * 31 + 1
    assert retention_ms(1.0, rules, 35) == floor_days * DAY_MS
    assert retention_ms(400.0, rules, 35) == 400 * DAY_MS
    assert retention_ms(1.0, rules, 1000) == 1001 * DAY_MS


def test_cadence_for_block() -> None:
    cadences = Cadences(60, 300, 3600)
    assert [cadences.for_block(b) for b in ("market", "options", "macro")] == [60, 300, 3600]


class _StuckOn(Publisher):
    """`stuck` 里的块永远发不出去（中继挂起）；其余照常。"""

    def __init__(self, inner: Publisher, stuck: set[str]) -> None:
        self._inner = inner
        self._stuck = stuck
        self.cancelled: list[str] = []

    async def publish(self, envelope: BlockEnvelope[Any]) -> bool:
        if envelope.block not in self._stuck:
            return await self._inner.publish(envelope)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.append(envelope.block)
            raise
        return True


async def test_hung_relay_cannot_stretch_the_cycle_and_other_blocks_still_go_out(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """R-3：发布并发进行、整体受本轮时间预算约束；发不出去的信封到点丢弃，不拖住下一轮采集。"""
    stuck = _StuckOn(publisher, {"options", "structure"})
    tuning = Tuning(catchup_max_min=30, publish_budget_ratio=0.9, publish_min_budget_s=0.05)
    # 单调时钟替身：最后一个块算完之后跳到很久以后——到发布阶段时本轮预算已用完，只剩最低保障
    svc = service(venues, repo, rules, clock, stuck, tuning=tuning,
                  monotonic=lambda: 1_000.0 if "macro" in calcs.order else 0.0)  # fmt: skip
    async with asyncio.timeout(5):
        report = await svc.run_cycle()

    assert report.published is False
    assert not report.ok
    assert sorted(relay.names()) == sorted(set(SIX) - {"options", "structure"})  # 没被堵在后面
    assert sorted(stuck.cancelled) == ["options", "structure"]
    assert "publish_over_budget" in caplog.text

    stuck._stuck.clear()  # 中继恢复：下一轮发的是新一轮的信封
    clock.advance(60_000)
    relay.blocks.clear()
    assert (await svc.run_cycle()).published
    assert all(b["generated_ms"] == clock.now_ms() for b in relay.blocks)


async def test_status_file_records_last_successful_collect_and_publish(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy, tmp_path: Path,
) -> None:  # fmt: skip
    """R-4：探活看的是「上次成功采集 / 发布」的时刻，不是库有没有被写。"""
    path = tmp_path / "market.status.json"
    svc = service(venues, repo, rules, clock, publisher, status_path=path)
    await svc.run_cycle()
    first_ms = clock.now_ms()
    status = json.loads(path.read_text(encoding="utf-8"))
    expected = {"cycle_ms": first_ms, "collected_ms": first_ms, "published_ms": first_ms,
                "blocks": SIX}  # fmt: skip
    assert {name: status[name] for name in expected} == expected

    relay.status = 401  # 密钥配错：发布全部被拒
    for venue in (venues.binance, venues.coinm, venues.bybit, venues.okx, venues.coinbase):
        venue.fail = {"fetch_oi", "fetch_funding", "fetch_prices", "fetch_book",
                      "fetch_klines_1m", "fetch_klines_htf"}  # fmt: skip
    venues.hl.fail = {"fetch_asset_ctx"}
    venues.deribit.fail = {"fetch_chain", "fetch_dvol"}
    venues.defillama.fail = {"fetch_stablecoin_caps"}
    clock.advance(60_000)
    await svc.run_cycle()
    status = json.loads(path.read_text(encoding="utf-8"))
    assert status["cycle_ms"] == clock.now_ms()
    assert (status["collected_ms"], status["published_ms"]) == (first_ms, first_ms)
    assert not path.with_name(path.name + ".tmp").exists()


async def test_unwritable_status_path_does_not_fail_the_cycle(
    venues: Venues, repo: MarketRepo, rules: MarketRules, clock: ManualClock,
    publisher: Publisher, relay: Relay, calcs: CalcSpy, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    path = tmp_path / "missing-dir" / "market.status.json"
    report = await service(venues, repo, rules, clock, publisher, status_path=path).run_cycle()
    assert report.ok
    assert "status_write_failed" in caplog.text
