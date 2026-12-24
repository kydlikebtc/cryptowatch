"""把 P2 一步的输出抽成 `p2.*` 序列（规格 3.4）：纯函数，线上的 `structure_feed` 与长回放共用。

每个整点取一格，`ts_ms = avail_ms = 整点 H`。计算器的状态只随 K 线收盘变化，所以 H 之后几分钟内
任何一步的箱体、破位、拐点、背离、套单都等于 H 那一刻的；随现价或当前时刻变的几项
（箱内位置、箱龄、黄金窗口、距边沿的距离）在这里一律按 **H 时刻的价格与时刻重算**，不取块里的值。

唯一的例外是 `p2.booster.O_dvol_pct`：它用的是这一步当时最新的 DVOL 点，可能比 H 晚一两分钟。

取不到的序列不写，绝不写 0 冒充：0 只用于「确实没有」（无箱体、没有未过期的背离、没有被套的持仓）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

from contract import BoosterId, Breakout, RangeInfo, WaveInfo
from market.calc._levels import breakout_levels
from market.domain import MarketKind, Venue
from market.domain_p2 import Divergence, Trap
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import Frame
from market.runtime.p2.step import StepOutput
from quant.factors.metrics import BREAKOUT_NONE
from quant.series import HOUR_MS, MINUTE_MS, Point

__all__ = [
    "BOOSTER_IDS_FED",
    "GridInputs",
    "SeriesKey",
    "booster_series",
    "fed_series",
    "frame_inputs",
    "structure_points",
]

type SeriesKey = tuple[Venue, MarketKind]

BOOSTER_IDS_FED: Final[tuple[BoosterId, ...]] = (
    "F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "O_dvol_pct", "V_mkt24h",
)  # fmt: skip
"""写成序列的助推因子；`E_btc_qqq` 由 P4 自己的因子算，不在这里。"""
_NO_PHASE: Final = "none"
_PCT: Final = 100.0


@dataclass(frozen=True, slots=True)
class GridInputs:
    """整点 H 上、步进输出之外还需要的量。

    Attributes:
        price: 主序列在 H 收盘的价格；取不到为 None。
        oi_base: 套单各所在 H 的 OI（不晚于 H 的最近一次快照，在容差内）；缺的场所不放进来。
        lagging: 最后一小时还没入库的序列。助推因子允许输入落后一根 1H，但那样算出来的是上一格的值，
            依赖这些序列的因子这一格不写。
    """

    price: float | None
    oi_base: Mapping[Venue, float] = field(default_factory=lambda: MappingProxyType({}))
    lagging: frozenset[SeriesKey] = frozenset()


def booster_series(booster_id: BoosterId, rules: StructureRules) -> frozenset[SeriesKey]:
    """一个助推因子用到的 1H 序列；只用 DVOL 的为空集。"""
    primary: SeriesKey = (rules.primary.venue, rules.primary.market)
    match booster_id:
        case "F_zperp_24h" | "F_zperp_7d":
            return frozenset({primary})
        case "F_spot_perp24":
            return frozenset({primary, (rules.primary.venue, "spot")})
        case "V_mkt24h":
            return frozenset((venue, "perp") for venue in rules.wave.boosters.volume_venues)
        case _:
            return frozenset()


def fed_series(rules: StructureRules) -> tuple[SeriesKey, ...]:
    """写这些序列要用到的全部 1m 序列：主序列在前，其余按名字排。"""
    primary: SeriesKey = (rules.primary.venue, rules.primary.market)
    used = {key for booster in BOOSTER_IDS_FED for key in booster_series(booster, rules)}
    return (primary, *sorted(used - {primary}))


def frame_inputs(frame: Frame, rules: StructureRules, series: Iterable[SeriesKey]) -> GridInputs:
    """从整点那一步的输入视图里取 `GridInputs`（长回放与停机补格用），口径同线上的读取器。

    Args:
        frame: `now_ms` 恰为整点的一帧。
        series: `fed_series(rules)`，由调用方算好一次。
    """
    lagging = frozenset(
        (venue, market)
        for venue, market in series
        if not (bars := frame.bars(venue, market, "1h")) or bars[-1].close_ms != frame.now_ms
    )
    tolerance_ms = round(rules.traps.oi_tolerance_min * MINUTE_MS)
    oi: dict[Venue, float] = {}
    for venue in rules.traps.venues:
        snaps = frame.oi(venue)
        if snaps and frame.now_ms - snaps[-1].ts_ms <= tolerance_ms:
            oi[venue] = snaps[-1].oi_base
    return GridInputs(frame.price, oi, lagging)


def _boosters(wave: WaveInfo, grid: GridInputs, rules: StructureRules) -> dict[str, float]:
    return {
        f"p2.booster.{booster.id}": booster.value
        for booster in wave.boosters
        if booster.id in BOOSTER_IDS_FED
        and booster.value is not None
        and not booster_series(booster.id, rules) & grid.lagging
    }


def _box(info: RangeInfo, grid_ms: int, price: float | None) -> dict[str, float]:
    """箱体三项；无箱体只写 `in_range = 0`。"""
    if not info.in_range or info.high is None or info.low is None or info.start_ms is None:
        return {"p2.range4h.in_range": 0.0}
    out = {"p2.range4h.in_range": 1.0}
    if price is not None:
        out["p2.range4h.pos_pct"] = (price - info.low) / (info.high - info.low) * _PCT
    median_h = info.duration_stats.median_h
    if median_h:
        out["p2.range4h.age_rel"] = (grid_ms - info.start_ms) / HOUR_MS / median_h
    return out


def _levels(info: RangeInfo, wave: WaveInfo, rules: StructureRules) -> tuple[float, ...]:
    """当前有意义的价位：箱体上下沿、破位确认位、TP1 / TP2。

    有箱体时两个方向都算（往哪边走还不知道）；在破位后流程里只算那个方向的；都不是则为空。
    """
    if info.in_range and info.high is not None and info.low is not None:
        up = breakout_levels(info.high, info.low, 1, rules.breakout)
        down = breakout_levels(info.high, info.low, -1, rules.breakout)
        return (info.high, info.low, up.brk_px, up.tp1, up.tp2, down.brk_px, down.tp1, down.tp2)
    brk = info.breakout
    if brk is None:
        return ()
    edges = () if wave.range is None else (wave.range.hi, wave.range.lo)
    return (*edges, brk.brk_px, brk.tp1, brk.tp2)


def _breakout_state(brk: Breakout | None, grid_ms: int, rules: StructureRules) -> str:
    """`none` 或 `方向.量能档.窗口.结局`（取值见 `BREAKOUT_STATES`）。"""
    if brk is None:
        return BREAKOUT_NONE
    age_h = (grid_ms - brk.brk_ms) / HOUR_MS
    golden = rules.breakout.golden_from_h <= age_h <= rules.breakout.golden_to_h
    return ".".join(
        (
            "up" if brk.dir == 1 else "down",
            brk.vol_tag or "na",
            "golden" if golden else "normal",
            "failed" if brk.failed else "active",
        )
    )


def _mid_leg(step: StepOutput) -> float | None:
    """中级未确认极值的回撤进度，候选低点为正、高点为负；没有候选为 None。"""
    levels = () if step.pivots is None else step.pivots.levels
    pending = next((level.pending for level in levels if level.level == "mid"), None)
    if pending is None:
        return None
    progress = min(1.0, pending.retrace_atr / pending.need_atr)
    return progress if pending.kind == "low" else -progress


def _atr_4h(step: StepOutput) -> float | None:
    """4H ATR14：小级拐点跑在 4H 上，它的波动单位就是。"""
    levels = () if step.pivots is None else step.pivots.levels
    return next((level.unit_usd for level in levels if level.level == "small"), None)


def _active_dir(divergences: Iterable[Divergence], grid_ms: int) -> float:
    """最近一个未过期背离的方向；没有为 0。改判为 expired 的、过了改判期限的都不算。"""
    active = [
        d for d in divergences
        if d.verdict != "expired" and d.detected_ms <= grid_ms < d.expires_ms
    ]  # fmt: skip
    return float(max(active, key=lambda d: d.detected_ms).dir) if active else 0.0


def _net_share(
    traps: Iterable[Trap], oi_base: Mapping[Venue, float], rules: StructureRules
) -> float | None:
    """（被套空单 − 被套多单）÷ 当前 OI，缺任一所 OI 为 None。

    规格说的是名义额之比；分子分母同乘现价，按标的币数量算结果相同。
    """
    venues = rules.traps.venues
    total = sum(oi_base[venue] for venue in venues) if set(venues) <= set(oi_base) else 0.0
    if total <= 0:
        return None
    signed = (
        trap.oi_delta_base * (1 if trap.side == "short" else -1)
        for trap in traps
        if trap.status == "trapped"
    )
    return sum(signed) / total


def _structure(
    step: StepOutput, grid_ms: int, grid: GridInputs, rules: StructureRules
) -> tuple[dict[str, float], dict[str, str]]:
    info, wave = step.range_4h, step.wave
    if info is None or wave is None:
        return {}, {}
    numbers = {**_boosters(wave, grid, rules), **_box(info, grid_ms, grid.price)}
    levels, atr = _levels(info, wave, rules), _atr_4h(step)
    if levels and atr and grid.price is not None:
        nearest = min(abs(grid.price - level) for level in levels)
        numbers["p2.range4h.edge_dist_atr"] = nearest / atr
    texts = {
        "p2.breakout4h.state": _breakout_state(info.breakout, grid_ms, rules),
        "p2.wave.phase": wave.wave.phase_code or _NO_PHASE,
    }
    return numbers, texts


def structure_points(
    step: StepOutput, grid_ms: int, grid: GridInputs, rules: StructureRules
) -> dict[str, tuple[Point, ...]]:
    """整点 `grid_ms` 上能给出的全部 `p2.*` 序列，每条恰一个点。

    Args:
        step: 已处理完「收盘在 `grid_ms`」那些 K 线的一步输出；某一部分失败时对应序列不出现。
        grid_ms: 整点。
        grid: 该时刻的价格、OI 与落后的序列。

    Raises:
        ValueError: `grid_ms` 不是整点，或 `step` 早于它。
    """
    if grid_ms % HOUR_MS or step.now_ms < grid_ms:
        raise ValueError(f"需要不早于整点的一步: grid_ms={grid_ms} step={step.now_ms}")
    numbers, texts = _structure(step, grid_ms, grid, rules)
    leg = _mid_leg(step)
    if leg is not None:
        numbers["p2.pivot.mid.leg"] = leg
    if step.divergences is not None:
        numbers["p2.div.active_dir"] = _active_dir(step.divergences, grid_ms)
    if step.traps is not None:
        share = _net_share(step.traps, grid.oi_base, rules)
        if share is not None:
            numbers["p2.trap.net_share"] = share
    return {
        **{name: (Point(grid_ms, grid_ms, value, None),) for name, value in numbers.items()},
        **{name: (Point(grid_ms, grid_ms, None, text),) for name, text in texts.items()},
    }
