"""把一步的计算器输出拼成哨兵规则读的 `Snapshot`，以及给箱体补上箱内成交量分布。"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from common.logging import get_logger
from contract import DerivativesBlock, MarketBlock, OptionsBlock, RangeInfo, RangeTimeframe
from market.domain import SourceHealth
from market.domain_p2 import BarAgg, ExpiryStat, LiqBucket
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.frames import DAY_MS, SPOT, Frame
from market.runtime.p2.step import StepOutput
from market.sentinel.macro_facts import MacroFacts
from market.sentinel.types import (
    SERIES_PERP_1H,
    SERIES_PERP_4H,
    SERIES_PERP_15M,
    SERIES_SPOT_4H,
    DataKind,
    EngineCfg,
    Snapshot,
)

__all__ = ["NO_EXTRAS", "Extras", "build_snapshot", "carry_live", "profiled", "snapshot_days"]

_log = get_logger(__name__)
_DAYS_SUFFIX = "_days"
_DAYS_MARGIN = 2.0
_EXTRA_KINDS: frozenset[DataKind] = frozenset({"liq", "basis", "options", "health", "macro"})


@dataclass(frozen=True, slots=True)
class Extras:
    """`Snapshot` 里不由 P2 计算器产出的部分：线上来自 P1 的块与库；历史回放按时刻从库里取其中的
    基差、强平与期权痛点（见 `history_extras`）；重建与补算里没有。

    Attributes:
        health_since_ms: 数据源中断最早从哪一刻算起，见 `Snapshot`；没有这个下限为 None。
        macro: 经济日历与刚公布时刻的行情；没有日历为 None。
        kinds: 这些部分实际具备的数据种类（liq / basis / options / health / macro 的子集）。
    """

    market: MarketBlock | None = None
    derivatives: DerivativesBlock | None = None
    options: OptionsBlock | None = None
    liq: tuple[LiqBucket, ...] = ()
    expiry_stats_prev: tuple[ExpiryStat, ...] = ()
    health: tuple[SourceHealth, ...] = ()
    health_since_ms: int | None = None
    macro: MacroFacts | None = None
    kinds: frozenset[DataKind] = frozenset()


NO_EXTRAS = Extras()


def carry_live(walked: Snapshot | None, live: Snapshot | None) -> Snapshot | None:
    """换上重建 / 补算的状态时，下一轮该拿来当「上一轮」的快照。

    结构部分用走过来的那份；`Extras` 那些部分它走不出来，用线上最近一轮的——留空的话，靠对比前后
    两轮的规则会少比一轮（该报的没报），或把一直中断着的数据源当成刚中断的再报一次。时刻也跟着
    线上那份：健康是按它判断「当时算不算中断」的。
    """
    if walked is None or live is None:
        return walked
    return replace(
        walked,
        ts_ms=live.ts_ms,
        price=live.price,
        available=walked.available | (live.available & _EXTRA_KINDS),
        market=live.market,
        derivatives=live.derivatives,
        options=live.options,
        liq=live.liq,
        expiry_stats_prev=live.expiry_stats_prev,
        health=live.health,
        health_since_ms=live.health_since_ms,
        macro=live.macro,
    )


def snapshot_days(cfg: EngineCfg) -> float:
    """`Snapshot.bars` 要带多少天：规则里最长的基线天数（`*_days` 参数）再加两天余量。"""
    longest = max(
        (
            value
            for rule in cfg.rules.values()
            for name, value in rule.params.items()
            if name.endswith(_DAYS_SUFFIX)
        ),
        default=0.0,
    )
    return longest + _DAYS_MARGIN


def _with_profile(
    calcs: Calcs, rules: StructureRules, frame: Frame, info: RangeInfo, timeframe: RangeTimeframe
) -> RangeInfo:
    if not info.in_range or info.start_ms is None or frame.price is None:
        return info
    bars = frame.profile_bars(info.start_ms)
    bin_usd = rules.range.timeframes[timeframe].profile_bin_usd
    levels = calcs.vp_levels(bars, bin_usd, rules.range.value_area_pct, frame.price)
    _log.debug(
        "p2_profile_built",
        timeframe=timeframe,
        start_ms=info.start_ms,
        bars_1m=len(bars),
        found=levels is not None,
    )
    return calcs.attach_profile(info, levels, frame.price)


def profiled(
    calcs: Calcs, rules: StructureRules, frame: Frame, out: StepOutput, *, isolate: bool
) -> StepOutput:
    """给两个周期的箱体补上 `poc / vah / val`。

    `isolate=True` 时算分布抛异常只记日志、原样返回 `out`（箱体照常发布，只是没有三线）。
    """
    if out.range_4h is None or out.range_1h is None:
        return out
    try:
        return replace(
            out,
            range_4h=_with_profile(calcs, rules, frame, out.range_4h, "4h"),
            range_1h=_with_profile(calcs, rules, frame, out.range_1h, "1h"),
        )
    except Exception as exc:
        if not isolate:
            raise
        _log.exception("p2_profile_failed", now_ms=frame.now_ms, error=type(exc).__name__)
        return out


def _recent(bars: Sequence[BarAgg], since_ms: int) -> tuple[BarAgg, ...]:
    return tuple(bars[bisect_left(bars, since_ms, key=lambda bar: bar.open_ms) :])


def _kinds(snapshot: Snapshot, out: StepOutput, prev: Snapshot | None) -> frozenset[DataKind]:
    kinds: set[DataKind] = set()
    if snapshot.range_block is not None:
        kinds.add("structure")
    if out.traps is not None or (prev is not None and "traps" in prev.available):
        kinds.add("traps")
    perp = (SERIES_PERP_15M, SERIES_PERP_1H, SERIES_PERP_4H)
    if all(snapshot.bars[name] for name in perp):
        kinds.add("bars")
    if snapshot.bars[SERIES_PERP_4H] and snapshot.bars[SERIES_SPOT_4H]:
        kinds.add("spot_flow")
    return frozenset(kinds)


def build_snapshot(
    symbol: str,
    rules: StructureRules,
    frame: Frame,
    out: StepOutput,
    extras: Extras,
    prev: Snapshot | None,
    bars_days: float,
) -> Snapshot:
    """本步的快照。

    某一部分本步没算出来（`out` 里为 None）时沿用上一轮快照里的值：规则靠对比前后两轮找变化，
    拿空值顶替会在恢复的那一轮把「一直都在的东西」误判成新出现的。
    箱体用的是**未补成交量分布**的视图（线上与回放一致；分布只进上下文行与发布的块）。
    """
    primary, since_ms = rules.primary, frame.now_ms - round(bars_days * DAY_MS)
    bars = {
        SERIES_PERP_15M: _recent(frame.bars(primary.venue, primary.market, "15m"), since_ms),
        SERIES_PERP_1H: _recent(frame.bars(primary.venue, primary.market, "1h"), since_ms),
        SERIES_PERP_4H: _recent(frame.bars(primary.venue, primary.market, "4h"), since_ms),
        SERIES_SPOT_4H: _recent(frame.bars(primary.venue, SPOT, "4h"), since_ms),
    }
    carried = prev if prev is not None else Snapshot(frame.now_ms, symbol, None, frozenset())
    range_block = out.range_block(rules.rule_version)
    snapshot = Snapshot(
        ts_ms=frame.now_ms,
        symbol=symbol,
        price=frame.price,
        available=frozenset(),
        market=extras.market,
        derivatives=extras.derivatives,
        options=extras.options,
        range_block=range_block if range_block is not None else carried.range_block,
        pivots=out.pivots if out.pivots is not None else carried.pivots,
        divergences=out.divergences if out.divergences is not None else carried.divergences,
        traps=out.traps if out.traps is not None else carried.traps,
        bars=MappingProxyType(bars),
        liq=extras.liq,
        expiry_stats_prev=extras.expiry_stats_prev,
        health=extras.health,
        health_since_ms=extras.health_since_ms,
        ended_breakouts=out.ended_breakouts,  # 只含本步的，不沿用上一轮
        macro=extras.macro,
    )
    return replace(snapshot, available=_kinds(snapshot, out, prev) | extras.kinds)
