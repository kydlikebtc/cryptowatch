"""计算器的输入打包类型（地基阶段定稿，不许改字段）。全部 frozen；序列按时间升序。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from contract import FundingVenue, OiVenue, OptionsBlock, SpotVenue
from market.domain import (
    Bar1m,
    BarHtf,
    BookSnap,
    ClosePoint,
    FlowHour,
    FundingSnap,
    OiSnap,
    PriceSnap,
    SourceHealth,
    StablecoinCap,
)
from market.domain_p6 import TakerHour

__all__ = [
    "BasisInputs",
    "FlowInputs",
    "FundingInputs",
    "MacroInputs",
    "MarketInputs",
    "OiInputs",
    "SpotInputs",
    "StructureInputs",
]


@dataclass(frozen=True, slots=True)
class MarketInputs:
    """`kpi.build_market_block` 的输入。

    Attributes:
        symbol: 标的。
        price: 现价（币安 U 本位永续最新价）；取不到为 None。
        price_24h_ago: 24 小时前那根 1m 条的收盘价；库里没有为 None。
        bars_1h / bars_4h / bars_1d: 币安永续已收盘 K 线，升序；不足所需根数时相应指标为 null。
        spot_binance / spot_coinbase: 两所现货最新价（Coinbase 溢价用）。
        options: 最近一次算出的 options 块；还没算出过为 None。
        health: market 服务全部数据源的健康状态，原样进 `data_health`。
    """

    symbol: str
    price: float | None
    price_24h_ago: float | None
    bars_1h: Sequence[BarHtf]
    bars_4h: Sequence[BarHtf]
    bars_1d: Sequence[BarHtf]
    spot_binance: float | None
    spot_coinbase: float | None
    options: OptionsBlock | None
    health: Sequence[SourceHealth]


@dataclass(frozen=True, slots=True)
class FundingInputs:
    """一个场所的费率输入（`funding.funding_rows` 每所一个，缺的场所也要给，序列留空）。

    Attributes:
        venue: 契约里的场所名。
        funding: 近 24h（含容差）的费率快照，升序；最后一个是当前值。空表示本所没数据。
        oi: 近 4h（含容差）的 OI 快照，升序。
        prices: 近 4h（含容差）的价格快照，升序；价格取 last_price，没有则 mark_price。
            4 小时前那一刻没有快照时，由取数方用本所永续 1 分钟条的收盘价补上。
    """

    venue: FundingVenue
    funding: Sequence[FundingSnap]
    oi: Sequence[OiSnap]
    prices: Sequence[PriceSnap]


@dataclass(frozen=True, slots=True)
class OiInputs:
    """一个场所的 OI 输入（`oi.oi_rows` 每所一个，不含 total——total 由计算器合计）。

    Attributes:
        venue: 契约里的场所名（不会是 "total"）。
        snaps: 近 25h 的 OI 快照，升序；最后一个是当前值。
        bars: 该所永续近 25h 的 1m 条，升序；逐小时归因用它的收盘价与主动净量（CVD）。
            没有成交流 / 买卖量的场所这里的条没有 `buy_base`，`flow_24h` 输出 null。
        taker_hours: 交易所公布的小时主动买卖量，升序；只有个别场所有。某小时的分钟不够用时顶上。
    """

    venue: OiVenue
    snaps: Sequence[OiSnap]
    bars: Sequence[Bar1m]
    taker_hours: Sequence[TakerHour] = ()


@dataclass(frozen=True, slots=True)
class SpotInputs:
    """一个场所的现货输入（`spot.spot_rows` 每所一个）。

    Attributes:
        venue: "binance" | "coinbase"。
        bars: 现货近 72h 的 1m 条，升序（买卖量已由 Store 用成交流补齐，补不上的为 None）。
        flow_hours: 近 `base_long_days + 1` 天的小时聚合买卖量，升序（7 / 30 日基线用）。
        book: 最新一份订单簿；没有为 None。
        prev_book: 上一轮的订单簿（判断挂单墙 stable / new）；没有为 None，此时全部记 new。
    """

    venue: SpotVenue
    bars: Sequence[Bar1m]
    flow_hours: Sequence[FlowHour]
    book: BookSnap | None
    prev_book: BookSnap | None


@dataclass(frozen=True, slots=True)
class FlowInputs:
    """`flow.flow_windows` 的输入：同一家交易所（币安）的现货与永续，才能同窗口比较。

    Attributes:
        spot_bars: 币安现货近 24h（含容差）以上的 1m 条，升序。
        perp_bars: 币安 U 本位永续同一段的 1m 条，升序。
    """

    spot_bars: Sequence[Bar1m]
    perp_bars: Sequence[Bar1m]


@dataclass(frozen=True, slots=True)
class BasisInputs:
    """`basis.basis_info` 的输入。

    Attributes:
        prices: 各场所最新价格快照（键是 "binance" | "bybit" | "okx"）；当前基差用
            `mark_price ÷ spot_price − 1`，缺任一价格则该所为 null；主场所的 `last_price` 用来
            核对告警档（缺了就不告警）。
        perp_closes / spot_closes: 主场所永续**标记价** K 线与现货 K 线近 `stats_days` 天、按
            `series_step_min` 抽样的收盘价，升序；两者按 `ts_ms` 对齐后算历史基差（24h 序列、
            30 日均值 / 标准差）。永续一侧必须是标记价（`market="mark"`），与当前值同口径。
    """

    prices: Mapping[str, PriceSnap]
    perp_closes: Sequence[ClosePoint]
    spot_closes: Sequence[ClosePoint]


@dataclass(frozen=True, slots=True)
class StructureInputs:
    """`vp.build_structure_block` 的输入。

    Attributes:
        price: 现价（算 `va_rel`）；取不到为 None。
        bars_by_venue: 场所名（"binance" | "bybit" | "okx"）→ 该所永续 1m 条，升序，
            覆盖从「回看最远的周期起点」到现在。某所缺数据就不放这个键；
            实际用到的场所写进 `venues_used`。
    """

    price: float | None
    bars_by_venue: Mapping[str, Sequence[Bar1m]]


@dataclass(frozen=True, slots=True)
class MacroInputs:
    """`macro.build_macro_block` 的输入。

    Attributes:
        stablecoin_caps: 稳定币总市值日度序列，升序；空表示没取到。
        stablecoin_error: 没取到时的简短原因（进 `reason`）；取到了为 None。
    """

    stablecoin_caps: Sequence[StablecoinCap]
    stablecoin_error: str | None
