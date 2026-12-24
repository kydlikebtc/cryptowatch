"""信号归因回填（规格 4.3）——**严禁未来数据**。

对触发时刻 T、触发价 P、窗口 W 小时：
- 到期：`now ≥ T + W + settle_delay` 才计算。
- 取数：只用 15 分钟 K 线里 `open ≥ 触发后第一根完整 K 线的开盘` 且 `收盘时刻 ≤ T + W`、
  并且在 `now` 之前已收盘的那些；含触发时刻的那根（高低点混有触发前的价格）不用。
- 结果（做多视角，百分数）：`ret = 末根收盘 / P − 1`，`mfe = 最高价 / P − 1`，
  `mae = 最低价 / P − 1`。
- 缺口：可用 K 线少于预期的 `min_kline_coverage_pct`，或缺窗口末那一根 → 不回填，下一轮再试；
  超过放弃期限后不再请求，放弃的那一刻记一条 warning 并落库（只记一次）。

回填阶段不能拖住整轮：各交易所并发、同一所内串行；整个阶段有时间预算，
同一所连续失败达到上限就本轮熔断（剩下的下一轮再试）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from common.logging import get_logger
from contract import SignalRules
from squeeze.domain import ExchangeCollector, Kline
from squeeze.storage import OutcomeValues, SqueezeRepo, StoredSignal

_log = get_logger(__name__)

KLINE_15M_MS: Final = 900_000
_HOUR_MS: Final = 3_600_000
_MIN_MS: Final = 60_000
_PCT_DIGITS: Final = 4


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
    """本轮新确认放弃的窗口数（超过放弃期限仍未回填）。"""


@dataclass(slots=True)
class _Tally:
    """一个交易所本轮回填的累计（内部可变：被预算打断时已完成的部分不能丢）。"""

    filled: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def window_bounds(triggered_ms: int, window_h: int) -> tuple[int, int]:
    """窗口内可用 K 线的开盘时刻范围 `[start, end)`。

    start 是触发后第一根完整 K 线的开盘（向上取整到 15 分钟）；
    end 是最后一根「在窗口结束前收盘」的 K 线的收盘时刻（向下取整）。
    """
    start = -(-triggered_ms // KLINE_15M_MS) * KLINE_15M_MS
    end = (triggered_ms + window_h * _HOUR_MS) // KLINE_15M_MS * KLINE_15M_MS
    return start, end


def is_due(triggered_ms: int, window_h: int, *, now_ms: int, settle_delay_min: int) -> bool:
    """窗口是否已到可回填的时刻。"""
    return now_ms >= triggered_ms + window_h * _HOUR_MS + settle_delay_min * _MIN_MS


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


def _give_up_deadline_ms(
    signal: StoredSignal, window_h: int, rules: SignalRules, give_up_h: float
) -> float:
    """过了这个时刻仍没回填的窗口就放弃。"""
    return (
        signal.triggered_ms
        + window_h * _HOUR_MS
        + give_up_h * _HOUR_MS
        + rules.settle_delay_min * _MIN_MS
    )


def _pending_windows(
    signal: StoredSignal, rules: SignalRules, now_ms: int, give_up_h: float
) -> tuple[int, ...]:
    """该信号已到期、未回填、且还没超过放弃期限的窗口。"""
    return tuple(
        w
        for w in sorted(rules.windows_h)
        if signal.outcome(w) is None
        and is_due(signal.triggered_ms, w, now_ms=now_ms, settle_delay_min=rules.settle_delay_min)
        and now_ms <= _give_up_deadline_ms(signal, w, rules, give_up_h)
    )


def expired_windows(
    signal: StoredSignal, rules: SignalRules, now_ms: int, give_up_h: float
) -> tuple[int, ...]:
    """该信号未回填且已超过放弃期限的窗口，升序：这些不会再回填了。

    与「还要不要再试」用同一条期限算出，不查放弃标记：早于回看期的老信号没有标记，但同样不会再有
    结果；补过归因的窗口有结果，也就不会出现在这里。
    """
    return tuple(
        w
        for w in sorted(rules.windows_h)
        if signal.outcome(w) is None and now_ms > _give_up_deadline_ms(signal, w, rules, give_up_h)
    )


def _mark_given_up(
    repo: SqueezeRepo,
    signals: Sequence[StoredSignal],
    rules: SignalRules,
    now_ms: int,
    cfg: BackfillConfig,
) -> int:
    """把刚超过放弃期限的窗口落库并各记一条 warning；已记过的不重复。返回新放弃的个数。"""
    if not signals:
        return 0
    known = repo.given_up_windows(min(s.triggered_ms for s in signals))
    fresh = 0
    for signal in signals:
        for window_h in expired_windows(signal, rules, now_ms, cfg.give_up_h):
            if (signal.id, window_h) in known:
                continue
            if not repo.mark_given_up(signal.id, window_h, at_ms=now_ms):
                continue
            fresh += 1
            _log.warning(
                "backfill_given_up",
                signal_id=signal.id,
                exchange=signal.exchange,
                inst_id=signal.inst_id,
                window_h=window_h,
                triggered_ms=signal.triggered_ms,
                give_up_h=cfg.give_up_h,
                reason="超过放弃期限仍未取得完整 K 线",
            )
    return fresh


async def _fill_signal(
    repo: SqueezeRepo,
    collector: ExchangeCollector,
    signal: StoredSignal,
    windows: Sequence[int],
    rules: SignalRules,
    now_ms: int,
) -> tuple[int, int]:
    """为一条信号拉一次 K 线（覆盖最长的待回填窗口），逐窗口计算并写库。返回 (回填数, 跳过数)。"""
    start, end = window_bounds(signal.triggered_ms, max(windows))
    klines = await collector.fetch_klines_15m(signal.inst_id, start, end)
    filled = skipped = 0
    for window_h in windows:
        calc = compute_outcome(
            price=signal.price,
            triggered_ms=signal.triggered_ms,
            window_h=window_h,
            klines=klines,
            now_ms=now_ms,
            min_coverage_pct=rules.min_kline_coverage_pct,
        )
        log = _log.bind(signal_id=signal.id, inst_id=signal.inst_id, window_h=window_h)
        if calc.values is None:
            skipped += 1
            log.warning(
                "backfill_skipped", reason=calc.reason, used=calc.used, expected=calc.expected
            )
            continue
        repo.save_outcome(signal.id, window_h, calc.values)
        filled += 1
        log.info(
            "backfill_filled", ret_pct=calc.values.ret_pct, used=calc.used, expected=calc.expected
        )
    return filled, skipped


_Todo = tuple[StoredSignal, tuple[int, ...]]


async def _fill_exchange(
    repo: SqueezeRepo,
    collector: ExchangeCollector,
    todo: Sequence[_Todo],
    rules: SignalRules,
    now_ms: int,
    cfg: BackfillConfig,
    tally: _Tally,
) -> None:
    """串行回填一个交易所的信号；单条失败只记入 `tally.errors`，连续失败达到上限就熔断。"""
    streak = 0
    for index, (signal, windows) in enumerate(todo):
        try:
            done, missed = await _fill_signal(repo, collector, signal, windows, rules, now_ms)
        except Exception as exc:  # 单条失败不影响其余
            _log.exception("backfill_failed", signal_id=signal.id, inst_id=signal.inst_id)
            tally.errors.append(
                f"{signal.exchange}: {signal.inst_id} 归因回填失败: {type(exc).__name__}"
            )
            streak += 1
            rest = len(todo) - index - 1
            limit = cfg.max_consecutive_failures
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
        tally.filled += done
        tally.skipped += missed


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


def _group_by_exchange(todo: Sequence[_Todo]) -> dict[str, list[_Todo]]:
    grouped: dict[str, list[_Todo]] = {}
    for item in todo:
        grouped.setdefault(item[0].exchange, []).append(item)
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


async def backfill(
    repo: SqueezeRepo,
    collectors: Mapping[str, ExchangeCollector],
    rules: SignalRules,
    *,
    now_ms: int,
    cfg: BackfillConfig,
) -> BackfillReport:
    """回填所有到期窗口；单条信号失败只记入 `errors`，不影响其余。"""
    longest_h = max(rules.windows_h)
    horizon_ms = int((longest_h + cfg.give_up_h) * _HOUR_MS) + rules.settle_delay_min * _MIN_MS
    # 多回看一段：最后一个窗口恰在 horizon 处放弃，不回看就永远看不到它「已放弃」。
    lookback_ms = horizon_ms + int(max(cfg.give_up_h, longest_h) * _HOUR_MS)
    recent = tuple(reversed(repo.signals_since(now_ms - lookback_ms)))  # 旧的先填
    given_up = _mark_given_up(repo, recent, rules, now_ms, cfg)
    todo = [
        (signal, windows)
        for signal in recent
        if (windows := _pending_windows(signal, rules, now_ms, cfg.give_up_h))
    ]
    tallies: dict[str, _Tally] = {}
    jobs: dict[str, asyncio.Task[None]] = {}
    orphan_errors: list[str] = []
    for exchange, items in _group_by_exchange(todo[: cfg.max_signals]).items():
        collector = collectors.get(exchange)
        if collector is None:
            orphan_errors.extend(
                f"{exchange}: 信号 {signal.id} 无可用采集器，无法回填" for signal, _ in items
            )
            continue
        tallies[exchange] = _Tally()
        jobs[exchange] = asyncio.create_task(
            _fill_exchange(repo, collector, items, rules, now_ms, cfg, tallies[exchange])
        )
    timed_out = await _settle_jobs(jobs, cfg.budget_s)
    errors = [
        *orphan_errors,
        *(e for tally in tallies.values() for e in tally.errors),
        *(
            f"{name}: 归因回填超时（预算 {cfg.budget_s or 0:g} 秒），剩余的下一轮再试"
            for name in timed_out
        ),
        *_given_up_errors(given_up),
    ]
    filled = sum(t.filled for t in tallies.values())
    skipped = sum(t.skipped for t in tallies.values())
    _log.info(
        "backfill_done",
        pending_signals=len(todo),
        processed=min(len(todo), cfg.max_signals),
        filled=filled,
        skipped=skipped,
        given_up=given_up,
        timed_out=list(timed_out),
        errors=len(errors),
    )
    return BackfillReport(filled=filled, skipped=skipped, errors=tuple(errors), given_up=given_up)
