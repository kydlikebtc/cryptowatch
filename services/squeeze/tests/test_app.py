"""一轮「扫描 → 发布 → 清理」的装配：预算换算与保留期。"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

from common.clock import FixedClock
from contract import SqueezeRules, parse_core_envelope, parse_squeeze_envelope
from squeeze import wiring
from squeeze.app import OUTAGE_RETRY_S, App, run_cycle, run_round
from squeeze.attribution import BackfillConfig
from squeeze.collecting import ScanBudget
from squeeze.config import Settings
from squeeze.publisher import PublishConfig, Publisher
from squeeze.status import StatusFile
from squeeze.storage import RunRecord, SignalDraft, SqueezeRepo, StorageError, create_db_engine
from squeeze.testing import make_scenario, mark_observed

NOW = 1_800_000_000_000
DAY_MS = 86_400_000
ROUND_MS = 600_000
RELAY = "http://relay.test"


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'app.db'}"))
    yield repo
    repo.close()


def _old_signal(repo: SqueezeRepo, at_ms: int) -> int:
    run_id = repo.save_run(
        RunRecord(
            started_ms=at_ms,
            finished_ms=at_ms,
            rule_version="v0.1",
            universe_binance=0,
            universe_okx=0,
            deep_binance=0,
            deep_okx=0,
            errors=(),
        )
    )
    draft = SignalDraft(
        exchange="binance",
        sym="OLD",
        inst_id="OLDUSDT",
        stage_code="STEALTH",
        score=60,
        price=1.0,
        triggered_ms=at_ms,
        snapshot_json="{}",
    )
    return repo.insert_signals(run_id, [draft])[0]


def _app(repo: SqueezeRepo, rules: SqueezeRules, client: httpx.AsyncClient, **extra: object) -> App:
    clock = FixedClock(NOW)
    cfg = PublishConfig(base_url=RELAY, secret="app-test-secret", retries=0, backoff_s=0.0)
    return App(
        collectors=make_scenario(NOW),
        repo=repo,
        rules=rules,
        clock=clock,
        publisher=Publisher(client, cfg, clock),
        cadence_s=600,
        backfill=BackfillConfig(give_up_h=48.0, max_signals=10),
        **extra,  # type: ignore[arg-type]
    )


async def test_cycle_prunes_rows_older_than_retention(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    _old_signal(repo, NOW - 100 * DAY_MS)
    kept = _old_signal(repo, NOW - 10 * DAY_MS)
    mark_observed(repo, NOW - ROUND_MS)
    async with httpx.AsyncClient() as client:
        report = await run_cycle(_app(repo, rules, client, retention_ms=90 * DAY_MS))
    assert report.published is True
    remaining = {s.id for s in repo.signals_since(0)}
    assert kept in remaining
    assert all(s.triggered_ms >= NOW - 90 * DAY_MS for s in repo.signals_since(0))
    assert len(remaining) == 4  # 保留的 1 条旧信号 + 本轮 3 条


async def test_cycle_without_retention_keeps_everything(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    _old_signal(repo, NOW - 1000 * DAY_MS)
    mark_observed(repo, NOW - ROUND_MS)
    async with httpx.AsyncClient() as client:
        await run_cycle(_app(repo, rules, client))
    assert len(repo.signals_since(0)) == 4


async def test_prune_failure_does_not_fail_the_cycle(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))

    def boom(_cutoff_ms: int) -> object:
        raise StorageError("磁盘满了")

    monkeypatch.setattr(repo, "prune_before", boom)
    async with httpx.AsyncClient() as client:
        report = await run_cycle(_app(repo, rules, client, retention_ms=DAY_MS))
    assert report.published is True


async def test_round_interrupted_while_publishing_is_made_up_by_the_next_one(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter
) -> None:
    """停机落在发布途中：这一轮的记录与信号已经完整落库，重启后的第一轮会把信号一起带出去。"""
    posting = asyncio.Event()

    async def hang(_request: httpx.Request) -> httpx.Response:
        posting.set()
        await asyncio.Event().wait()
        return httpx.Response(204)

    route = respx_mock.post(url__startswith=RELAY).mock(side_effect=hang)
    mark_observed(repo, NOW - ROUND_MS)
    async with httpx.AsyncClient() as client:
        app = _app(repo, rules, client)
        running = asyncio.create_task(run_cycle(app))
        await asyncio.wait_for(posting.wait(), timeout=5)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        saved = repo.recent_signals(10)
        assert len(saved) == 3
        assert repo.load_run(1) is not None
        assert len(repo.load_candidates()) == 3

        route.mock(side_effect=None, return_value=httpx.Response(204))
        assert (await run_cycle(app)).published is True
    sent = parse_squeeze_envelope(route.calls[-2].request.content)
    assert [row.id for row in sent.payload.signals] == [str(s.id) for s in saved]


def _posted(router: respx.MockRouter) -> list[str]:
    return [call.request.url.path.rsplit("/", 1)[-1] for call in router.calls]


async def test_outage_reports_the_sources_but_leaves_the_board_alone(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """两所都连不上：页面上的榜单不动（它的生成时刻不变，会照常变成「过期」），只如实报数据源断开。"""
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    path = tmp_path / "s.json"
    async with httpx.AsyncClient() as client:
        app = _app(repo, rules, client, status=StatusFile(path))
        assert await run_round(app) is None
        board = repo.load_candidates()
        dead = tuple(
            dataclasses.replace(c, fail=frozenset({"fetch_universe"})) for c in make_scenario(NOW)
        )
        later = NOW + ROUND_MS
        down = dataclasses.replace(app, collectors=dead, clock=FixedClock(later))
        assert await run_round(down) == OUTAGE_RETRY_S
    assert _posted(respx_mock) == ["squeeze", "core", "core"]
    core = parse_core_envelope(respx_mock.calls.last.request.content)
    assert core.generated_ms == later
    assert [h.ok for h in core.payload.data_health] == [False, False]
    assert repo.load_candidates() == board
    expected = {"cycle_ms": later, "collected_ms": NOW, "published_ms": later}
    written = json.loads(path.read_text("utf-8"))
    assert {name: written[name] for name in expected} == expected


async def test_one_working_exchange_keeps_the_usual_pace(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    binance, okx = make_scenario(NOW)
    broken = dataclasses.replace(binance, fail=frozenset({"fetch_universe"}))
    async with httpx.AsyncClient() as client:
        app = dataclasses.replace(_app(repo, rules, client), collectors=(broken, okx))
        assert await run_round(app) is None
    assert _posted(respx_mock) == ["squeeze", "core"]


def test_retention_covers_the_longest_stats_period(
    rules: SqueezeRules, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """阶段表现要回看 90 天：保留期更短会让「90 天」名不副实。默认值恰好够，不该告警。"""
    monkeypatch.setenv("RELAY_INGEST_SECRET", "wiring-test-secret")
    caplog.set_level(logging.WARNING)
    assert wiring.retention_ms(Settings(), rules.signals) == 90 * DAY_MS
    assert caplog.records == []

    monkeypatch.setenv("SQUEEZE_RETENTION_DAYS", "30")
    assert wiring.retention_ms(Settings(), rules.signals) == 90 * DAY_MS
    assert [r.getMessage() for r in caplog.records] == ["retention_raised_to_floor"]
    legacy = rules.signals.model_copy(update={"perf_periods_d": ()})
    assert wiring.retention_ms(Settings(), legacy) == 30 * DAY_MS


def test_build_app_derives_budgets_and_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "wiring-test-secret")
    monkeypatch.setenv("SQUEEZE_DB_URL", "sqlite://")
    monkeypatch.setenv("SQUEEZE_INTERVAL_S", "600")
    monkeypatch.setenv("SQUEEZE_STATUS_PATH", str(tmp_path / "s.json"))
    monkeypatch.setenv("SQUEEZE_RETENTION_DAYS", "1")  # 小于规则需要的回看期：按下限抬高
    settings = Settings()
    client = httpx.AsyncClient()
    app = wiring.build_app(settings, make_scenario(NOW), client, FixedClock(NOW))
    try:
        assert app.scan_budget == ScanBudget(exchange_s=300.0)
        assert app.backfill.budget_s == 120.0
        assert app.backfill.max_consecutive_failures == 3
        rules = app.rules.signals
        floor_h = max(rules.windows_h) + 2 * max(settings.backfill_give_up_h, max(rules.windows_h))
        assert app.retention_ms is not None
        assert app.retention_ms >= floor_h * 3_600_000
        assert app.retention_ms >= rules.stats_days * DAY_MS
        assert app.retention_ms > DAY_MS
    finally:
        app.repo.close()
