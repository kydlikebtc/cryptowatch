"""套单识别（P2 规格 3.6，4H）。签名在地基阶段定稿，实现方只填函数体。

纯函数、只用已收盘 K 线；每个场所（`rules.traps.venues`）一份状态。
- 触发：某根 4H 的 OI 增量（收盘时 OI − 开盘时 OI，取自 `ctx.oi`）≥ 该所此前 `oi_base_days` 天
  4H OI 增量的 `oi_pctl` 分位（样本少于 `oi_min_samples` 根不判；样本只取这根之前的）。
  该根永续主动净买 > 0 判多单、< 0 判空单（恰为 0 不判）；成本区 = 该根 [low, high]。
  缺了几分钟买卖量的，只有缺口改变不了方向时才判：带买卖量的分钟占比 ≥ `bars.min_coverage`，
  且已知净买的绝对值大于缺口那几分钟的总成交量（全算成反方向也翻不过来）；否则不判。
- 跟踪：之后任一 4H 收盘落到成本区之外——对该方向不利（多单收在下方 / 空单收在上方）→ `trapped`，
  但离开那根 `vol_rel < exit_vol`（或基线不足）先标 `tentative`，之后再有一根不利收盘转 `trapped`；
  有利方向离开 → `in_profit`。状态可以来回变化（回到区内不改状态）。
- 强度：进场后 `strength_bars` 根内 `ctx.spot_bars` 的主动净量之和的绝对值 ÷ 现货单根均量
  （地基阶段写的是「该窗口同长度的均量」，实测后改为单根，原因见下），
  ≥ `strength_strong` 强、≥ `strength_mid` 中、其余弱；根数未满为 None。
- 归档：距 `detected_ms` 满 `track_h` 小时 → `archived`，移入 `state.archived`。

实现细节：
- K 线开 / 收盘时刻的 OI 只取**不晚于该时刻**的最近一条快照（容差内）：比「时间上最近」更严，
  这样入参里带着更晚的快照时结果也不变（无未来函数）。
- 分位数用线性插值；触发还要求 OI 增量 > 0（OI 在减少不是进场）。达到阈值但判不出方向的那根
  如实跳过并记日志（Bybit / OKX 停机期间的逐分钟买卖量补不回来，就是这种情况）。
- 按缺口判出来的那笔，`net_base` 只含有买卖量的分钟，`flow_coverage` 记下占比，页面与提醒的明细
  里写明；买卖量齐全的为 None。
- 成本区含边界：收盘价恰在 `zone_lo` / `zone_hi` 上算区内。
- 强度比值 = |进场后 `strength_bars` 根现货主动净量之和| ÷ 现货同周期**单根**均量（进场前
  `vol_base_days` 天，至少 `vol_min_bars` 根），即规格的「3 根内现货 CVD ÷ 均量」，分母不乘根数。
  用 63 天真实 4H 行情核对过默认阈值：分母若再乘根数，≥ 0.35 的只有约 2%、≥ 0.8 的为 0，
  分档形同虚设；按单根均量则约 25% 达到中、约 3% 达到强。阈值因此与 `strength_bars = 3` 绑定，
  改根数须同步改阈值。只用收盘时刻不晚于当前这根的现货条；
  窗口内缺条 / 缺买卖量 / 基线不足都为 None。
- 归档：收盘时刻到达 `expires_ms` 的那根只做归档，不再用它的收盘价改状态。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace

from common.logging import get_logger
from market.calc._bars import avg_volume, pending_bars
from market.calc._barwin import DAY_MS, HOUR_MS, check_series, open_times, vol_rel, window
from market.calc._traps_oi import build_lookup, percentile
from market.calc.states import NO_CURSOR, TrapState
from market.calc.types_p2 import TrapCtx
from market.domain import Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Trap, TrapSide, TrapStatus, TrapStrength
from market.rules.structure_model import StructureRules, TrapRules

__all__ = ["init_state", "rebuild", "step"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Feed:
    """一次 `step` 调用里不变的只读输入（带二分用的时刻索引）。"""

    bars: Sequence[BarAgg]
    opens: Sequence[int]
    deltas: Sequence[float | None]
    spot: Sequence[BarAgg]
    spot_opens: Sequence[int]
    bar_ms: int


def init_state(venue: Venue) -> TrapState:
    """某场所的空状态：`cursor_ms = NO_CURSOR`、无跟踪中的套单、无归档。"""
    return TrapState(venue, NO_CURSOR)


def _strength(
    trap: Trap, now_ms: int, feed: _Feed, cfg: TrapRules
) -> tuple[TrapStrength, float] | None:
    """进场后 `strength_bars` 根现货主动净量之和的绝对值 ÷ 现货单根均量；算不出为 None。"""
    start = trap.detected_ms
    end = start + cfg.strength_bars * feed.bar_ms
    if now_ms < end:
        return None
    flows = [b.net_base for b in window(feed.spot, feed.spot_opens, start, end)]
    known = [flow for flow in flows if flow is not None]
    if len(known) != cfg.strength_bars:
        return None
    base_ms = round(cfg.vol_base_days * DAY_MS)
    average = avg_volume(
        window(feed.spot, feed.spot_opens, start - base_ms, start),
        before_ms=start,
        window_ms=base_ms,
        min_bars=cfg.vol_min_bars,
    )
    if average is None or average <= 0:
        return None
    ratio = abs(sum(known)) / average
    if ratio >= cfg.strength_strong:
        return "strong", ratio
    return ("mid" if ratio >= cfg.strength_mid else "weak"), ratio


def _next_status(trap: Trap, bar: BarAgg, feed: _Feed, cfg: TrapRules) -> TrapStatus:
    """按这根的收盘价给出套单的新状态（不变则返回原状态）。"""
    if trap.zone_lo <= bar.close <= trap.zone_hi:
        return trap.status
    above = bar.close > trap.zone_hi
    if above == (trap.side == "long"):
        return "in_profit"
    if trap.status in ("tentative", "trapped"):
        return "trapped"
    rel = vol_rel(feed.bars, feed.opens, bar, base_days=cfg.vol_base_days,
                  min_bars=cfg.vol_min_bars)  # fmt: skip
    status: TrapStatus = "tentative" if rel is None or rel < cfg.exit_vol else "trapped"
    _log.debug("trap_adverse_exit", key=trap.key, close=bar.close, vol_rel=rel,
               exit_vol=cfg.exit_vol, status=status)  # fmt: skip
    return status


def _track(trap: Trap, bar: BarAgg, feed: _Feed, cfg: TrapRules) -> Trap:
    """用进场之后的一根 K 线更新一笔套单：归档、补强度、改状态。"""
    if bar.close_ms >= trap.expires_ms:
        _log.info("trap_archived", key=trap.key, last_status=trap.status, bar_ms=bar.open_ms,
                  strength=trap.strength)  # fmt: skip
        return replace(trap, status="archived", status_ms=bar.close_ms, prev_status=trap.status)
    if trap.strength_ratio is None:
        graded = _strength(trap, bar.close_ms, feed, cfg)
        if graded is not None:
            trap = replace(trap, strength=graded[0], strength_ratio=graded[1])
            _log.info("trap_strength", key=trap.key, strength=graded[0], ratio=graded[1],
                      strong=cfg.strength_strong, mid=cfg.strength_mid)  # fmt: skip
    status = _next_status(trap, bar, feed, cfg)
    if status == trap.status:
        return trap
    _log.info("trap_status_changed", key=trap.key, was=trap.status, status=status,
              close=bar.close, zone_lo=trap.zone_lo, zone_hi=trap.zone_hi,
              bar_ms=bar.open_ms)  # fmt: skip
    return replace(trap, status=status, status_ms=bar.close_ms, prev_status=trap.status)


def _side_net(bar: BarAgg, min_coverage: float) -> float | None:
    """能定方向的主动净买量；缺口可能让方向反过来、或没有买卖量时为 None。"""
    if bar.net_base is not None:
        return bar.net_base
    known, coverage = bar.partial_flow, bar.flow_coverage
    if known is None or coverage is None or coverage < min_coverage:
        return None
    return known.net_base if abs(known.net_base) > known.gap_vol_base else None


def _detect(
    venue: Venue, feed: _Feed, index: int, cfg: TrapRules, min_coverage: float
) -> Trap | None:
    """`feed.bars[index]` 这根是否构成一笔新的集中进场；样本只取它之前的条。"""
    bar, delta = feed.bars[index], feed.deltas[index]
    if delta is None:
        return None
    first = bisect_left(feed.opens, bar.open_ms - round(cfg.oi_base_days * DAY_MS))
    samples = [d for d in feed.deltas[first:index] if d is not None]
    if len(samples) < cfg.oi_min_samples:
        return None
    limit = percentile(samples, cfg.oi_pctl)
    if delta <= 0 or delta < limit:
        return None
    net = _side_net(bar, min_coverage)
    if net is None or net == 0:
        known = bar.partial_flow
        _log.info("trap_skipped_no_side", venue=venue, bar_ms=bar.open_ms, oi_delta_base=delta,
                  oi_limit_base=limit, has_flow=bar.net_base is not None,
                  flow_coverage=bar.flow_coverage, min_coverage=min_coverage,
                  known_net_base=None if known is None else known.net_base,
                  gap_vol_base=None if known is None else known.gap_vol_base)  # fmt: skip
        return None
    side: TrapSide = "long" if net > 0 else "short"
    trap = Trap(
        key=f"{venue}:{side}:{bar.open_ms}",
        venue=venue,
        side=side,
        entry_ms=bar.open_ms,
        detected_ms=bar.close_ms,
        zone_lo=bar.low,
        zone_hi=bar.high,
        oi_delta_base=delta,
        oi_p90_base=limit,
        net_base=net,
        strength=None,
        strength_ratio=None,
        status="open",
        status_ms=bar.close_ms,
        prev_status=None,
        expires_ms=bar.close_ms + round(cfg.track_h * HOUR_MS),
        flow_coverage=bar.flow_coverage,
    )
    _log.info("trap_detected", key=trap.key, oi_delta_base=delta, oi_limit_base=limit,
              oi_pctl=cfg.oi_pctl, samples=len(samples), net_base=net,
              flow_coverage=bar.flow_coverage, zone_lo=bar.low, zone_hi=bar.high)  # fmt: skip
    return trap


def _advance(
    state: TrapState, feed: _Feed, index: int, cfg: TrapRules, min_coverage: float
) -> TrapState:
    """处理 `feed.bars[index]` 这一根：先更新跟踪中的套单，再看它自己是否构成新的进场。"""
    bar = feed.bars[index]
    tracked = tuple(_track(trap, bar, feed, cfg) for trap in state.open)
    gone = tuple(trap for trap in tracked if trap.status == "archived")
    fresh = _detect(state.venue, feed, index, cfg, min_coverage)
    return TrapState(
        venue=state.venue,
        cursor_ms=bar.open_ms,
        open=(
            *(trap for trap in tracked if trap.status != "archived"),
            *(() if fresh is None else (fresh,)),
        ),
        archived=(*state.archived, *gone)[-cfg.history_max :],
    )


def _feed(state: TrapState, bars: Sequence[BarAgg], ctx: TrapCtx, cfg: TrapRules) -> _Feed:
    lookup = build_lookup(ctx.oi, state.venue, cfg.oi_tolerance_min)
    return _Feed(
        bars=bars,
        opens=open_times(bars),
        deltas=tuple(lookup.delta(bar) for bar in bars),
        spot=ctx.spot_bars,
        spot_opens=open_times(ctx.spot_bars),
        bar_ms=TIMEFRAME_MS[cfg.timeframe],
    )


def step(
    state: TrapState, bars: Sequence[BarAgg], ctx: TrapCtx, rules: StructureRules
) -> tuple[TrapState, tuple[Trap, ...]]:
    """处理新收盘的 4H K 线，返回新状态与跟踪期内的套单。

    Args:
        state: 上一状态（不被修改）。
        bars: **该场所**永续 4H 全部可用的已收盘聚合条，升序；只处理
            `open_ms > state.cursor_ms` 的条，更早的条用来算 OI 增量样本与成交量基线。
        ctx: 该场所的 OI 快照与现货聚合条。
        rules: 结构规则（`rules.traps`，以及买卖量覆盖下限 `rules.bars.min_coverage`）。

    Returns:
        `(新状态, state.open 里的全部套单)`，按 `entry_ms` 升序（不含已归档的）。

    Raises:
        ValueError: K 线的周期 / 场所 / 市场不符或未升序，OI 快照混入别的场所或未升序。
    """
    cfg = rules.traps
    check_series(bars, cfg.timeframe, venue=state.venue, market="perp")
    check_series(ctx.spot_bars, cfg.timeframe, venue=cfg.spot_venue, market="spot")
    todo = pending_bars(bars, state.cursor_ms)
    if not todo:
        return state, state.open
    feed = _feed(state, bars, ctx, cfg)
    first = len(bars) - len(todo)
    before = state
    for offset in range(len(todo)):
        state = _advance(state, feed, first + offset, cfg, rules.bars.min_coverage)
    known = {trap.key for trap in before.open}
    _log.debug(
        "traps_step",
        venue=state.venue,
        new_bars=len(todo),
        cursor_ms=state.cursor_ms,
        bars_without_oi=sum(1 for d in feed.deltas[first:] if d is None),
        bars_without_flow=sum(1 for b in todo if b.net_base is None),
        new_keys=[trap.key for trap in state.open if trap.key not in known],
        open=len(state.open),
        archived=len(state.archived),
    )
    return state, state.open


def rebuild(
    venue: Venue, bars: Sequence[BarAgg], ctx: TrapCtx, rules: StructureRules
) -> tuple[TrapState, tuple[Trap, ...]]:
    """从零重建：`step(init_state(venue), bars, ctx, rules)`。"""
    return step(init_state(venue), bars, ctx, rules)
