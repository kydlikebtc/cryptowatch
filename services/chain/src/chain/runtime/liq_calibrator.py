"""清算估算模型的自动校准（P6 规格 4.3）：到期就尝试一次，样本不够只更新进度。

先便宜后昂贵：先只读拟合场所的行情，看天数与大波动日够不够；够了才读三所、跑网格拟合。门槛全部由
规则文件与 `calibrate` 判定，这里不放宽任何一条。没通过的尝试不写校准结果，仍在用的旧结果原样保留，
没通过的原因写日志。

上次尝试的时刻存在库里，拟合**开始之前**就写下：重启、甚至拟合途中进程被杀，都不会一启动又从头跑。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final

from chain.calc import liq_est as liq_calc
from chain.calc.liq_est import (
    Bucket5m,
    CalibrationAttempt,
    CalibrationInputs,
    CalibrationResult,
    CalibrationSample,
)
from chain.domain import CexVenue
from chain.errors import MarketDbError
from chain.ports import ChainStore, MarketReader
from chain.rules import LiqEstRules
from chain.runtime import states
from chain.runtime.liq_inputs import load_buckets
from chain.runtime.market_view import market_ready
from chain.runtime.tuning import DAY_MS, HOUR_MS, Tuning, floor_to
from common.clock import Clock
from common.logging import get_logger
from contract.liq_est import CalibrationGap

__all__ = ["LiqCalibrator", "calibration_span", "load_calibration_inputs", "save_attempt"]

_log = get_logger(__name__)
_SAMPLE_GAPS: Final = frozenset({"days", "volatile_days", "no_data"})
"""拟合之前就能判断的几种；其余要跑完拟合才知道。"""


def calibration_span(
    rules: LiqEstRules, now_ms: int, days: int | None = None
) -> tuple[int, int, int]:
    """校准读哪一段历史：`(起, 止, 天数)`；缺省 = 拟合 + 检验的天数，加上模型窗口要的预热。"""
    warm_days = math.ceil(max(p.window_h for p in rules.profiles.values()) * HOUR_MS / DAY_MS)
    span = days or rules.calibration.train_days + rules.calibration.test_days + warm_days
    end_ms = floor_to(now_ms, HOUR_MS)
    return end_ms - span * DAY_MS, end_ms, span


def load_calibration_inputs(
    market: MarketReader,
    store: ChainStore,
    venues: Sequence[CexVenue],
    symbol: str,
    *,
    span: tuple[int, int],
    now_ms: int,
    rules: LiqEstRules,
    tuning: Tuning,
    halted: Callable[[], bool] = lambda: False,
) -> CalibrationInputs:
    """读齐一段历史上的模型输入与实际强平；`halted` 置位后不再往下读，由调用方丢弃半份结果。

    Raises:
        chain.errors.MarketDbError, chain.errors.StorageError: 读库失败。
    """
    start_ms, end_ms = span
    names, step_ms = tuple(venues), tuning.rebuild_chunk_h * HOUR_MS
    buckets: list[Bucket5m] = []
    for lo in range(start_ms, end_ms, step_ms):
        if halted():
            break
        hi = min(end_ms, lo + step_ms)
        buckets += load_buckets(market, store, names, symbol, lo, hi, rules)
    return CalibrationInputs(
        symbol=symbol,
        now_ms=now_ms,
        buckets=tuple(buckets),
        mmr=liq_calc.mmr_by_venue(store.mmr_tiers(symbol), names, rules),
        liq_minutes=market.liq_minutes(symbol, start_ms, end_ms),
        liq_orders=store.liq_orders(symbol, start_ms, end_ms),
    )


def save_attempt(
    store: ChainStore,
    sample: CalibrationSample,
    gaps: tuple[CalibrationGap, ...],
    *,
    rule_version: str,
    now_ms: int,
) -> None:
    """记下一次尝试：时刻、样本进度、没通过的归类。

    Raises:
        chain.errors.StorageError: 写库失败。
    """
    attempt = CalibrationAttempt(rule_version, now_ms, sample.days, sample.volatile_days, gaps)
    states.save(
        store, states.KEY_CALIBRATION_ATTEMPT, attempt, rule_version=rule_version,
        cursor_ms=now_ms, now_ms=now_ms,
    )  # fmt: skip


@dataclass(slots=True)
class LiqCalibrator:
    """`tick()` 隔一阵叫一次：没到期、行情库读不到都直接返回。

    Attributes:
        interval_ms: 两次尝试的间隔；装配时为 0 就不建这个部件。
        halted: 停机中；读历史读到一半就停下，已经开始的拟合不等它。
    """

    market: MarketReader
    store: ChainStore
    venues: tuple[CexVenue, ...]
    symbol: str
    rules: LiqEstRules
    tuning: Tuning
    clock: Clock
    interval_ms: int
    halted: Callable[[], bool] = lambda: False
    _blind: bool = field(default=False, init=False)

    async def tick(self) -> bool:
        """到期就尝试一次；返回这一次有没有真的尝试。

        Raises:
            chain.errors.MarketDbError, chain.errors.StorageError: 读写库失败；下一次再来。
        """
        now_ms = self.clock.now_ms()
        before = await asyncio.to_thread(self._load_attempt)
        if not self._due(before, now_ms) or not await asyncio.to_thread(self._market_ready):
            return False
        sample = await asyncio.to_thread(self._measure, now_ms)
        if self.halted():
            return False
        if sample.gaps:
            await asyncio.to_thread(self._save, sample, sample.gaps, now_ms)
            _log.info("liq_calibration_waiting", days=sample.days, gaps=sample.gaps,
                      volatile_days=sample.volatile_days, reasons=sample.reasons)  # fmt: skip
            return True
        await self._fit(sample, before, now_ms)
        return True

    async def _fit(
        self, sample: CalibrationSample, before: CalibrationAttempt | None, now_ms: int
    ) -> None:
        # 先读齐再记时刻：这时行情库读不到就不算试过；拟合本身中途被杀则算，不会一启动又从头跑
        inputs = await asyncio.to_thread(self._load, now_ms, self.venues)
        if self.halted():
            return
        # 拟合结束前先沿用上次拟合得出的原因：中途被杀的话，卡片上不会变成「没有已知的障碍」
        known = () if before is None else before.blocked_by
        pending = tuple(gap for gap in known if gap not in _SAMPLE_GAPS)
        await asyncio.to_thread(self._save, sample, pending, now_ms)
        _log.info("liq_calibration_started", days=sample.days, volatile_days=sample.volatile_days)
        result, gaps = await _detached(lambda: liq_calc.calibrate_with_gaps(inputs, self.rules))
        if self.halted():
            return
        await asyncio.to_thread(self._finish, sample, result, gaps, now_ms)

    # ------------------------------------------------------------ 线程里
    def _load_attempt(self) -> CalibrationAttempt | None:
        """上次的尝试；换过规则版本的不算，马上按新规则再试一次。"""
        found = states.load_or_none(
            self.store, states.KEY_CALIBRATION_ATTEMPT, CalibrationAttempt, None
        )
        if found is None or found.rule_version != self.rules.rule_version:
            return None
        return found

    def _due(self, before: CalibrationAttempt | None, now_ms: int) -> bool:
        """到没到期。上次的时刻在将来说明时钟被往回拨过，那个时刻不可信，也算到期。"""
        if before is None:
            return True
        return not 0 <= now_ms - before.last_try_ms < self.interval_ms

    def _market_ready(self) -> bool:
        """行情库读不到时不算一次尝试：读不到不等于没有强平，不能记成「没有数据」。"""
        ready = market_ready(self.market, self.symbol)
        if ready == self._blind:
            log = _log.info if ready else _log.warning
            log("liq_calibration_market", ready=ready)
        self._blind = not ready
        return ready

    def _load(self, now_ms: int, venues: tuple[CexVenue, ...]) -> CalibrationInputs:
        start_ms, end_ms, _ = calibration_span(self.rules, now_ms)
        inputs = load_calibration_inputs(
            self.market, self.store, venues, self.symbol, span=(start_ms, end_ms), now_ms=now_ms,
            rules=self.rules, tuning=self.tuning, halted=self.halted,
        )  # fmt: skip
        # 读取器在库暂时打不开时返回空，读完再确认一次，免得把「读不到」当成「没有强平」
        if not market_ready(self.market, self.symbol):
            raise MarketDbError("读校准用的历史时行情库读不到了，这一次不算")
        return inputs

    def _measure(self, now_ms: int) -> CalibrationSample:
        fit_venue = self.rules.calibration.fit_venue
        venues = tuple(venue for venue in self.venues if venue == fit_venue)
        return liq_calc.measure_sample(self._load(now_ms, venues), self.rules)

    def _save(
        self, sample: CalibrationSample, gaps: tuple[CalibrationGap, ...], now_ms: int
    ) -> None:
        save_attempt(self.store, sample, gaps, rule_version=self.rules.rule_version, now_ms=now_ms)

    def _finish(
        self,
        sample: CalibrationSample,
        result: CalibrationResult,
        gaps: tuple[CalibrationGap, ...],
        now_ms: int,
    ) -> None:
        """通过才写结果；先写结果再写进度，中途失败的话下次到期重来，不会出现「通过了却没结果」。"""
        if result.status == "calibrated":
            states.save(
                self.store, states.KEY_CALIBRATION, result, rule_version=result.rule_version,
                cursor_ms=now_ms, now_ms=now_ms,
            )  # fmt: skip
        self._save(sample, gaps, now_ms)
        log = _log.info if result.status == "calibrated" else _log.warning
        log("liq_calibration_tried", status=result.status, days=result.days, lift=result.lift,
            spearman=result.spearman, gaps=gaps, reasons=result.reasons)  # fmt: skip


async def _detached[T](job: Callable[[], T]) -> T:
    """在守护线程里算完再回来；停机时不等它。

    默认线程池的线程在退出时会被一直等到算完，拟合要跑几秒到几分钟，会拖过停机时限。它是纯计算、
    不碰库，被丢下也没有副作用。
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def settle(value: T | None, error: BaseException | None) -> None:
        if done.done():
            return  # 停机时等待已经取消
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(value)  # type: ignore[arg-type]

    def work() -> None:
        value: T | None = None
        error: BaseException | None = None
        try:
            value = job()
        except Exception as exc:
            error = exc
        with contextlib.suppress(RuntimeError):  # 事件循环已经关了
            loop.call_soon_threadsafe(settle, value, error)

    threading.Thread(target=work, name="liq-calibrate", daemon=True).start()
    return await done
