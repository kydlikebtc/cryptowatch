"""信号归因回填（规格 4.3）——**严禁未来数据**。

对触发时刻 T、触发价 P、窗口 W 小时：
- 到期：`now ≥ T + W + settle_delay` 才计算。
- 取数：只用 15 分钟 K 线里 `open ≥ 触发后第一根完整 K 线的开盘` 且 `收盘时刻 ≤ T + W`、
  并且在 `now` 之前已收盘的那些；含触发时刻的那根（高低点混有触发前的价格）不用。
- 结果（做多视角，百分数）：`ret = 末根收盘 / P − 1`，`mfe = 最高价 / P − 1`，
  `mae = 最低价 / P − 1`。算出结果时一并记下同期基准（见 `squeeze.benchmarks`），取不到的留空；
  其中事后补得上的，每轮合成一条提示，这一轮中途被打断也照样提示。
- 缺口：可用 K 线少于预期的 `min_kline_coverage_pct`，或缺窗口末那一根 → 不回填，下一轮再试；
  超过放弃期限后，取到了仍算不出来（或交易所答复没有这个合约）才放弃，记一条 warning 并落库
  （只记一次）。请求没成、没轮到的不算试过，下一轮再试，直到信号离开回看期。

回填阶段不能拖住整轮：各交易所并发、同一所内串行；整个阶段有时间预算，
同一所连续失败达到上限就本轮熔断（剩下的下一轮再试；答复没有这个合约的不算）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from common.logging import get_logger
from contract import SignalRules
from netkit import DEFAULT_SYMBOL_ERROR_STATUSES, ExchangeApiError, HttpStatusError
from squeeze.benchmarks import SnapshotBenchmarks, warn_left_empty
from squeeze.domain import ExchangeCollector, Kline
from squeeze.storage import OutcomeValues, SqueezeRepo, StoredSignal
from squeeze.windows import (
    HOUR_MS,
    KLINE_15M_MS,
    MIN_MS,
    Todo,
    plan_backfill,
    window_bounds,
)

_log = get_logger(__name__)

_PCT_DIGITS: Final = 4
_NO_SUCH_CONTRACT_CODES: Final = frozenset({"51001"})  # OKX；币安用 HTTP 400 表达同一件事
_GAVE_UP_NO_RESULT: Final = "过了放弃期限，取到 K 线仍算不出结果"
_GAVE_UP_NO_CONTRACT: Final = "过了放弃期限，交易所答复没有这个合约"


@dataclass(frozen=True, slots=True)
class BackfillConfig:
    """回填的运行参数（来自环境配置，不属于评分规则）。"""

    give_up_h: float
    """窗口到期后超过这么久仍凑不齐 K 线就放弃（如合约已下架）。"""
    max_signals: int
    """每轮最多为多少条信号发起 K 线请求。"""
    budget_s: float | None = None
    """整个回填阶段的时间预算（秒）；超时的交易所本轮放弃剩余部分。None 表示不限。"""
    max_consecutive_failures: int | None = None
    """同一交易所连续失败多少条就本轮熔断。None 表示不熔断。"""

    def __post_init__(self) -> None:
        if self.budget_s is not None and self.budget_s <= 0:
            raise ValueError(f"budget_s 必须为正: {self.budget_s}")
        if self.max_consecutive_failures is not None and self.max_consecutive_failures < 1:
            raise ValueError(f"max_consecutive_failures 必须 ≥ 1: {self.max_consecutive_failures}")


@dataclass(frozen=True, slots=True)
class OutcomeCalc:
    """一次窗口计算的结果；`values` 为 None 时 `reason` 说明为什么没回填。"""

    values: OutcomeValues | None
    reason: str | None
    used: int
    expected: int


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """一轮回填的汇总。"""

    filled: int = 0
    skipped: int = 0
    errors: tuple[str, ...] = ()
    given_up: int = 0
    """本轮新放弃的窗口数（过了期限，这次试过仍没有结果）。"""
    benchmarks_left_empty: int = 0
    """本轮写入了结果、同期基准却空着，要手动运行 `squeeze.benchfill` 才补得上的窗口数。"""


@dataclass(slots=True)
class _Tally:
    """一个交易所本轮回填的累计（内部可变：被预算打断时已完成的部分不能丢）。"""

    filled: int = 0
    skipped: int = 0
    given_up: int = 0
    errors: list[str] = field(default_factory=list)
    left_empty_ends: list[int] = field(default_factory=list)
    """基准空着、事后补得上的各窗口的终点。"""


def _usable(klines: Sequence[Kline], start: int, end: int, now_ms: int) -> list[Kline]:
    """窗口内、对齐 15 分钟、已收盘的 K 线，按开盘时刻升序去重。"""
    by_open = {
        k.open_ms: k
        for k in klines
        if start <= k.open_ms < end
        and k.open_ms % KLINE_15M_MS == 0
        and k.open_ms + KLINE_15M_MS <= now_ms
    }
    return [by_open[open_ms] for open_ms in sorted(by_open)]


def compute_outcome(
    *,
    price: float,
    triggered_ms: int,
    window_h: int,
    klines: Sequence[Kline],
    now_ms: int,
    min_coverage_pct: float,
) -> OutcomeCalc:
    """计算一个窗口的 ret / MFE / MAE（纯函数）；数据不够时返回原因而不是结果。"""
    start, end = window_bounds(triggered_ms, window_h)
    expected = max(0, (end - start) // KLINE_15M_MS)
    usable = _usable(klines, start, end, now_ms)
    used = len(usable)
    if price <= 0:
        return OutcomeCalc(None, "bad_price", used, expected)
    if expected == 0 or used * 100 < expected * min_coverage_pct:
        return OutcomeCalc(None, "kline_gap", used, expected)
    if usable[-1].open_ms != end - KLINE_15M_MS:
        return OutcomeCalc(None, "last_kline_missing", used, expected)

    def pct(level: float) -> float:
        return round((level / price - 1) * 100, _PCT_DIGITS)

    values = OutcomeValues(
        ret_pct=pct(usable[-1].close),
        mfe_pct=pct(max(k.high for k in usable)),
        mae_pct=pct(min(k.low for k in usable)),
        filled_ms=now_ms,
    )
    return OutcomeCalc(values, None, used, expected)


def _no_longer_served(exc: Exception) -> bool:
    """交易所明确答复没有这个合约，再问多少次都一样；网络错误、限流、服务端故障都不算。"""
    if isinstance(exc, HttpStatusError):
        return exc.status in DEFAULT_SYMBOL_ERROR_STATUSES
    return isinstance(exc, ExchangeApiError) and exc.code in _NO_SUCH_CONTRACT_CODES


@dataclass(frozen=True, slots=True)
class _Filler:
    """一轮回填里各信号共用的东西。"""

    repo: SqueezeRepo
    rules: SignalRules
    now_ms: int
    cfg: BackfillConfig
    benchmarks: SnapshotBenchmarks

    def give_up(self, signal: StoredSignal, window_h: int, **why: object) -> int:
        """落库并记一条 warning；已记过的不重复。返回新放弃的个数。"""
        if not self.repo.mark_given_up(signal.id, window_h, at_ms=self.now_ms):
            return 0
        _log.warning(
            "backfill_given_up",
            signal_id=signal.id,
            exchange=signal.exchange,
            inst_id=signal.inst_id,
            window_h=window_h,
            triggered_ms=signal.triggered_ms,
            give_up_h=self.cfg.give_up_h,
            **why,
        )
        return 1

    async def fill(self, collector: ExchangeCollector, todo: Todo, tally: _Tally) -> None:
        """为一条信号拉一次 K 线（覆盖最长的待回填窗口），逐窗口计算并写库。"""
        signal = todo.signal
        start, end = window_bounds(signal.triggered_ms, max(todo.windows))
        klines = await collector.fetch_klines_15m(signal.inst_id, start, end)
        for window_h in todo.windows:
            calc = compute_outcome(
                price=signal.price,
                triggered_ms=signal.triggered_ms,
                window_h=window_h,
                klines=klines,
                now_ms=self.now_ms,
                min_coverage_pct=self.rules.min_kline_coverage_pct,
            )
            bars = {"used": calc.used, "expected": calc.expected}
            log = _log.bind(signal_id=signal.id, inst_id=signal.inst_id, window_h=window_h)
            if calc.values is not None:
                key = (signal.exchange, signal.triggered_ms, window_h)
                bench = self.benchmarks.of(*key)
                self.repo.save_outcome(signal.id, window_h, replace(calc.values, benchmark=bench))
                tally.filled += 1
                if self.benchmarks.can_benchfill(*key):
                    tally.left_empty_ends.append(window_bounds(signal.triggered_ms, window_h)[1])
                log.info(
                    "backfill_filled",
                    ret_pct=calc.values.ret_pct,
                    btc_ret_pct=bench.btc_ret_pct,
                    peers_ret_pct=bench.peers_ret_pct,
                    **bars,
                )
            elif window_h in todo.overdue:
                tally.given_up += self.give_up(
                    signal, window_h, reason=_GAVE_UP_NO_RESULT, cause=calc.reason, **bars
                )
            else:
                tally.skipped += 1
                log.warning("backfill_skipped", reason=calc.reason, **bars)

    def settle_missing(self, todo: Todo, exc: Exception, tally: _Tally) -> None:
        """交易所已经没有这个合约：放弃其中过期的窗口，还在期限内的不动。"""
        cause = type(exc).__name__
        for window_h in todo.overdue:
            tally.given_up += self.give_up(
                todo.signal, window_h, reason=_GAVE_UP_NO_CONTRACT, cause=cause, detail=str(exc)
            )


async def _fill_exchange(
    filler: _Filler, collector: ExchangeCollector, todos: Sequence[Todo], tally: _Tally
) -> None:
    """串行回填一个交易所的信号；单条失败只记入 `tally.errors`，连续失败达到上限就熔断。"""
    streak, limit = 0, filler.cfg.max_consecutive_failures
    for index, todo in enumerate(todos):
        signal = todo.signal
        try:
            await filler.fill(collector, todo, tally)
        except Exception as exc:  # 单条失败不影响其余
            gone = _no_longer_served(exc)
            # 有答复就不是连不上：几个一起下架的合约不能熔断，否则后面正常的合约每轮都轮不到。
            streak = 0 if gone else streak + 1
            if gone:
                filler.settle_missing(todo, exc, tally)
                if todo.only_overdue:
                    continue
            _log.exception("backfill_failed", signal_id=signal.id, inst_id=signal.inst_id)
            tally.errors.append(
                f"{signal.exchange}: {signal.inst_id} 归因回填失败: {type(exc).__name__}"
            )
            rest = len(todos) - index - 1
            if limit is not None and streak >= limit and rest > 0:
                _log.error(
                    "backfill_breaker_open", exchange=signal.exchange, streak=streak, skipped=rest
                )
                tally.errors.append(
                    f"{signal.exchange}: 连续 {streak} 条回填失败，本轮跳过其余 {rest} 条"
                )
                return
            continue
        streak = 0


async def _run_within_budget(
    jobs: Mapping[str, asyncio.Task[None]], budget_s: float | None
) -> tuple[str, ...]:
    """等各交易所的回填任务；超出预算的取消掉。返回被取消的交易所名。"""
    if not jobs:
        return ()
    try:
        _, pending = await asyncio.wait(jobs.values(), timeout=budget_s)
    except BaseException:  # 外层取消：不能把子任务留在后台，外层一返回就会关客户端、关库
        for task in jobs.values():
            task.cancel()
        await asyncio.gather(*jobs.values(), return_exceptions=True)
        raise
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    return tuple(name for name, task in jobs.items() if task in pending)


def _group_by_exchange(todos: Sequence[Todo]) -> dict[str, list[Todo]]:
    grouped: dict[str, list[Todo]] = {}
    for todo in todos:
        grouped.setdefault(todo.signal.exchange, []).append(todo)
    return grouped


async def _settle_jobs(
    jobs: Mapping[str, asyncio.Task[None]], budget_s: float | None
) -> tuple[str, ...]:
    """等各所回填在总预算内跑完，返回超时的交易所；任务里的不可恢复错误原样抛给调度层。"""
    timed_out = await _run_within_budget(jobs, budget_s)
    for exchange in timed_out:
        _log.error("backfill_timed_out", exchange=exchange, budget_s=budget_s)
    for exchange, task in jobs.items():
        error = None if exchange in timed_out else task.exception()
        if error is not None:  # 数据库等不可恢复错误
            raise error
    return tuple(timed_out)


def _given_up_errors(given_up: int) -> tuple[str, ...]:
    if not given_up:
        return ()
    return (f"归因回填：{given_up} 个窗口超过放弃期限仍无完整 K 线，已放弃",)


def _report(
    tallies: Collection[_Tally],
    orphan_errors: Sequence[str],
    timed_out: Sequence[str],
    cfg: BackfillConfig,
) -> BackfillReport:
    given_up = sum(t.given_up for t in tallies)
    errors = (
        *orphan_errors,
        *(e for t in tallies for e in t.errors),
        *(
            f"{name}: 归因回填超时（预算 {cfg.budget_s or 0:g} 秒），剩余的下一轮再试"
            for name in timed_out
        ),
        *_given_up_errors(given_up),
    )
    return BackfillReport(
        filled=sum(t.filled for t in tallies),
        skipped=sum(t.skipped for t in tallies),
        errors=errors,
        given_up=given_up,
        benchmarks_left_empty=sum(len(t.left_empty_ends) for t in tallies),
    )


def _within_lookback(
    repo: SqueezeRepo, rules: SignalRules, now_ms: int, give_up_h: float
) -> tuple[StoredSignal, ...]:
    """还要管的信号，旧的在前。

    过了最后一个窗口的放弃期限再多看一段：没试成的过期窗口靠它重试，也到此为止，不会无限试下去。
    """
    longest_h = max(rules.windows_h)
    horizon_ms = int((longest_h + give_up_h) * HOUR_MS) + rules.settle_delay_min * MIN_MS
    lookback_ms = horizon_ms + int(max(give_up_h, longest_h) * HOUR_MS)
    return tuple(reversed(repo.signals_since(now_ms - lookback_ms)))


async def backfill(
    repo: SqueezeRepo,
    collectors: Mapping[str, ExchangeCollector],
    rules: SignalRules,
    *,
    now_ms: int,
    cfg: BackfillConfig,
) -> BackfillReport:
    """回填所有到期窗口；单条信号失败只记入 `errors`，不影响其余。"""
    recent = _within_lookback(repo, rules, now_ms, cfg.give_up_h)
    known = repo.given_up_windows(recent[0].triggered_ms) if recent else frozenset()
    todos = plan_backfill(recent, known, rules, now_ms=now_ms, give_up_h=cfg.give_up_h)
    filler = _Filler(repo, rules, now_ms, cfg, SnapshotBenchmarks(repo.archive))
    tallies: dict[str, _Tally] = {}
    jobs: dict[str, asyncio.Task[None]] = {}
    orphan_errors: list[str] = []
    for exchange, items in _group_by_exchange(todos[: cfg.max_signals]).items():
        collector = collectors.get(exchange)
        if collector is None:
            orphan_errors.extend(
                f"{exchange}: 信号 {t.signal.id} 无可用采集器，无法回填" for t in items
            )
            continue
        tallies[exchange] = _Tally()
        jobs[exchange] = asyncio.create_task(
            _fill_exchange(filler, collector, items, tallies[exchange])
        )
    try:
        timed_out = await _settle_jobs(jobs, cfg.budget_s)
    finally:  # 已写入的窗口下一轮不再处理：这一轮被打断或写库失败，也要当场提示
        warn_left_empty([end_ms for t in tallies.values() for end_ms in t.left_empty_ends])
    report = _report(tallies.values(), orphan_errors, timed_out, cfg)
    _log.info(
        "backfill_done",
        pending_signals=len(todos),
        overdue_only=sum(t.only_overdue for t in todos),
        processed=min(len(todos), cfg.max_signals),
        filled=report.filled,
        skipped=report.skipped,
        given_up=report.given_up,
        benchmarks_left_empty=report.benchmarks_left_empty,
        timed_out=list(timed_out),
        errors=len(report.errors),
    )
    return report
