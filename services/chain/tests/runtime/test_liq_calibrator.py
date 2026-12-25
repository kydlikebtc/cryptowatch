"""自动校准：到期才跑、样本不够只记进度、没通过不碰旧结果、重启不重跑、不堵主循环。"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final

import pytest

from chain.calc import liq_est as liq_calc
from chain.calc.liq_est import (
    CalibrationAttempt,
    CalibrationInputs,
    CalibrationResult,
    CalibrationSample,
)
from chain.config import Settings
from chain.domain import LiqMinute
from chain.errors import MarketDbError
from chain.rules import LiqEstRules
from chain.runtime import liq_calibrator, serve, states, tools
from chain.runtime.liq_calibrator import LiqCalibrator
from chain.runtime.liq_part import LiqPart
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.testing import (
    NOW_MS,
    FakeMarketReader,
    ManualClock,
    MemoryChainStore,
    make_bars,
    make_settings,
)
from contract import CEX_VENUES, CexVenue

from ..calc.liq_est.helpers import synthetic_calibration
from .harness import FAST, RULES, FakePublisher, clock_at, make_app

LIQ = RULES.liq_est
EVERY_MS: Final = DAY_MS
WEIGHTS: Final[Mapping[float, float]] = {5: 0.10, 10: 0.25, 25: 0.30, 50: 0.20, 100: 0.15}
GOOD: Final = CalibrationSample(days=40.0, volatile_days=20, gaps=(), reasons=())


def result(status: str = "calibrated", **changes: Any) -> CalibrationResult:
    fields: dict[str, Any] = {
        "status": status, "rule_version": LIQ.rule_version, "as_of_ms": NOW_MS, "days": 40,
        "lift": 2.0, "spearman": 0.5, "discounts": (("bybit", 0.2),),
        "weights": (("major", ((10.0, 1.0),)),), "half_life_h": 168.0, "taker_clip": (0.3, 0.7),
        "noise_oi_pct": 0.02, "reasons": () if status == "calibrated" else ("命中提升不足",),
    }  # fmt: skip
    return CalibrationResult(**{**fields, **changes})


def market(clock: ManualClock, days: float, *, complete: bool = True) -> FakeMarketReader:
    """拟合场所近 `days` 天的行情与强平桶；价格不动，所以没有大波动日。"""
    minutes = round(days * DAY_MS / MINUTE_MS)
    start = clock.now_ms() - minutes * MINUTE_MS
    price = make_bars(clock.now_ms() - 60 * MINUTE_MS, [97_000.0] * 60, venue="binance")
    return FakeMarketReader(
        clock,
        bars=(*make_bars(start, [97_000.0] * minutes, venue="bybit"), *price),
        liqs=[
            LiqMinute("bybit", "BTC", start + i * MINUTE_MS, 0.0, 0.0, complete, False)
            for i in range(minutes)
        ],
    )


def make(
    store: MemoryChainStore, clock: ManualClock, reader: FakeMarketReader | None = None,
    rules: LiqEstRules = LIQ,
) -> LiqCalibrator:  # fmt: skip
    return LiqCalibrator(
        reader or market(clock, 0.25), store, CEX_VENUES, "BTC", rules, FAST, clock,
        interval_ms=EVERY_MS,
    )  # fmt: skip


def attempt(store: MemoryChainStore) -> CalibrationAttempt | None:
    return states.load_or_none(store, states.KEY_CALIBRATION_ATTEMPT, CalibrationAttempt, None)


def saved(store: MemoryChainStore) -> CalibrationResult | None:
    return states.load_or_none(store, states.KEY_CALIBRATION, CalibrationResult, None)


def rig(
    monkeypatch: pytest.MonkeyPatch, outcome: tuple[CalibrationResult, tuple[str, ...]]
) -> list[int]:
    """样本固定够格，拟合直接给结果；返回的列表记着拟合跑了几次。"""
    runs: list[int] = []

    def fit(inputs: CalibrationInputs, _rules: LiqEstRules) -> Any:
        runs.append(inputs.now_ms)
        return outcome

    monkeypatch.setattr(liq_calc, "measure_sample", lambda _inputs, _rules: GOOD)
    monkeypatch.setattr(liq_calc, "calibrate_with_gaps", fit)
    return runs


# ---------------------------------------------------------------- 样本不够
async def test_too_few_days_only_updates_the_progress(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    clock, store = clock_at(), MemoryChainStore()
    assert await make(store, clock, market(clock, 1.5)).tick()
    found = attempt(store)
    assert found == CalibrationAttempt(LIQ.rule_version, NOW_MS, 1.5, 0, ("days", "volatile_days"))
    assert saved(store) is None
    [record] = [r for r in caplog.records if r.getMessage() == "liq_calibration_waiting"]
    assert vars(record)["ctx"]["reasons"]


async def test_the_card_gets_the_progress() -> None:
    clock, store = clock_at(), MemoryChainStore()
    reader = market(clock, 1.5)
    part = LiqPart("BTC", CEX_VENUES, store, reader, LIQ, FAST, 10 * MINUTE_MS)
    assert part.build(NOW_MS).calibration.progress is None  # 还没尝试过
    await make(store, clock, reader).tick()
    progress = part.build(NOW_MS + MINUTE_MS).calibration.progress
    assert progress is not None
    assert (progress.days, progress.days_need) == (1.5, 30)
    assert (progress.last_try_ms, progress.blocked_by) == (NOW_MS, ("days", "volatile_days"))


async def test_an_interrupted_stream_does_not_count() -> None:
    clock, store = clock_at(), MemoryChainStore()
    await make(store, clock, market(clock, 1, complete=False)).tick()
    found = attempt(store)
    assert found is not None
    assert (found.days, found.blocked_by) == (0, ("days", "volatile_days", "no_data"))


async def test_an_unreadable_market_is_not_an_attempt() -> None:
    """读不到不等于没有强平：不记进度，下次再来；恢复后马上补上这一次。"""
    clock, store = clock_at(), MemoryChainStore()
    reader = market(clock, 1)
    calibrator = make(store, clock, reader)
    reader.broken = True
    assert not await calibrator.tick()
    reader.broken, reader.available = False, False
    assert not await calibrator.tick()
    assert attempt(store) is None
    reader.available = True
    assert await calibrator.tick()


async def test_a_market_lost_while_reading_is_not_an_empty_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """库中途打不开时读取器按约定返回空，不能记成「没有实际强平数据」。"""
    clock, store = clock_at(), MemoryChainStore()
    reader = market(clock, 0.25)
    empty = CalibrationInputs("BTC", NOW_MS, (), {}, (), ())

    def lost(*_args: object, **_kwargs: object) -> CalibrationInputs:
        reader.available = False
        return empty

    monkeypatch.setattr(liq_calibrator, "load_calibration_inputs", lost)
    with pytest.raises(MarketDbError):
        await make(store, clock, reader).tick()
    assert attempt(store) is None


async def test_a_market_lost_before_the_fit_is_not_an_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """样本查完够格，接着读三所历史时行情库断了：不能记成试过，否则要白等一整个间隔。"""
    clock, store = clock_at(), MemoryChainStore()
    reader = market(clock, 0.25)
    runs = rig(monkeypatch, (result(), ()))

    def enough(_inputs: object, _rules: object) -> CalibrationSample:
        reader.broken = True
        return GOOD

    monkeypatch.setattr(liq_calc, "measure_sample", enough)
    calibrator = make(store, clock, reader)
    with pytest.raises(MarketDbError):
        await calibrator.tick()
    assert (attempt(store), runs) == (None, [])
    reader.broken = False
    monkeypatch.setattr(liq_calc, "measure_sample", lambda _inputs, _rules: GOOD)
    assert await calibrator.tick()
    assert runs == [NOW_MS]


# ---------------------------------------------------------------- 到期与重启
async def test_it_waits_for_the_interval_and_survives_restarts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, store = clock_at(), MemoryChainStore()
    runs = rig(monkeypatch, (result("uncalibrated"), ("lift",)))
    assert await make(store, clock).tick()
    clock.advance(EVERY_MS - 1)
    assert not await make(store, clock).tick()  # 每次都是新启动的进程
    clock.advance(1)
    assert await make(store, clock).tick()
    assert runs == [NOW_MS, NOW_MS + EVERY_MS]


async def test_a_clock_set_back_does_not_postpone_the_next_try() -> None:
    store = MemoryChainStore()
    await make(store, clock_at()).tick()
    earlier = clock_at(-DAY_MS)
    assert await make(store, earlier).tick()


async def test_new_rules_are_tried_at_once() -> None:
    clock, store = clock_at(), MemoryChainStore()
    await make(store, clock).tick()
    newer = LIQ.model_copy(update={"rule_version": "liq-est-rules-next"})
    assert await make(store, clock, rules=newer).tick()


async def test_a_crash_during_the_fit_is_not_repeated_on_every_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, store = clock_at(), MemoryChainStore()
    states.save(
        store, states.KEY_CALIBRATION_ATTEMPT,
        CalibrationAttempt(LIQ.rule_version, NOW_MS - EVERY_MS, 39.0, 20, ("days", "lift")),
        rule_version=LIQ.rule_version, cursor_ms=0, now_ms=0,
    )  # fmt: skip
    monkeypatch.setattr(liq_calc, "measure_sample", lambda _inputs, _rules: GOOD)

    def crash(_inputs: object, _rules: object) -> None:
        raise MemoryError

    monkeypatch.setattr(liq_calc, "calibrate_with_gaps", crash)
    with pytest.raises(MemoryError):
        await make(store, clock).tick()
    # 时刻已经记下；上次拟合得出的原因还留着，样本不够那一条不留
    assert attempt(store) == CalibrationAttempt(LIQ.rule_version, NOW_MS, 40.0, 20, ("lift",))
    assert not await make(store, clock).tick()


# ---------------------------------------------------------------- 通过与没通过
async def test_only_a_passing_result_is_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, store = clock_at(), MemoryChainStore()
    rig(monkeypatch, (result(), ()))
    await make(store, clock).tick()
    assert saved(store) == result()
    found = attempt(store)
    assert found is not None
    assert found.blocked_by == ()


async def test_a_failed_retry_keeps_the_result_in_use(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock, store = clock_at(), MemoryChainStore()
    good = result(as_of_ms=NOW_MS - DAY_MS)
    states.save(store, states.KEY_CALIBRATION, good, rule_version=LIQ.rule_version,
                cursor_ms=0, now_ms=0)  # fmt: skip
    rig(monkeypatch, (result("uncalibrated"), ("lift",)))
    reader = market(clock, 0.25)
    await make(store, clock, reader).tick()
    assert saved(store) == good
    part = LiqPart("BTC", CEX_VENUES, store, reader, LIQ, FAST, 10 * MINUTE_MS)
    calibration = part.build(NOW_MS + MINUTE_MS).calibration
    assert calibration.status == "calibrated"
    assert calibration.progress is not None
    assert calibration.progress.blocked_by == ()
    [record] = [r for r in caplog.records if r.getMessage() == "liq_calibration_tried"]
    assert (record.levelno, vars(record)["ctx"]["gaps"]) == (logging.WARNING, ("lift",))


async def test_real_history_goes_all_the_way_to_calibrated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读历史换成 40 天的合成数据，其余全是真的：门槛一条没放宽，只把网格缩成规则文件自己那一组。"""
    grid = LIQ.calibration.grid.model_copy(
        update={"half_life_h": (336,), "taker_clip": ((0.3, 0.7),), "noise_oi_pct": (0.02,)}
    )
    rules = LIQ.model_copy(
        update={"calibration": LIQ.calibration.model_copy(update={"grid": grid})}
    )
    discounts: dict[CexVenue, float] = {"binance": 0.05, "bybit": 0.2, "okx": 0.1}
    history = synthetic_calibration(40, WEIGHTS, discounts=discounts, noise=0.05, burst=288, seed=6)
    monkeypatch.setattr(
        liq_calibrator, "load_calibration_inputs",
        lambda *_a, now_ms, **_k: replace(history, now_ms=now_ms),
    )  # fmt: skip
    clock, store = clock_at(), MemoryChainStore()
    await make(store, clock, rules=rules).tick()
    found = saved(store)
    assert found is not None
    assert (found.status, found.days, found.as_of_ms) == ("calibrated", 40, NOW_MS)


# ---------------------------------------------------------------- 不堵主循环、停机不等
class SlowFit:
    """卡住的拟合：开始时通知主循环，等测试放行才算完。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._loop = asyncio.get_running_loop()
        self.started, self.release = asyncio.Event(), threading.Event()
        rig(monkeypatch, (result(), ()))
        monkeypatch.setattr(liq_calc, "calibrate_with_gaps", self._fit)

    def _fit(self, _inputs: object, _rules: object) -> Any:
        self._loop.call_soon_threadsafe(self.started.set)
        self.release.wait(5)
        return result(), ()


async def test_the_loop_keeps_running_during_a_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, store, fit = clock_at(), MemoryChainStore(), SlowFit(monkeypatch)
    task = asyncio.create_task(make(store, clock).tick())
    await fit.started.wait()
    for _ in range(20):  # 拟合还卡着，主循环照常转
        await asyncio.sleep(0.001)
    assert not task.done()
    fit.release.set()
    assert await task
    assert saved(store) == result()


async def test_stopping_does_not_wait_for_the_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, store, fit = clock_at(), MemoryChainStore(), SlowFit(monkeypatch)
    task = asyncio.create_task(make(store, clock).tick())
    await fit.started.wait()
    begun = time.monotonic()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert time.monotonic() - begun < 1
    fit.release.set()
    await asyncio.sleep(0.05)
    assert saved(store) is None  # 停机后才算完的结果不写


async def test_a_stop_while_reading_history_writes_nothing() -> None:
    clock, store = clock_at(), MemoryChainStore()
    calibrator = make(store, clock)
    calibrator.halted = lambda: True
    assert not await calibrator.tick()
    assert attempt(store) is None


# ---------------------------------------------------------------- 接线与手动命令
def app_with(settings: Settings) -> Any:
    clock = clock_at()
    return make_app(clock, MemoryChainStore(), FakePublisher(), settings=settings)


def test_zero_turns_it_off() -> None:
    base = {"market_db_url": "sqlite:///unused.db", "status_path": None, "hl_enabled": True}
    on = app_with(make_settings(**base, liq_calibrate_interval_s=3_600))
    assert on.calibrator is not None
    assert on.calibrator.interval_ms == HOUR_MS
    assert "liq_calibrate" in dict(serve._background(on))
    off = app_with(make_settings(**base, liq_calibrate_interval_s=0))
    assert off.calibrator is None
    assert "liq_calibrate" not in dict(serve._background(off))


@pytest.mark.parametrize(("days", "recorded"), [(None, True), (2, False)])
def test_the_manual_command_counts_as_an_attempt_only_over_the_full_span(
    days: int | None, recorded: bool
) -> None:
    clock, store = clock_at(), MemoryChainStore()
    tools.calibrate_liq_est(
        market(clock, 1.5), store, CEX_VENUES, "BTC", days=days, now_ms=NOW_MS, rules=RULES,
        tuning=FAST,
    )  # fmt: skip
    assert saved(store) is not None
    found = attempt(store)
    assert (found is not None) is recorded
    if found is not None:
        assert (found.last_try_ms, found.days) == (NOW_MS, 1.5)
