"""命令行：参数、退出码、once / run / backfill / replay，SIGTERM 优雅退出。"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import signal
from dataclasses import replace
from pathlib import Path

import pytest

from market.config import Settings
from market.domain import LastPrice, TradeBucket
from market.runtime import cli
from market.runtime.sources import Sources
from market.runtime.testing import FakePriceStream, FakeTradeStream, ManualClock
from market.runtime.tuning import MINUTE_MS, Tuning, floor_minute
from market.storage import StorageError
from market.storage.repo import open_repo

from .conftest import NOW_MS, RELAY, SECRET, CalcSpy, Relay, Venues

FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "contract"
# 这里的用例只看 P1 的编排（P2 接入后的行为在 test_p2_serve.py 里，用替身计算器）
TUNING = Tuning(catchup_max_min=30, backfill_chunk_min=360, stream_restart_s=0.01, p2_enabled=False)


@pytest.fixture
def env(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    clean_env.setenv("MARKET_STATUS_PATH", str(tmp_path / "market.status.json"))
    clean_env.setenv("MARKET_BACKFILL_DAYS", "1")
    clean_env.setenv("MARKET_INTERVAL_S", "1")
    clean_env.setenv("MARKET_PUBLISH_RETRIES", "0")
    clean_env.setenv("MARKET_PRICE_PUSH_INTERVAL_S", "0.02")
    return clean_env


def test_parser_accepts_the_four_commands() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["run"]).command == "run"
    assert parser.parse_args(["once"]).command == "once"
    replay = parser.parse_args(["replay", "--fixtures", "x", "--age-s", "30", "--prices", "0"])
    assert (replay.fixtures, replay.age_s, replay.prices, replay.keep_times) == (
        Path("x"), 30, 0, False,
    )  # fmt: skip
    assert parser.parse_args(["backfill", "--days", "7"]).days == 7
    assert parser.parse_args(["backfill"]).days is None
    for bad in (
        ["replay", "--fixtures", "x", "--age-s", "-1"],
        ["backfill", "--days", "0"],
        ["replay", "--fixtures", "x", "--price-interval-s", "0"],
        ["replay"],
        [],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)


def test_missing_secret_is_a_config_error(clean_env: pytest.MonkeyPatch) -> None:
    assert cli.main(["once"]) == cli.EXIT_CONFIG


def test_replay_command_publishes_fixtures(env: pytest.MonkeyPatch, relay: Relay) -> None:
    code = cli.main(["replay", "--fixtures", str(FIXTURES), "--prices", "1", "--age-s", "30"])
    assert code == cli.EXIT_OK
    assert len(relay.blocks) == 9  # P1 六个 + range / pivots / sentinels
    assert len(relay.prices) == 1
    assert cli.main(["replay", "--fixtures", str(FIXTURES / "missing")]) == cli.EXIT_FAILED


def test_main_dispatches_and_maps_failures_to_exit_codes(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, object]] = []

    async def fake_serve(settings: Settings, *, forever: bool, clock: object) -> int:
        calls.append(("serve", forever))
        return cli.EXIT_OK

    async def fake_backfill(settings: Settings, *, days: int | None, clock: object) -> int:
        calls.append(("backfill", days))
        raise StorageError("数据库打不开")

    monkeypatch.setattr(cli, "serve", fake_serve)
    monkeypatch.setattr(cli, "backfill", fake_backfill)
    assert cli.main(["run"]) == cli.EXIT_OK
    assert cli.main(["once"]) == cli.EXIT_OK
    assert cli.main(["backfill", "--days", "3"]) == cli.EXIT_FAILED
    assert calls == [("serve", True), ("serve", False), ("backfill", 3)]

    async def crash(settings: Settings, *, forever: bool, clock: object) -> int:
        raise RuntimeError("意外")

    monkeypatch.setattr(cli, "serve", crash)
    assert cli.main(["once"]) == cli.EXIT_FAILED


async def test_once_runs_one_cycle_and_reports_through_the_exit_code(
    env: pytest.MonkeyPatch, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy
) -> None:
    settings = Settings()
    idle = FakeTradeStream("bybit", "perp", ())
    sources = replace(venues.sources(), trade_streams=(idle,), price_stream=FakePriceStream())
    code = await cli.serve(settings, forever=False, clock=clock, sources=sources, tuning=TUNING)
    assert code == cli.EXIT_OK
    health = [h["source"] for h in relay.last("market")["payload"]["data_health"]]
    assert health  # 只跑一轮时不启动流，健康里也不列它们
    assert not [source for source in health if source.endswith(".ws")]
    assert (idle.iterations, idle.closed) == (0, 1)
    assert len(relay.blocks) == 6
    assert venues.binance.closed == 1
    assert venues.deribit.closed == 1

    relay.status = 503
    code = await cli.serve(
        settings, forever=False, clock=clock, sources=venues.sources(), tuning=TUNING
    )
    assert code == cli.EXIT_FAILED


async def test_sigterm_stops_streams_flushes_buckets_and_exits_zero(
    env: pytest.MonkeyPatch, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    tmp_path: Path,
) -> None:  # fmt: skip
    minute = floor_minute(NOW_MS) - MINUTE_MS
    trades = FakeTradeStream(
        "bybit", "perp", [TradeBucket("bybit", "perp", "BTC", minute, 7.0, 2.0, 9, True)]
    )
    prices = FakePriceStream()
    prices.queue.put_nowait(LastPrice("binance", "BTC", 97_321.0, NOW_MS))
    base = venues.sources()
    sources = Sources(
        rest=base.rest, trade_streams=(trades,), price_stream=prices,
        options=base.options, hl=base.hl, macro=base.macro,
    )  # fmt: skip
    settings = Settings()
    task = asyncio.ensure_future(
        cli.serve(settings, forever=True, clock=clock, sources=sources, tuning=TUNING)
    )

    await asyncio.wait_for(trades.drained.wait(), timeout=10)
    await asyncio.wait_for(
        relay.until(lambda: len(relay.blocks) >= 6 and bool(relay.prices)), timeout=10
    )
    os.kill(os.getpid(), signal.SIGTERM)
    code = await asyncio.wait_for(task, timeout=10)

    assert code == cli.EXIT_OK
    assert relay.prices[0]["price"] == 97_321.0
    assert (trades.closed, prices.closed, venues.binance.closed) == (1, 1, 1)
    reopened = open_repo(settings.db_url)  # 数据已落库，重启后还在
    try:
        (bar,) = reopened.bars_1m("bybit", "perp", "BTC", minute, minute + MINUTE_MS)
        assert (bar.buy_base, bar.sell_base) == (7.0, 2.0)
        assert reopened.count_bars_1m("bybit", "perp", "BTC", 0, NOW_MS) >= 30
    finally:
        reopened.close()


async def test_run_stops_when_the_stop_event_is_already_set(
    env: pytest.MonkeyPatch, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy
) -> None:
    stop = asyncio.Event()
    stop.set()
    code = await asyncio.wait_for(
        cli.serve(Settings(), forever=True, clock=clock, stop=stop, sources=venues.sources(),
                  tuning=TUNING),
        timeout=10,
    )  # fmt: skip
    assert code == cli.EXIT_OK
    assert venues.okx.closed == 1


async def test_backfill_command_resumes_and_reports_failures(
    env: pytest.MonkeyPatch, venues: Venues, clock: ManualClock
) -> None:
    settings = Settings()
    sources = Sources(rest=(venues.bybit, venues.coinm))
    assert await cli.backfill(settings, days=None, clock=clock, sources=sources, tuning=TUNING) == 0
    fetched = len(venues.bybit.called("fetch_klines_1m"))
    assert fetched == 5  # MARKET_BACKFILL_DAYS=1，每片 6 小时

    assert await cli.backfill(settings, days=1, clock=clock, sources=sources, tuning=TUNING) == 0
    assert len(venues.bybit.called("fetch_klines_1m")) == fetched  # 第二次什么都不用拉

    venues.bybit.fail = {"fetch_klines_1m"}
    code = await cli.backfill(settings, days=2, clock=clock, sources=sources, tuning=TUNING)
    assert code == cli.EXIT_FAILED
    assert venues.bybit.closed == 3


async def test_run_keeps_retrying_backfill_reports_it_in_health_and_writes_status(
    env: pytest.MonkeyPatch, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    tmp_path: Path,
) -> None:  # fmt: skip
    """R-2 / R-4：常驻时回补失败会进 `data_health` 并周期性重试；每轮写状态文件。"""
    venues.bybit.fail = {"fetch_klines_1m"}
    stop = asyncio.Event()
    tuning = replace(TUNING, backfill_interval_s=0.05, backfill_max_failures=1)
    task = asyncio.ensure_future(
        cli.serve(Settings(), forever=True, clock=clock, stop=stop, sources=venues.sources(),
                  tuning=tuning)
    )  # fmt: skip

    def backfill_health() -> dict[str, object] | None:
        for block in reversed(relay.blocks):
            if block["block"] == "market":
                rows = {h["source"]: h for h in block["payload"]["data_health"]}
                return rows.get("market.backfill")
        return None

    await asyncio.wait_for(relay.until(lambda: backfill_health() is not None), timeout=10)
    health = backfill_health()
    assert health is not None
    assert health["ok"] is False
    assert "回补未完成" in str(health["error"])

    venues.bybit.fail = set()  # 网络恢复：下一次周期性回补补齐，健康条目消失
    relay.blocks.clear()
    await asyncio.wait_for(
        relay.until(lambda: "market" in relay.names() and backfill_health() is None), timeout=10
    )
    status = json.loads((tmp_path / "market.status.json").read_text(encoding="utf-8"))
    assert status["published_ms"] == clock.now_ms()
    stop.set()
    assert await asyncio.wait_for(task, timeout=10) == cli.EXIT_OK


async def test_background_task_failure_is_logged_when_it_happens_not_at_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def boom() -> None:
        raise RuntimeError("后台任务炸了")

    task = cli.watch(asyncio.ensure_future(boom()), "backfill")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert task.done()
    failures = [r.ctx for r in caplog.records if r.getMessage() == "background_task_failed"]  # type: ignore[attr-defined]
    assert [(f["task"], f["error"]) for f in failures] == [("backfill", "RuntimeError")]

    quiet = cli.watch(asyncio.ensure_future(asyncio.sleep(10)), "sleeper")
    quiet.cancel()
    await asyncio.gather(quiet, return_exceptions=True)
    assert caplog.text.count("background_task_failed") == 1  # 被取消不算失败


def test_module_entry_points_exist() -> None:
    for name in ("market.__main__", "market.runtime.__main__"):
        assert importlib.import_module(name).main is cli.main
