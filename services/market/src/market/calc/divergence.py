"""CVD 背离（P2 规格 3.5，自定基线，1H）。签名在地基阶段定稿，实现方只填函数体。

纯函数、只用已收盘 K 线。永续 CVD = 主场所永续各根 `net_base` 的累计。
- 出现：某根 K 线的最高价创 `lookback` 根内新高，而它收盘时的 CVD 低于窗口内前一个价格高点那根
  收盘时的 CVD → 看跌背离；新低且 CVD 更高 → 看涨背离。窗口内任何一根缺买卖量则不判。
  出现时 `vol_rel`（该根成交量 ÷ 30 日同周期均量）< `tentative_vol` → `tentative`，否则 `pending`
  （基线不足时 `vol_rel` 为 None，按 `tentative`）。
- 改判：之后 `confirm_bars` 根内出现 `vol_rel ≥ confirm_vol` 的顺向 K 线（看跌 = 收阴，看涨 = 收阳）
  → `confirmed`；到期仍没有 → `expired`。改判后移入 `closed`，保留 `keep_h` 小时。

实现细节：
- 回看窗口 = 该根之前紧邻的 `lookback` 根，且必须在时间上连续（中间缺条等同于缺买卖量：跨缺口的
  CVD 不可比），不足 `lookback` 根也不判。
- 「前一个价格高点」取窗口内最高价最高的那根，持平取更近的；创新高 / 新低、CVD 更低 / 更高都是
  严格比较。两根收盘时 CVD 之差 = 两根之间各根 `net_base` 之和，不依赖状态里 CVD 的起点。
- 改判只看出现之后的 K 线：收盘时刻不晚于 `expires_ms` 的顺向放量条 → `confirmed`；
  收盘时刻到达或越过 `expires_ms` 仍没有 → `expired`（中间缺条时由到期后的第一根触发，
  `verdict_ms` 取那根的收盘时刻）。十字星（收盘 = 开盘）不算顺向。
- 保留：`closed` 里的背离在 `K 线收盘时刻 − verdict_ms > keep_h` 小时后移除。
- 口径开关 `min_gap_bars`：两个极值相隔（开盘时刻之差 ÷ 周期）不到这么多根就不判，刚好等于算够；
  默认 1，即紧挨着的两根也算（现状）。太近时直接放弃这一根，**不**退回去找更早、更低的高点来凑：
  那样比的就不是「前一个价格高点」了。所以调大它只会去掉一部分背离，不会多出新的。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from common.logging import get_logger
from market.calc._bars import pending_bars
from market.calc._barwin import HOUR_MS, check_series, open_times, vol_rel
from market.calc.states import NO_CURSOR, DivergenceState
from market.domain_p2 import (
    TIMEFRAME_MS,
    BarAgg,
    Divergence,
    DivergenceKind,
    DivergenceVerdict,
)
from market.rules.structure_model import DivergenceRules, StructureRules

__all__ = ["init_state", "rebuild", "step"]

_log = get_logger(__name__)
_KINDS: Final[tuple[DivergenceKind, ...]] = ("bearish", "bullish")


def init_state(rules: StructureRules) -> DivergenceState:
    """空状态：周期取 `rules.divergence.timeframe`、`cursor_ms = NO_CURSOR`、CVD 从 0 起算。"""
    return DivergenceState(rules.divergence.timeframe, NO_CURSOR)


def _window(bars: Sequence[BarAgg], index: int, cfg: DivergenceRules) -> Sequence[BarAgg] | None:
    """`bars[index]` 之前紧邻的 `lookback` 根；不足、不连续或有缺买卖量的条时为 None。"""
    bar = bars[index]
    if index < cfg.lookback or bar.net_base is None:
        return None
    win = bars[index - cfg.lookback : index]
    if win[0].open_ms != bar.open_ms - cfg.lookback * TIMEFRAME_MS[cfg.timeframe]:
        return None
    if any(b.net_base is None for b in win):
        return None
    return win


def _reference(kind: DivergenceKind, win: Sequence[BarAgg]) -> BarAgg:
    """窗口内的前一个价格高点（低点）所在的那根；持平取更近的。"""
    if kind == "bearish":
        return max(win, key=lambda b: (b.high, b.open_ms))
    return min(win, key=lambda b: (b.low, -b.open_ms))


def _too_close(ref: BarAgg, bar: BarAgg, cfg: DivergenceRules) -> bool:
    """两个极值相隔的根数是否不到 `min_gap_bars`（窗口已保证连续，所以按时间差数根数）。"""
    return bar.open_ms - ref.open_ms < cfg.min_gap_bars * TIMEFRAME_MS[cfg.timeframe]


def _found(
    kind: DivergenceKind, win: Sequence[BarAgg], bar: BarAgg, cvd: float
) -> tuple[BarAgg, float] | None:
    """这根是否与窗口内的前高（前低）构成背离；是则返回 `(前一个极值那根, 它收盘时的 CVD)`。"""
    ref = _reference(kind, win)
    new_extreme = bar.high > ref.high if kind == "bearish" else bar.low < ref.low
    if not new_extreme:
        return None
    since = sum((b.net_base or 0.0) for b in win if b.open_ms > ref.open_ms) + (bar.net_base or 0.0)
    diverged = since < 0 if kind == "bearish" else since > 0
    return (ref, cvd - since) if diverged else None


def _detect(
    bars: Sequence[BarAgg], index: int, cvd: float, rel: float | None, cfg: DivergenceRules
) -> tuple[Divergence, ...]:
    """`bars[index]` 这根上新出现的背离（两个方向各至多一个）；`cvd` 是它收盘时的累计 CVD。"""
    win = _window(bars, index, cfg)
    if win is None:
        return ()
    bar = bars[index]
    out: list[Divergence] = []
    for kind in _KINDS:
        hit = _found(kind, win, bar, cvd)
        if hit is None:
            continue
        ref, ref_cvd = hit
        if _too_close(ref, bar, cfg):
            _log.debug("divergence_too_close", kind=kind, first_ms=ref.open_ms,
                       second_ms=bar.open_ms, min_gap_bars=cfg.min_gap_bars)  # fmt: skip
            continue
        verdict: DivergenceVerdict = (
            "tentative" if rel is None or rel < cfg.tentative_vol else "pending"
        )
        div = Divergence(
            key=f"{kind}:{bar.open_ms}",
            kind=kind,
            dir=-1 if kind == "bearish" else 1,
            first_ms=ref.open_ms,
            first_px=ref.high if kind == "bearish" else ref.low,
            first_cvd=ref_cvd,
            second_ms=bar.open_ms,
            second_px=bar.high if kind == "bearish" else bar.low,
            second_cvd=cvd,
            detected_ms=bar.close_ms,
            vol_rel=rel,
            verdict=verdict,
            verdict_ms=bar.close_ms,
            expires_ms=bar.close_ms + cfg.confirm_bars * TIMEFRAME_MS[cfg.timeframe],
        )
        _log.info("divergence_detected", key=div.key, first_ms=div.first_ms, first_px=div.first_px,
                  first_cvd=div.first_cvd, second_px=div.second_px, second_cvd=div.second_cvd,
                  vol_rel=rel, tentative_vol=cfg.tentative_vol, verdict=verdict)  # fmt: skip
        out.append(div)
    return tuple(out)


def _judge(div: Divergence, bar: BarAgg, rel: float | None, cfg: DivergenceRules) -> Divergence:
    """用出现之后的一根 K 线改判；不够改判条件时原样返回。"""
    with_trend = bar.close < bar.open if div.dir == -1 else bar.close > bar.open
    loud = rel is not None and rel >= cfg.confirm_vol
    verdict: DivergenceVerdict
    if bar.close_ms <= div.expires_ms and with_trend and loud:
        verdict = "confirmed"
    elif bar.close_ms >= div.expires_ms:
        verdict = "expired"
    else:
        return div
    _log.info("divergence_judged", key=div.key, was=div.verdict, verdict=verdict,
              bar_ms=bar.open_ms, vol_rel=rel, confirm_vol=cfg.confirm_vol, with_trend=with_trend,
              expires_ms=div.expires_ms)  # fmt: skip
    return replace(div, verdict=verdict, verdict_ms=bar.close_ms)


def _advance(
    state: DivergenceState,
    bars: Sequence[BarAgg],
    opens: Sequence[int],
    index: int,
    cfg: DivergenceRules,
) -> DivergenceState:
    """处理 `bars[index]` 这一根；只读取它与它之前的条。"""
    bar = bars[index]
    cvd = state.cvd + (bar.net_base or 0.0)
    rel = vol_rel(bars, opens, bar, base_days=cfg.vol_base_days, min_bars=cfg.vol_min_bars)
    judged = tuple(_judge(div, bar, rel, cfg) for div in state.open)
    keep_ms = cfg.keep_h * HOUR_MS
    closed = (*state.closed, *(d for d in judged if d.verdict in ("confirmed", "expired")))
    return DivergenceState(
        timeframe=state.timeframe,
        cursor_ms=bar.open_ms,
        cvd=cvd,
        open=(
            *(d for d in judged if d.verdict in ("tentative", "pending")),
            *_detect(bars, index, cvd, rel, cfg),
        ),
        closed=tuple(d for d in closed if bar.close_ms - d.verdict_ms <= keep_ms),
    )


def step(
    state: DivergenceState, bars: Sequence[BarAgg], rules: StructureRules
) -> tuple[DivergenceState, tuple[Divergence, ...]]:
    """处理新收盘的 K 线，返回新状态与当前全部背离。

    Args:
        state: 上一状态（不被修改）。
        bars: 主场所永续该周期全部可用的已收盘聚合条（带买卖量），升序；只处理
            `open_ms > state.cursor_ms` 的条，更早的条用来回看 `lookback` 窗口与成交量基线。
        rules: 结构规则（`rules.divergence`）。

    Returns:
        `(新状态, open + closed 的全部背离)`，按 `detected_ms` 升序。同一根 K 线上同方向至多一个。

    Raises:
        ValueError: 状态的周期与规则不一致（应从零重建）、K 线周期不符或未升序。
    """
    cfg = rules.divergence
    if state.timeframe != cfg.timeframe:
        raise ValueError(
            f"背离状态与规则不一致（状态 {state.timeframe}，规则 {cfg.timeframe}），需从零重建"
        )
    check_series(bars, cfg.timeframe)
    todo = pending_bars(bars, state.cursor_ms)
    opens = open_times(bars)
    first = len(bars) - len(todo)
    before = state
    for offset in range(len(todo)):
        state = _advance(state, bars, opens, first + offset, cfg)
    found = tuple(sorted((*state.open, *state.closed), key=lambda d: (d.detected_ms, d.key)))
    if todo:
        known = {d.key for d in (*before.open, *before.closed)}
        _log.debug(
            "divergence_step",
            new_bars=len(todo),
            no_flow_bars=sum(1 for b in todo if b.net_base is None),
            cursor_ms=state.cursor_ms,
            cvd=state.cvd,
            new_keys=[d.key for d in found if d.key not in known],
            open=len(state.open),
            closed=len(state.closed),
        )
    return state, found


def rebuild(
    bars: Sequence[BarAgg], rules: StructureRules
) -> tuple[DivergenceState, tuple[Divergence, ...]]:
    """从零重建：`step(init_state(rules), bars, rules)`。"""
    return step(init_state(rules), bars, rules)
