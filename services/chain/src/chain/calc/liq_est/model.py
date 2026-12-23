"""清算估算模型的逐桶推进（规格 7.2）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Final

from chain.calc.liq_est._chart import Chart, build_chart
from chain.calc.liq_est._engine import STEP_MS, Engine, Sweep, group_by_time
from chain.calc.liq_est.types import Bucket5m, LiqEstState, SweptLot, SweptPart
from chain.rules import LiqEstRules
from common.logging import get_logger
from contract import LIQ_PROFILES, CexVenue, LiqProfileId, PositionSide

__all__ = ["initial_liq_est_state", "step_liq_est"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_SIDES: Final[tuple[PositionSide, ...]] = ("long", "short")


def initial_liq_est_state(rules: LiqEstRules) -> LiqEstState:
    """空状态，`cursor_ms = 0`。"""
    return LiqEstState(rule_version=rules.rule_version, cursor_ms=0, swept=())


def step_liq_est(
    state: LiqEstState,
    buckets: Sequence[Bucket5m],
    mmr: Mapping[CexVenue, float],
    rules: LiqEstRules,
) -> LiqEstState:
    """按时间顺序处理 5 分钟桶；早于 `state.cursor_ms` 的跳过，所以可以安全地重复投喂。

    每个桶依次：触价移除（记入 `swept`）→ 时间衰减 → 噪声门槛 → 开仓或平仓。两档参数各算各的。
    平仓的分母是**该所全部 OI 存量**（桶初 OI），不是已跟踪 lot 之和。桶初 OI 不为正时跳过开平仓。
    只用到该桶为止的数据：截断回放满足前缀性质（验收项）。

    Args:
        buckets: 各场所混在一起，按 `(open_ms, venue)` 升序；**同一时刻的各场所必须一次给齐**
            （下次调用时游标已经越过这个时刻）。
        mmr: 每个出现的场所都必须有值。

    Raises:
        ValueError: 顺序不对，或某场所缺 mmr。
    """
    _check(buckets, mmr)
    fresh = [bucket for bucket in buckets if bucket.open_ms >= state.cursor_ms]
    if not fresh:
        return state
    engine = Engine(rules, cursor_ms=state.cursor_ms)
    engine.restore(state.books, state.tracks)
    # 移除记录只留近 `window_h` 小时：注定会被清掉的桶不必费时算当时的强度图。
    keep_after_ms = fresh[-1].open_ms + STEP_MS - rules.swept.window_h * _HOUR_MS
    swept = [lot for lot in state.swept if lot.ts_ms > keep_after_ms]
    for open_ms, group in group_by_time(fresh):
        close_ms = open_ms + STEP_MS
        charts = _charts_before(engine, group, rules) if close_ms > keep_after_ms else {}
        removed = engine.advance(open_ms, group, mmr)
        if charts:
            swept.extend(_swept_lots(close_ms, removed, charts, rules))
    books, tracks = engine.freeze()
    _log.debug(
        "liq_est_stepped", from_ms=state.cursor_ms, to_ms=engine.cursor_ms, buckets=len(fresh),
        books=len(books), cells=sum(len(book.cells) for book in books), swept=len(swept),
        capped=engine.capped(),
    )  # fmt: skip
    return LiqEstState(
        rule_version=state.rule_version, cursor_ms=engine.cursor_ms, swept=tuple(swept),
        books=books, tracks=tracks,
    )  # fmt: skip


def _check(buckets: Sequence[Bucket5m], mmr: Mapping[CexVenue, float]) -> None:
    keys = [(bucket.open_ms, bucket.venue) for bucket in buckets]
    if any(later <= earlier for earlier, later in pairwise(keys)):
        raise ValueError("buckets 必须按 (open_ms, venue) 严格升序")
    missing = sorted({bucket.venue for bucket in buckets} - set(mmr))
    if missing:
        raise ValueError(f"缺少维持保证金率: {missing}")


def _charts_before(
    engine: Engine, group: Sequence[Bucket5m], rules: LiqEstRules
) -> dict[LiqProfileId, Chart]:
    """这一组桶会扫掉哪些档，就先算出那些档**被移除之前**的强度图。"""
    price = sum(bucket.high + bucket.low for bucket in group) / (2 * len(group))
    charts: dict[LiqProfileId, Chart] = {}
    for profile in LIQ_PROFILES:
        if not engine.is_touched(profile, group):
            continue
        raw: dict[PositionSide, dict[int, float]] = {"long": {}, "short": {}}
        for pool in engine.pools[profile].values():
            for side in _SIDES:
                for weight, book in zip(pool.weights, pool.books[side], strict=True):
                    for index, usd in book.by_bin().items():
                        raw[side][index] = raw[side].get(index, 0.0) + weight * usd
        charts[profile] = build_chart(raw, price, rules)
    return charts


def _swept_lots(
    close_ms: int,
    removed: Sequence[Sweep],
    charts: Mapping[LiqProfileId, Chart],
    rules: LiqEstRules,
) -> list[SweptLot]:
    """把同桶、同档、同侧、同价位的移除合成一条（各所合计），附上当时的强度。"""
    weights = {
        (profile, tier.lev): tier.w
        for profile in charts
        for tier in rules.profiles[profile].leverage
    }
    grouped: dict[tuple[LiqProfileId, PositionSide, int], list[Sweep]] = {}
    for item in removed:
        grouped.setdefault((item.profile, item.side, item.index), []).append(item)
    lots: list[SweptLot] = []
    for profile, side, index in sorted(grouped):
        items = grouped[(profile, side, index)]
        model_usd = sum(weights[(profile, item.lev)] * item.usd for item in items)
        if model_usd <= 0:
            continue
        chart = charts[profile]
        value = chart.curve(side).at(index)
        strength = chart.curve(side).strength(value)
        parts = tuple(SweptPart(item.venue, item.lev, item.usd) for item in items)
        lots.append(
            SweptLot(
                ts_ms=close_ms,
                px=index * rules.bands.model_bin_usd,
                side=side,
                profile=profile,
                model_usd=model_usd,
                rel=chart.rel(value),
                strength=strength,
                parts=parts if strength is not None else (),
            )
        )
    return lots
