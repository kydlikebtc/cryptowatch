"""看门狗：主循环太久没走完一轮时留下现场并以非 0 退出，交给容器重启。

**为什么要独立线程**：卡死最常见的样子是同步代码堵住了事件循环，那时循环里的任何定时器都不会再执行。

**什么不算卡死**：
- 外网断开：每一轮都失败，但一轮轮还在走，`beat()` 照常被调用。
- 电脑休眠、容器被暂停：检查线程自己也停了，醒来时发现两次检查隔得太久，重新计时。单调时钟在休眠时
  有的系统不走、有的会走，所以单调钟与墙钟各量一次，哪个跳得远就信哪个。墙钟被人往前拨也会被当成休眠，
  后果只是晚一个门槛才退出；往回拨没有影响，计时只用单调钟。
- 首次启动：回补与重建要抢 CPU 和库，走完第一轮之前门槛放宽到半小时。

**为什么硬退出（`os._exit`）而不是正常收尾**：循环已经卡住，收尾要靠它来跑；线程池也可能正卡在里面，
正常退出会一直等它。硬退出不会留下坏数据：状态文件与退出记录都是写临时文件再改名，SQLite 的 WAL 保证
没提交的事务下次打开时作废。

**次数上限**：一小时最多退出三次（`common.exitledger`），之后只记错误日志、不再退出。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self

from common.clock import Clock, SystemClock
from common.exitledger import ExitDecision, ExitLedger
from common.livestacks import task_stacks, thread_stacks
from common.logging import get_logger

__all__ = [
    "EXIT_STALLED",
    "STALL_CYCLES",
    "Watchdog",
    "WatchdogConfig",
    "service_watchdog",
    "stall_limit_s",
]

_log = get_logger(__name__)

EXIT_STALLED: Final = 70
"""卡死退出码（sysexits 的 EX_SOFTWARE），与配置错误等其他非 0 退出区分开。"""
STALL_CYCLES: Final = 3
"""门槛至少是这么多个主周期。"""
_LEDGER_SUFFIX: Final = ".watchdog"
_FREEZE_S: Final = 30.0
"""两次检查之间比检查间隔多出这么久，就认为整台机器（或容器）停过。"""
_RETRY_S: Final = 60.0
"""不许退出时，隔多久再问一次。"""
_KEEP_STAGES: Final = 8
_REPORT_LIMIT_S = 5.0
_LEDGER_LIMIT_S: Final = 10.0


def stall_limit_s(configured_s: float, cycle_s: float) -> float:
    """实际门槛：配置值与三个主周期取大；配置为 0 表示关闭，与周期无关。"""
    return max(configured_s, STALL_CYCLES * cycle_s) if configured_s > 0 else 0.0


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """`stall_s` 为 0 表示关闭；`ledger` 为 None 时只报告、不退出。"""

    stall_s: float
    ledger: Path | None
    startup_s: float = 1800.0
    poll_s: float = 5.0


class Watchdog:
    """用法：`with Watchdog(cfg) as dog:` 包住主循环，每走完一轮调用 `dog.beat()`。

    `mark()` 只记「刚做完哪一步」给现场用，不会让计时重来：一轮里反复重试同一步也是卡死。
    """

    def __init__(
        self,
        cfg: WatchdogConfig,
        *,
        clock: Clock | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        leave: Callable[[int], object] = os._exit,
    ) -> None:
        self.cfg = cfg
        self._clock = clock if clock is not None else SystemClock()
        self._monotonic = monotonic
        self._leave = leave
        self._ledger = ExitLedger(cfg.ledger)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._halt = threading.Event()
        # 主循环写、看门狗读
        self._rounds = 0
        self._stages: deque[tuple[str, float]] = deque(maxlen=_KEEP_STAGES)
        # 只有看门狗自己读写
        self._seen_rounds = 0
        self._seen_mono = monotonic()
        self._seen_ms = self._clock.now_ms()
        self._idle_s = 0.0
        self._retry_at_s = 0.0
        self._reported = False
        self._left = False

    # ------------------------------------------------------------ 主循环调用
    def beat(self) -> None:
        """主循环走完了一轮（成功失败都算）。"""
        self._rounds += 1

    def mark(self, stage: str) -> None:
        """做完了一步。"""
        self._stages.append((stage, self._monotonic()))

    def attach_loop(self) -> None:
        """记住当前事件循环，现场里才能列出各个任务等在哪里；不在循环里时什么也不做。"""
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()

    # ------------------------------------------------------------ 起停
    def start(self) -> None:
        if self.cfg.stall_s <= 0:
            _log.info("watchdog_off")
            return
        self.attach_loop()
        self._seen_mono, self._seen_ms = self._monotonic(), self._clock.now_ms()
        self._halt.clear()
        self._thread = threading.Thread(target=self._run, name="watchdog", daemon=True)
        self._thread.start()
        _log.info("watchdog_armed", stall_s=self.cfg.stall_s, startup_s=self.cfg.startup_s)
        if self.cfg.ledger is None:
            _log.warning("watchdog_report_only", reason="没有配置状态文件，无处记录退出次数")

    def stop(self) -> None:
        """正常收尾前调用；可重复调用。"""
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=_REPORT_LIMIT_S)
            self._thread = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.stop()

    def _run(self) -> None:
        while not self._halt.wait(self.cfg.poll_s):
            try:
                self.check()
            except Exception:
                _log.exception("watchdog_check_failed")

    # ------------------------------------------------------------ 判断
    def check(self) -> None:
        """看一次：有没有走完新的一轮、是不是刚睡醒、是不是卡得太久。"""
        if self._left:
            return
        mono, now_ms = self._monotonic(), self._clock.now_ms()
        mono_step, wall_step = mono - self._seen_mono, (now_ms - self._seen_ms) / 1000
        self._seen_mono, self._seen_ms = mono, now_ms
        if self._rounds != self._seen_rounds:
            self._seen_rounds = self._rounds
            if self._reported:
                _log.warning("main_loop_recovered", stalled_s=round(self._idle_s, 1))
            self._rearm()
            return
        gap = max(mono_step, wall_step)
        if gap > self.cfg.poll_s + _FREEZE_S:
            _log.info("watchdog_rearmed", asleep_s=round(gap, 1), idle_s=round(self._idle_s, 1))
            self._rearm()
            return
        self._idle_s += max(mono_step, 0.0)
        if self._idle_s >= max(self._limit_s(), self._retry_at_s):
            self._stalled(now_ms)

    def _limit_s(self) -> float:
        first = self._seen_rounds == 0
        return max(self.cfg.stall_s, self.cfg.startup_s) if first else self.cfg.stall_s

    def _rearm(self) -> None:
        self._idle_s = 0.0
        self._retry_at_s = 0.0
        self._reported = False

    def _stalled(self, now_ms: int) -> None:
        """留现场（每次卡死只留一份）→ 确认还卡着 → 问还能不能退 → 退出。"""
        first = not self._reported
        if first:
            self._reported = True
            _within(_REPORT_LIMIT_S, self._report)
        if self._rounds != self._seen_rounds or self._halt.is_set():
            return  # 写现场的这几秒里缓过来了，或已经在正常停机；前者下一次检查会清零
        decision = _within(_LEDGER_LIMIT_S, lambda: self._ledger.record(now_ms))
        if decision is None:
            decision = ExitDecision(False, 0, "退出记录迟迟写不完")
        if not decision.allowed:
            self._retry_at_s = self._idle_s + _RETRY_S
            if first:
                withheld = decision
                _within(_REPORT_LIMIT_S, lambda: _withheld(withheld))
            return
        recent = decision.recent
        _within(_REPORT_LIMIT_S, lambda: _exiting(recent))
        self._left = True
        self._leave(EXIT_STALLED)

    # ------------------------------------------------------------ 现场
    def _report(self) -> None:
        try:
            _log.error("main_loop_stalled", **self.scene())
        except Exception:
            _log.exception("watchdog_scene_failed", stalled_s=round(self._idle_s, 1))

    def scene(self) -> dict[str, Any]:
        """卡了多久、最后做完了哪几步、各线程与各任务停在哪里。"""
        now = self._monotonic()
        own = {threading.get_ident(), self._thread.ident if self._thread else None}
        return {
            "stalled_s": round(self._idle_s, 1),
            "limit_s": self._limit_s(),
            "rounds": self._rounds,
            "last_stages": [
                {"stage": stage, "ago_s": round(now - at, 1)} for stage, at in tuple(self._stages)
            ],
            "threads": thread_stacks(skip={ident for ident in own if ident is not None}),
            "tasks": task_stacks(self._loop),
        }


def service_watchdog(configured_s: float, *, cycle_s: float, status_path: Path | None) -> Watchdog:
    """按一个服务的配置装配：门槛见 `stall_limit_s`，退出记录放在状态文件旁边。"""
    ledger = None
    if status_path is not None:
        ledger = status_path.with_name(status_path.name + _LEDGER_SUFFIX)
    return Watchdog(WatchdogConfig(stall_s=stall_limit_s(configured_s, cycle_s), ledger=ledger))


def _withheld(decision: ExitDecision) -> None:
    _log.error("watchdog_exit_withheld", reason=decision.reason, exits_1h=decision.recent)


def _exiting(recent: int) -> None:
    _log.error("watchdog_exiting", exit_code=EXIT_STALLED, exits_1h=recent)


def _within[T](limit_s: float, job: Callable[[], T]) -> T | None:
    """在另一个线程里做 `job`，最多等 `limit_s` 秒；没做完返回 None。

    写日志与写盘都可能一直等下去（没人读的管道、卡死线程占着的日志锁、无响应的磁盘），而那往往正是主循环
    卡死的原因，不能把看门狗也拖住。
    """
    box: list[T] = []
    helper = threading.Thread(target=lambda: box.append(job()), name="watchdog-helper", daemon=True)
    try:
        helper.start()
    except RuntimeError:  # 线程数耗尽，起不了新线程：直接做
        return job()
    helper.join(limit_s)
    return box[0] if box else None
