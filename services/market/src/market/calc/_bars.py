"""K 线聚合与结构计算器共用的小工具（P2 规格第 2 节）。全部是纯函数：不碰时钟、网络、库，不改入参。

**聚合规则（1m → 15m / 1H / 4H / 1D / 1W）**

1. UTC 对齐：15m / 1H / 4H 对齐到自 UTC 零点起的整倍数，1D 为 UTC 自然日，1W 自周一 00:00 UTC 起。
2. 只产出**已收盘**的条：桶 `[start, start + 周期)` 仅当 `start + 周期 ≤ until_ms` 时才产出。
   `until_ms` 由调用方给出，线上与回放都用 `closed_until(bars, now_ms)`——取「当前时刻」与
   「数据水位（最后一根 1m 条的收盘时刻）」的较小者：最后几分钟的 1m 条还没入库时，那个桶不算收盘。
   因此截到任意时刻 T 的数据聚合出来的条，一定是全量数据聚合结果的前缀（无未来函数）。
3. 缺分钟的处理：
   - 桶内一根 1m 条都没有 → 不产出（序列里留缺口，**不补零、不前值填充**）；
   - 桶内现存条数 ÷ 周期分钟数 < `min_coverage`（规则 `bars.min_coverage`）→ 不产出；
     库里历史的第一根通常落在桶中间，那个残缺的首桶也按这条丢弃；
   - 达到覆盖度的桶：open 取第一根现存条的开盘价，close 取最后一根现存条的收盘价，high / low 取
     现存条的极值，成交量为现存条之和（**不按比例放大**），`minutes` 记下实际条数；
   - 主动买卖量：桶内只要有一根 1m 条缺买卖量，该桶的 `buy_base` / `sell_base` 就都是 None；
     其余分钟的净量与缺口的成交量另记在 `partial_flow`，给容得下小缺口的判断用（套单的方向）。
4. 输入必须是同一序列（场所 + 市场 + 标的）、按 `open_ms` 严格升序、`open_ms` 为整分钟；否则抛
   `ValueError`（这是调用方的编程错误，不是数据缺口）。

计算器拿到的序列因此可能有缺口：它们按顺序处理现存的条，不自行补条。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from market.calc.states import AtrState
from market.domain import Bar1m, BarHtf
from market.domain_p2 import TIMEFRAME_MS, BarAgg, PartialFlow, Timeframe

__all__ = [
    "MINUTE_MS",
    "aggregate_bars",
    "atr_init",
    "atr_step",
    "avg_volume",
    "bucket_start",
    "closed_until",
    "from_htf",
    "merge_history",
    "pending_bars",
]

MINUTE_MS: Final = 60_000
_DAY_MS: Final = 86_400_000
# 1970-01-01 是周四：第一个周一是 1970-01-05，即纪元后 4 天。
_WEEK_ANCHOR_MS: Final = 4 * _DAY_MS


def bucket_start(ts_ms: int, timeframe: Timeframe) -> int:
    """`ts_ms` 所在桶的开盘时刻（UTC 对齐，周线自周一 00:00 起）。"""
    length = TIMEFRAME_MS[timeframe]
    anchor = _WEEK_ANCHOR_MS if timeframe == "1w" else 0
    return (ts_ms - anchor) // length * length + anchor


def closed_until(bars: Sequence[Bar1m], now_ms: int) -> int:
    """聚合用的收盘判定时刻：`min(now_ms, 最后一根 1m 条的收盘时刻)`；`bars` 为空时为 0。

    Args:
        bars: 1m 条，升序。
        now_ms: 当前时刻（线上为本轮时刻，回放为步进时刻）。
    """
    if not bars:
        return 0
    return min(now_ms, bars[-1].open_ms + MINUTE_MS)


def _check_input(bars: Sequence[Bar1m], min_coverage: float) -> None:
    if not 0 < min_coverage <= 1:
        raise ValueError(f"min_coverage 必须在 (0, 1] 内: {min_coverage}")
    if not bars:
        return
    series = (bars[0].venue, bars[0].market, bars[0].symbol)
    prev_ms: int | None = None
    for bar in bars:
        if (bar.venue, bar.market, bar.symbol) != series:
            raise ValueError(f"1m 条必须属于同一序列: {series} 中混入 {bar.venue}/{bar.market}")
        if bar.open_ms % MINUTE_MS:
            raise ValueError(f"1m 条的 open_ms 必须是整分钟: {bar.open_ms}")
        if prev_ms is not None and bar.open_ms <= prev_ms:
            raise ValueError(f"1m 条必须按 open_ms 严格升序: {prev_ms} 之后是 {bar.open_ms}")
        prev_ms = bar.open_ms


def _partial_flow(chunk: Sequence[Bar1m]) -> PartialFlow | None:
    """缺了一部分买卖量的桶里已知的那部分；一分钟都没有时为 None。"""
    nets = [net for b in chunk if (net := b.net_base) is not None]
    if not nets:
        return None
    gap_vol = sum(b.vol_base for b in chunk if b.net_base is None)
    return PartialFlow(net_base=sum(nets), gap_vol_base=gap_vol, minutes=len(nets))


def _fold(chunk: Sequence[Bar1m], timeframe: Timeframe, start_ms: int) -> BarAgg:
    first, last = chunk[0], chunk[-1]
    has_flow = all(b.buy_base is not None and b.sell_base is not None for b in chunk)
    return BarAgg(
        venue=first.venue,
        market=first.market,
        symbol=first.symbol,
        timeframe=timeframe,
        open_ms=start_ms,
        open=first.open,
        high=max(b.high for b in chunk),
        low=min(b.low for b in chunk),
        close=last.close,
        vol_base=sum(b.vol_base for b in chunk),
        buy_base=sum(b.buy_base or 0.0 for b in chunk) if has_flow else None,
        sell_base=sum(b.sell_base or 0.0 for b in chunk) if has_flow else None,
        minutes=len(chunk),
        partial_flow=None if has_flow else _partial_flow(chunk),
    )


def aggregate_bars(
    bars: Sequence[Bar1m], timeframe: Timeframe, *, until_ms: int, min_coverage: float
) -> tuple[BarAgg, ...]:
    """把同一序列的 1m 条聚合成 `timeframe` 周期的已收盘条（规则见模块文档）。

    Args:
        bars: 同一场所 / 市场 / 标的的已收盘 1m 条，按 `open_ms` 严格升序，可以有缺口。
        timeframe: 目标周期。
        until_ms: 收盘判定时刻；只产出 `close_ms ≤ until_ms` 的条。用 `closed_until` 求。
        min_coverage: 桶内现存 1m 条数占比的下限，(0, 1]；低于它的桶不产出。

    Returns:
        已收盘的聚合条，按 `open_ms` 升序；可能有缺口（缺数据的桶直接不出现）。

    Raises:
        ValueError: 输入未排序 / 有重复 / 混了不同序列 / `open_ms` 不是整分钟，或
            `min_coverage` 不在 (0, 1] 内。
    """
    _check_input(bars, min_coverage)
    length = TIMEFRAME_MS[timeframe]
    need = min_coverage * (length // MINUTE_MS)
    out: list[BarAgg] = []
    chunk: list[Bar1m] = []
    chunk_start: int | None = None

    def flush() -> None:
        if chunk_start is None or chunk_start + length > until_ms or len(chunk) < need:
            return
        out.append(_fold(chunk, timeframe, chunk_start))

    for bar in bars:
        start = bucket_start(bar.open_ms, timeframe)
        if start != chunk_start:
            flush()
            chunk, chunk_start = [], start
        chunk.append(bar)
    flush()
    return tuple(out)


def from_htf(bars: Sequence[BarHtf]) -> tuple[BarAgg, ...]:
    """把场所的高周期 K 线（`KlinesHtfSource`）转成 `BarAgg`，用来补 1m 历史覆盖不到的日 / 周线。

    转出来的条没有买卖量（`buy_base` / `sell_base` 为 None），`minutes` 记为周期分钟数。

    Raises:
        ValueError: `bars` 里混了不同周期。
    """
    if not bars:
        return ()
    interval = bars[0].interval
    if any(b.interval != interval for b in bars):
        raise ValueError(f"高周期 K 线必须是同一周期: {sorted({b.interval for b in bars})}")
    minutes = TIMEFRAME_MS[interval] // MINUTE_MS
    return tuple(
        BarAgg(
            b.venue,
            b.market,
            b.symbol,
            interval,
            b.open_ms,
            b.open,
            b.high,
            b.low,
            b.close,
            b.vol_base,
            None,
            None,
            minutes,
        )
        for b in bars
    )


def merge_history(history: Sequence[BarAgg], aggregated: Sequence[BarAgg]) -> tuple[BarAgg, ...]:
    """把高周期接口补来的历史与 1m 聚合出来的条拼成一条序列，按 `open_ms` 升序。

    同一 `open_ms` 两边都有时以 `aggregated`（1m 聚合，带买卖量）为准。

    Raises:
        ValueError: 两边的周期不一致。
    """
    frames = {b.timeframe for b in history} | {b.timeframe for b in aggregated}
    if len(frames) > 1:
        raise ValueError(f"两段序列的周期必须一致: {sorted(frames)}")
    if not history:
        return tuple(aggregated)
    if not aggregated:
        return tuple(history)
    merged = {b.open_ms: b for b in history}
    merged.update({b.open_ms: b for b in aggregated})
    return tuple(merged[key] for key in sorted(merged))


def pending_bars(bars: Sequence[BarAgg], cursor_ms: int) -> tuple[BarAgg, ...]:
    """`open_ms > cursor_ms` 的条（计算器每次只处理这些）；`bars` 须升序。"""
    return tuple(b for b in bars if b.open_ms > cursor_ms)


def atr_init(period: int) -> AtrState:
    """一个空的增量 ATR 状态。

    Raises:
        ValueError: `period` 不是正数。
    """
    if period < 1:
        raise ValueError(f"period 必须为正整数: {period}")
    return AtrState(period=period)


def atr_step(state: AtrState, bar: BarAgg) -> AtrState:
    """喂入下一根已收盘 K 线，返回新状态（Wilder：前 `period` 个 TR 取均值，之后平滑）。

    逐根喂完一个序列后的 `value` 与 `kpi.wilder_atr(序列, period)` 相同；
    喂入不足 `period + 1` 根时 `value` 为 None。
    """
    if state.prev_close is None:
        return replace(state, prev_close=bar.close)
    prev = state.prev_close
    true_range = max(bar.high - bar.low, abs(bar.high - prev), abs(bar.low - prev))
    count = state.count + 1
    if count < state.period:
        return replace(state, count=count, prev_close=bar.close, tr_sum=state.tr_sum + true_range)
    if count == state.period:
        total = state.tr_sum + true_range
        return replace(state, count=count, prev_close=bar.close, tr_sum=total,
                       value=total / state.period)  # fmt: skip
    previous = state.value if state.value is not None else true_range
    value = (previous * (state.period - 1) + true_range) / state.period
    return replace(state, count=count, prev_close=bar.close, value=value)


def avg_volume(
    bars: Sequence[BarAgg], *, before_ms: int, window_ms: int, min_bars: int
) -> float | None:
    """同周期均量基线：`open_ms ∈ [before_ms − window_ms, before_ms)` 的条的平均成交量。

    只用 `before_ms` 之前开盘的条——把被评估那根 K 线自己的 `open_ms` 作为 `before_ms` 传入，
    就不会把它自己（或之后的条）算进基线。

    Args:
        bars: 同一周期的已收盘条，升序。
        before_ms: 窗口右端（不含）。
        window_ms: 窗口长度（规格为 30 天）。
        min_bars: 窗口内至少要有这么多根，否则返回 None（基线不足，不许用残缺窗口冒充）。

    Raises:
        ValueError: `min_bars` 不是正数。
    """
    if min_bars < 1:
        raise ValueError(f"min_bars 必须为正整数: {min_bars}")
    start_ms = before_ms - window_ms
    volumes = [b.vol_base for b in bars if start_ms <= b.open_ms < before_ms]
    if len(volumes) < min_bars:
        return None
    return sum(volumes) / len(volumes)
