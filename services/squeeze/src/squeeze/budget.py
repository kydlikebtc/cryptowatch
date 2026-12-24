"""启动自检：配置本身就让每一轮都失败、或让信号永远记不下来时，启动就拒绝并说清楚怎么改。

- **扫描预算**：每所一轮的最短耗时由限流决定（请求数 ÷ 速率），与网络快慢无关。它若超过
  「扫描间隔 × 预算比例」，每一轮都会被判超时、整所的数据都丢掉。
- **扫描间隔与阶段容忍时长**：间隔比 `stage_gap_min` 还长时，每一轮都算「中断」，永远看不到
  「进入阶段」，也就一条信号都不会有。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import SignalRules, SqueezeRules
from squeeze.config import ConfigError, Settings
from squeeze.domain import ExchangeCollector, ScanLoad

_log = get_logger(__name__)
_S_PER_MIN: Final = 60


@dataclass(frozen=True, slots=True)
class _Estimate:
    """一所一轮的最短耗时，由最慢的那个限流分组决定。"""

    exchange: str
    load: ScanLoad


def _estimates(collectors: Iterable[ExchangeCollector], symbols: int) -> tuple[_Estimate, ...]:
    """各采集器的估算；没提供 `scan_loads`（协议之外）的跳过。"""
    found: list[_Estimate] = []
    for collector in collectors:
        scan_loads = getattr(collector, "scan_loads", None)
        if scan_loads is None:
            _log.debug("scan_budget_unknown", exchange=collector.name)
            continue
        loads: tuple[ScanLoad, ...] = scan_loads(symbols)
        found.append(_Estimate(collector.name, max(loads, key=lambda load: load.min_s)))
    return tuple(found)


def _refuse(slow: Sequence[_Estimate], symbols: int, budget_s: float, settings: Settings) -> None:
    """报出超预算的交易所与最小可用间隔。"""
    ratio = settings.scan_budget_ratio
    shortest_s = math.ceil(max(e.load.min_s for e in slow) / ratio)
    names = "、".join(
        f"{e.exchange} 最少要 {e.load.min_s:g} 秒（{e.load.group} 分组限流）" for e in slow
    )
    _log.error(
        "scan_budget_too_small",
        interval_s=settings.interval_s,
        budget_s=budget_s,
        symbols=symbols,
        exchanges=[e.exchange for e in slow],
        shortest_interval_s=shortest_s,
    )
    raise ConfigError(
        f"SQUEEZE_INTERVAL_S={settings.interval_s} 太短，每一轮都会超时：深扫 {symbols} 个合约，"
        f"{names}，而每所的预算只有 {budget_s:g} 秒（间隔 × SQUEEZE_SCAN_BUDGET_RATIO {ratio:g}）。"
        f"请把 SQUEEZE_INTERVAL_S 调到至少 {shortest_s}"
    )


def check_scan_budget(
    collectors: Iterable[ExchangeCollector], settings: Settings, rules: SqueezeRules
) -> None:
    """估算每所最短扫描耗时：超过预算就拒绝启动，余量不足 `scan_budget_margin` 只告警。

    按规则允许的最多深扫数算；实际入围的可能更少，所以是保守的下限。

    Raises:
        ConfigError: 有交易所注定超时；消息里给出最小可用的扫描间隔。
    """
    symbols = rules.prefilter.deep_scan_limit
    budget_s = settings.interval_s * settings.scan_budget_ratio
    estimates = _estimates(collectors, symbols)
    for e in estimates:
        headroom = 1 - e.load.min_s / budget_s
        fields = {
            "exchange": e.exchange,
            "group": e.load.group,
            "symbols": symbols,
            "min_s": round(e.load.min_s, 1),
            "budget_s": budget_s,
            "headroom_pct": round(headroom * 100, 1),
        }
        _log.info("scan_budget_checked", **fields)
        if 0 <= headroom < settings.scan_budget_margin:
            _log.warning("scan_budget_tight", margin=settings.scan_budget_margin, **fields)
    slow = [e for e in estimates if e.load.min_s > budget_s]
    if slow:
        _refuse(slow, symbols, budget_s, settings)


def check_stage_gap(settings: Settings, rules: SignalRules) -> None:
    """扫描间隔必须短于阶段中断的容忍时长；漏一轮就会算中断时只告警。

    Raises:
        ConfigError: 按「只在进入时记信号」的规则，这个间隔下永远不会有信号。
    """
    if rules.repeat_in_stage:
        return
    interval_min, gap_min = settings.interval_s // _S_PER_MIN, rules.stage_gap_min
    if interval_min > gap_min:
        _log.error("stage_gap_too_small", interval_s=settings.interval_s, stage_gap_min=gap_min)
        raise ConfigError(
            f"SQUEEZE_INTERVAL_S={settings.interval_s} 超过了规则的 stage_gap_min={gap_min} 分钟，"
            f"每一轮都会算作中断，永远记不下信号。请把间隔调到 {gap_min * _S_PER_MIN} 秒以内"
        )
    if 2 * settings.interval_s // _S_PER_MIN > gap_min:
        _log.warning(
            "stage_gap_tight",
            interval_s=settings.interval_s,
            stage_gap_min=gap_min,
            reason="漏掉一轮就算中断，停留时长会重新起算",
        )
