"""`Frame`：某一时刻 P2 各计算器能看到的全部输入（只含该时刻之前已收盘 / 已采到的数据）。

线上与回放各有一个产生 `Frame` 的来源（`live.LiveFrames` / `history.History`），之后的计算完全相同。
这里另放两处来源共用的纯函数：要聚合哪些序列、DVOL 的日度抽样。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from market.domain import Bar1m, DvolPoint, MarketKind, OiSnap, Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.rules.structure_model import StructureRules

__all__ = [
    "DAY_MS",
    "MINUTE_MS",
    "PERP",
    "SPOT",
    "Frame",
    "SeriesKey",
    "daily_dvol",
    "oi_window_ms",
    "series_plan",
]

MINUTE_MS: Final = 60_000
DAY_MS: Final = 86_400_000
PERP: Final[MarketKind] = "perp"
SPOT: Final[MarketKind] = "spot"
_PRIMARY_TIMEFRAMES: Final[tuple[Timeframe, ...]] = ("15m", "1h", "4h", "1d", "1w")
_SPOT_TIMEFRAMES: Final[tuple[Timeframe, ...]] = ("1h", "4h")
_BOOSTER_TIMEFRAME: Final[Timeframe] = "1h"

SeriesKey = tuple[Venue, MarketKind]
"""一条 1m 序列：（场所，市场）。标的由调用方固定。"""


@dataclass(frozen=True, slots=True)
class Frame:
    """时刻 `now_ms` 的输入视图。取数都是惰性的：计算器用到哪条才切哪条。

    Attributes:
        now_ms: 这一步的时刻（线上为本轮时刻，回放为步进时刻）。
        price: 现价；线上取实时价，回放取最近一根已收盘 1m 条的收盘价；取不到为 None。
        bars: `(场所, 市场, 周期) -> 该周期全部可用的已收盘聚合条`，升序；没有为空。
        profile_bars: `start_ms -> 箱内成交量分布用的 1m 条`（规则 `range.profile_venues` 各所
            永续、`open_ms ≥ start_ms` 且已收盘）。
        oi: `场所 -> 该所近 traps.oi_base_days 天（加余量）的 OI 快照`，升序。
        dvol: 最新 DVOL 点；没有或过旧为 None。
        dvol_history: 近 `boosters.dvol_days` 天的日度 DVOL 点，升序。
    """

    now_ms: int
    price: float | None
    bars: Callable[[Venue, MarketKind, Timeframe], tuple[BarAgg, ...]]
    profile_bars: Callable[[int], tuple[Bar1m, ...]]
    oi: Callable[[Venue], tuple[OiSnap, ...]]
    dvol: DvolPoint | None
    dvol_history: tuple[DvolPoint, ...]


def series_plan(rules: StructureRules) -> Mapping[SeriesKey, tuple[Timeframe, ...]]:
    """P2 要聚合的全部序列及各自的周期（顺序稳定）。

    - 主序列（币安永续）：15m / 1h / 4h / 1d / 1w（箱体、拐点、背离、哨兵用）；
    - 主场所现货与套单强度用的现货：1h / 4h；
    - 助推因子合成成交量的各所永续：1h；套单各所永续：套单周期（4h）。
    """
    plan: dict[SeriesKey, list[Timeframe]] = {}

    def need(venue: Venue, market: MarketKind, timeframes: Sequence[Timeframe]) -> None:
        wanted = plan.setdefault((venue, market), [])
        wanted.extend(tf for tf in timeframes if tf not in wanted)

    need(rules.primary.venue, rules.primary.market, _PRIMARY_TIMEFRAMES)
    need(rules.primary.venue, SPOT, _SPOT_TIMEFRAMES)
    need(rules.traps.spot_venue, SPOT, (rules.traps.timeframe,))
    for venue in rules.wave.boosters.volume_venues:
        need(venue, PERP, (_BOOSTER_TIMEFRAME,))
    for venue in rules.traps.venues:
        need(venue, PERP, (rules.traps.timeframe,))
    for venue in rules.range.profile_venues:
        need(venue, PERP, ())
    return MappingProxyType({key: tuple(tfs) for key, tfs in plan.items()})


def oi_window_ms(rules: StructureRules) -> int:
    """套单计算器要的 OI 回看时长：`oi_base_days` 天再加一根 K 线的余量与取数容差。"""
    traps = rules.traps
    slack_ms = TIMEFRAME_MS[traps.timeframe] + int(traps.oi_tolerance_min * MINUTE_MS)
    return int(traps.oi_base_days * DAY_MS) + slack_ms


def daily_dvol(points: Sequence[DvolPoint], now_ms: int, days: float) -> tuple[DvolPoint, ...]:
    """把 DVOL 点抽成日度序列：每个**已结束**的 UTC 自然日取当天最后一个点，升序。

    库里混着两种点：历史回补的日度收盘值（时刻打在收盘那一刻，即次日 00:00），和每个期权周期
    采一次的日内点。一年分位按日度口径算，所以日内点只留每天最后一个；今天还没结束，不计入
    （最新值另由 `Frame.dvol` 给出）。

    Args:
        points: DVOL 点，升序。
        now_ms: 当前时刻；只用 `ts_ms ≤ 今天零点` 的点。
        days: 回看天数。
    """
    today = now_ms // DAY_MS
    first_day = today - int(days)
    last_of_day: dict[int, DvolPoint] = {}
    for point in points:
        # 日线收盘值打在收盘时刻（次日 00:00 整）：减 1 毫秒让它归到它所描述的那一天
        day = (point.ts_ms - 1) // DAY_MS
        if first_day <= day < today:
            last_of_day[day] = point
    return tuple(last_of_day[day] for day in sorted(last_of_day))
