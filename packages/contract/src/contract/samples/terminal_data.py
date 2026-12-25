"""P1 六个块的样例原始数据（虚构但量级真实的 BTC 行情，手工编排）。

这里只放「种子」数值；占比、合计、变化率、z 值等派生量都在 builder 里算出来，保证互相自洽。
时刻基准与 P0 样例相同：2026-12-19T10:00:00Z（周六）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from contract.base import Tone
from contract.derivatives import FundingVenue, OiVenue, SpotVenue, WallPersistence, WallSide

SYMBOL: Final = "BTC"
RULE_VERSION: Final = "market-rules-v2"

PRICE: Final = 97_412.5
"""币安 U 本位永续最新价。"""
CHANGE_24H_PCT: Final = 1.84
ATR_1H: Final = 412.6
ATR_4H: Final = 963.4
MA55_DAILY: Final = 93_860.0
SPOT_BINANCE: Final = 97_371.6
SPOT_COINBASE: Final = 97_390.0
OPTIONS_UNDERLYING: Final = 97_385.2
"""Deribit 指数价。"""
MAXPAIN_WINDOW_H: Final = 168.0


@dataclass(frozen=True, slots=True)
class FundingSeed:
    venue: FundingVenue
    rate_pct: float  # 单期费率
    interval_h: float
    d1: float
    d4: float
    d24: float
    oi_d4_pct: float
    px_d4_pct: float
    state: tuple[str, str, Tone]


FUNDING: Final = (
    FundingSeed("binance", 0.0100, 8, 0.0, 0.0012, 0.0031, 1.42, 0.86,
                ("neutral_oi_up_px_up", "中性·增仓上行", "bullish")),
    FundingSeed("bybit", 0.0087, 8, 0.0003, -0.0009, 0.0021, 0.94, 0.85,
                ("neutral_oi_up_px_up", "中性·增仓上行", "bullish")),
    FundingSeed("okx", 0.0126, 8, 0.0011, 0.0034, 0.0058, -0.63, 0.87,
                ("neutral_oi_down_px_up", "中性·减仓上行（空头回补）", "neutral")),
    FundingSeed("hyperliquid", 0.0039, 1, 0.0048, 0.0112, 0.0176, 2.31, 0.88,
                ("elevated_oi_up_px_up", "偏高·追多加速", "caution")),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class OiSeed:
    venue: OiVenue
    oi_btc: float
    d4_btc: float
    d24_btc: float
    flow: tuple[float, float, float, float, float] | None  # 开多 平多 开空 平空 不明
    verdict: str | None


OI: Final = (
    OiSeed("binance_usdm", 88_420.0, 1_236.0, 3_104.0,
           (4_210.0, 1_380.0, 2_120.0, 1_650.0, 940.0), "开多为主，空头同步加仓"),
    OiSeed("bybit", 54_310.0, 505.0, 1_420.0,
           (2_100.0, 890.0, 1_010.0, 760.0, 520.0), "开多为主"),
    OiSeed("okx", 31_870.0, -202.0, -640.0,
           (620.0, 1_180.0, 540.0, 460.0, 310.0), "平多为主，多头获利了结"),
    OiSeed("hyperliquid", 29_640.0, 669.0, 1_890.0, None, None),
)  # fmt: skip
OI_MISSING: Final[tuple[OiVenue, ...]] = ("binance_coinm",)
"""样例里正好取不到数据的场所：该行数值全为 null，合计行点名。"""
OI_TOTAL_VERDICT: Final = "全所净增仓，开多占优"


@dataclass(frozen=True, slots=True)
class SpotSeed:
    venue: SpotVenue
    buy_24h_btc: float
    sell_24h_btc: float
    base_7d_btc: float | None
    base_30d_btc: float | None
    rate_1h: float
    rate_4h: float
    zones_24h: tuple[tuple[float, float], ...]  # (桶下沿, 净量)
    zones_72h: tuple[tuple[float, float], ...]
    walls: tuple[tuple[WallSide, float, float, WallPersistence], ...]  # 侧, 价, 币数量, 持续性
    wall_covered_pct: float  # 订单簿在现价上下实际覆盖的百分比，取较小的一侧


ZONE_BUCKET_USD: Final = 500.0
SPOT: Final = (
    SpotSeed(
        "binance", 18_642.3, 17_215.8, 612.4, 288.9, 142.6, 96.3,
        ((97_000.0, 684.2), (96_000.0, 412.7), (97_500.0, -365.1)),
        ((95_500.0, 1_208.4), (97_000.0, 901.3), (98_500.0, -778.6)),
        (("ask", 98_500.0, 412.6, "stable"), ("ask", 99_000.0, 388.2, "stable"),
         ("ask", 100_000.0, 356.9, "new"), ("bid", 96_000.0, 524.3, "stable"),
         ("bid", 95_000.0, 468.1, "stable"), ("bid", 96_500.0, 302.7, "new")),
        3.0,
    ),
    # Coinbase 的买卖量只能靠成交流累计：30 日基线与 72h 集中区还在积累中。
    SpotSeed(
        "coinbase", 6_204.9, 5_731.2, 201.5, None, 38.2, 27.9,
        ((97_000.0, 241.6), (96_500.0, 158.3), (98_000.0, -122.4)),
        (),
        (("ask", 98_000.0, 96.4, "stable"), ("ask", 99_500.0, 81.7, "new"),
         ("bid", 96_000.0, 118.9, "stable"), ("bid", 95_500.0, 74.2, "stable")),
        2.41,
    ),
)  # fmt: skip

# 同口径净流：(小时, 现货净买, 现货成交量, 永续净买, 永续成交量)；现货一侧与 SPOT 的币安行一致。
FLOW_WINDOWS: Final = (
    (1, 142.6, 1_684.9, 388.0, 9_870.3),
    (4, 385.2, 5_912.4, -212.4, 36_120.8),
    (24, 1_426.5, 35_858.1, 3_204.6, 214_380.5),
)

# 基差：(场所, 永续标记价, 本所现货价)；第一行是主场所。
BASIS_VENUES: Final = (
    ("binance", 97_409.8, SPOT_BINANCE),
    ("bybit", 97_415.1, 97_378.2),
    ("okx", 97_404.6, 97_375.0),
)
BASIS_MEAN30_PCT: Final = 0.0312
BASIS_STD30_PCT: Final = 0.0148
BASIS_SERIES_STEP_MIN: Final = 5
BASIS_ALERT_REGULAR: Final = (0.08, 2.2)  # |val| 百分数阈值, |z| 阈值
BASIS_ALERT_SUPER: Final = (0.15, 3.5)

# 成交量分布：周期 → (档宽, 当前 (val, poc, vah, 成交量), 上一周期 (…))。
VP: Final = {
    "day": (10.0, (96_840.0, 97_210.0, 97_690.0, 41_872.4),
            (95_620.0, 96_130.0, 96_780.0, 118_340.2)),
    "week": (25.0, (94_875.0, 96_150.0, 97_525.0, 742_615.8),
             (91_300.0, 92_850.0, 94_425.0, 1_105_220.4)),
    "month": (50.0, (90_250.0, 93_400.0, 97_050.0, 2_914_880.6),
              (84_100.0, 88_650.0, 92_300.0, 4_920_417.3)),
}  # fmt: skip
# 裸 POC：(周期, 周期起点 UTC 日期, 价格, 距今周期数)。
NAKED_POCS: Final = (
    ("month", "2026-10-01", 99_850.0, 2),
    ("week", "2026-11-30", 89_775.0, 2),
    ("week", "2026-11-02", 101_325.0, 6),
    ("day", "2026-12-16", 94_980.0, 3),
    ("day", "2026-12-11", 98_640.0, 8),
)
VENUES_USED: Final = ("binance", "bybit", "okx")

DVOL: Final = 51.84
SKEW_25D_7D: Final = 2.37
PC_RATIO_OI: Final = 0.62
GAMMA_FLIP: Final = 96_870.0
DEALER_ASSUMPTION: Final = "假设做市商净多看涨、净空看跌期权（自定基线）；实际持仓方向无公开数据"
# 交割日：(日期, OI 币数量, 痛点, 看涨墙, 看跌墙, 平值 IV)。
EXPIRIES: Final = (
    ("2026-12-20", 3_480.0, 97_000.0, 98_000.0, 96_000.0, 44.6),
    ("2026-12-25", 148_650.0, 95_000.0, 100_000.0, 90_000.0, 49.2),
    ("2027-01-01", 12_920.0, 96_000.0, 100_000.0, 92_000.0, 50.7),
    ("2027-01-29", 61_340.0, 94_000.0, 105_000.0, 85_000.0, 53.1),
    ("2027-03-26", 97_210.0, 90_000.0, 120_000.0, 80_000.0, 56.4),
)
# 全链 GEX：(行权价, 百万美元 / 1%)。
GEX_PROFILE: Final = (
    (85_000.0, -4.2), (88_000.0, -7.9), (90_000.0, -21.6), (92_000.0, -14.3),
    (94_000.0, -18.8), (95_000.0, -26.4), (96_000.0, -12.1), (97_000.0, -3.7),
    (98_000.0, 9.5), (99_000.0, 14.2), (100_000.0, 48.9), (102_000.0, 17.6),
    (105_000.0, 31.3), (110_000.0, 12.4), (120_000.0, 8.1),
)  # fmt: skip

LADDER_BUCKET_USD: Final = 50.0
LADDER_CATEGORIES: Final = (
    ("structure", "成交量分布"),
    ("naked_poc", "裸 POC"),
    ("options", "期权位"),
    ("orderbook", "现货挂单墙"),
)
STRENGTH_HIGH_MIN_PRIORITY: Final = 70

STABLECOIN_CAP_BN: Final = 312.48
STABLECOIN_CHANGE_7D_PCT: Final = 0.42
MACRO_UNAVAILABLE_REASON: Final = "本期未接入：暂无已核实的免费数据源"
MACRO_UNAVAILABLE: Final = (
    ("etf_flow", "美股现货 ETF 净流"),
    ("onchain_pnl", "链上净实现盈亏"),
    ("onchain_cdd", "休眠币 CDD"),
    ("econ_calendar", "下一重要宏观事件"),
    ("kalshi_fed", "Kalshi 隐含利率路径"),
    ("nasdaq", "纳斯达克指数"),
)

# 数据源健康：(source, ok, 距生成时刻的毫秒数, 延迟毫秒, 错误)。
DATA_HEALTH: Final = (
    ("binance.rest", True, 2_100, 118, None),
    ("binance.ws", True, 400, 12, None),
    ("bybit.rest", True, 2_600, 204, None),
    ("bybit.ws", False, 190_000, None, "连接中断，正在重连（第 2 次）"),
    ("okx.rest", True, 2_900, 231, None),
    ("coinbase.rest", True, 3_300, 187, None),
    ("hyperliquid.rest", True, 3_000, 265, None),
    ("deribit.rest", True, 148_000, 342, None),
    ("defillama.rest", True, 2_400_000, 410, None),
)
