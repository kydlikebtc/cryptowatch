"""P3 样例的种子数值：HL 分组持仓、动向与强平事件、CEX 批次、倾向、估算带（虚构但量级真实）。

派生量（占比、名义额、磁力、盈亏、状态、id）都在各 `*_sample.py` 里算出来，保证互相自洽。
地址全部是由固定文本散列出来的**合成地址**，不对应任何真实账户。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Final

from contract.cex_positions import BatchConfidence, BatchSide, BatchStatus, ClearedReason
from contract.chain_base import CexVenue, PositionSide
from contract.hl_positions import HlGroup, HlTag, MoveAction
from contract.samples.data import GENERATED_MS

HL_MARK: Final = 97_405.0
"""HL 标记价（与币安永续最新价 97,412.5 略有差别，和真实情况一致）。"""
HL_OI_BTC: Final = 29_640.0
"""全市场 OI，**双边之和**；与 derivatives 样例的 hyperliquid 行同值。"""

HL_CALC_VERSION: Final = "hl-calc-rules-v2"
PROFILE_VERSION: Final = "hl-profile-rules-v1"
CEX_VERSION: Final = "cex-rules-v2"
LIQ_EST_VERSION: Final = "liq-est-rules-v1"
PANORAMA_VERSION: Final = "panorama-rules-v2"
CHAIN_LADDER_VERSION: Final = "chain-ladder-rules-v1"
CHAIN_SENTINEL_VERSION: Final = "chain-sentinel-rules-v3"


def sample_address(index: int) -> str:
    """第 index 个合成地址（小写 0x + 40 位十六进制）。"""
    return "0x" + hashlib.sha256(f"sample-address-{index}".encode()).hexdigest()[:40]


@dataclass(frozen=True, slots=True)
class HlGroupSeed:
    """一组条件相近的仓位：户数、合计币数量、开仓均价、强平价（None = 接口不给）。"""

    side: PositionSide
    n: int
    btc: float
    entry: float
    liq: float | None


_L: Final[PositionSide] = "long"
_S: Final[PositionSide] = "short"
HL_GROUP_SEEDS: Final = (
    HlGroupSeed(_L, 42, 1_180.0, 84_350.0, 71_200.0),
    HlGroupSeed(_L, 88, 1_460.0, 88_720.0, 79_400.0),
    HlGroupSeed(_L, 120, 1_620.0, 91_480.0, 83_900.0),
    HlGroupSeed(_L, 150, 1_350.0, 93_260.0, 86_150.0),
    HlGroupSeed(_L, 96, 1_240.0, 94_610.0, 87_400.0),
    HlGroupSeed(_L, 210, 1_080.0, 95_380.0, 90_850.0),
    HlGroupSeed(_L, 175, 940.0, 96_120.0, 92_700.0),
    HlGroupSeed(_L, 14, 320.0, 96_480.0, None),
    HlGroupSeed(_L, 260, 860.0, 97_240.0, 94_100.0),
    HlGroupSeed(_L, 140, 620.0, 97_180.0, 95_350.0),
    HlGroupSeed(_L, 60, 480.0, 98_450.0, 90_050.0),
    HlGroupSeed(_L, 52, 410.0, 99_300.0, 85_600.0),
    HlGroupSeed(_L, 38, 260.0, 101_750.0, 92_750.0),
    HlGroupSeed(_S, 22, 270.0, 89_900.0, 101_600.0),
    HlGroupSeed(_S, 40, 430.0, 92_300.0, 106_250.0),
    HlGroupSeed(_S, 64, 640.0, 94_700.0, 104_550.0),
    HlGroupSeed(_S, 85, 1_080.0, 96_240.0, 102_350.0),
    HlGroupSeed(_S, 125, 540.0, 97_150.0, 99_100.0),
    HlGroupSeed(_S, 240, 760.0, 97_310.0, 100_300.0),
    HlGroupSeed(_S, 190, 910.0, 97_620.0, 101_400.0),
    HlGroupSeed(_S, 165, 980.0, 98_350.0, 103_050.0),
    HlGroupSeed(_S, 130, 1_060.0, 99_460.0, 105_150.0),
    HlGroupSeed(_S, 110, 1_190.0, 101_220.0, 108_300.0),
    HlGroupSeed(_S, 95, 1_280.0, 102_640.0, 110_900.0),
    HlGroupSeed(_S, 70, 1_360.0, 104_380.0, 115_600.0),
    HlGroupSeed(_S, 36, 1_120.0, 107_200.0, 124_500.0),
)
HL_COUNTS: Final = (318, 37, 23_874)
"""(热层地址数, 过期未计入户数, 已知地址总数)。"""

LIQ_BIN_USD: Final = 250.0
LIQ_MIN_POS_USD: Final = 50_000.0
LIQ_RANGE_PCT: Final = 20.0
MAGNET_RANGE_PCT: Final = 10.0
MAGNET_THRESHOLD: Final = 0.15
BAND_USD: Final = 1_000.0
BAND_RANGE_PCT: Final = 15.0
MIXED_RATIO: Final = 0.2
BAND_LABELS: Final = {
    "at_price": "现价争夺带",
    "mixed": "多空混合",
    "long_profit_below": "多头浮盈支撑",
    "long_trapped_above": "多头被套压力",
    "short_trapped_below": "空头被套",
    "short_profit_above": "空头浮盈",
}
# 原班剩仓比例：成本带下沿 → %；不在表里的带样本不足，为 null。
COHORT_REMAIN: Final = {
    84_000: 91.4, 88_000: 83.2, 91_000: 77.6, 93_000: 72.8, 94_000: 69.5, 95_000: 64.1,
    96_000: 58.7, 97_000: 81.3, 98_000: 74.4, 99_000: 80.9, 101_000: 85.2, 102_000: 88.0,
    104_000: 90.6, 107_000: 93.7,
}  # fmt: skip
AT_PRICE_FLOW_BTC: Final = (212.4, 148.9)
"""现价所在带近 1 小时的 (加仓, 减仓) 币数量。"""


@dataclass(frozen=True, slots=True)
class TagSeed:
    """一个群体的持仓；成对的数字依次为多头、空头，`flow_*` 依次为 GroupFlow 的三项。"""

    tag: HlGroup
    n: tuple[int, int]
    btc: tuple[float, float]
    avg_px: tuple[float, float]
    win_n: tuple[int, int]
    flow_1h: tuple[float, float, int]
    flow_24h: tuple[float, float, int]


# 鲸与标签群体有重叠，画像中的地址不在任何标签行里。常盈利、常亏损与鲸的净变化由动向与强平
# 事件相加而来（这几类的事件是全的）；做市与中性地址的小额动作不进事件列表。
TAG_SEEDS: Final = (
    TagSeed("smart", (19, 27), (1_240.0, 2_180.0), (93_820.0, 99_640.0), (16, 22),
            (-142.5, 0.0, 1), (105.2, 0.0, 2)),
    TagSeed("weak", (48, 23), (1_650.0, 620.0), (98_310.0, 95_870.0), (14, 6),
            (36.2, 0.0, 1), (100.6, -12.5, 2)),
    TagSeed("mm", (9, 9), (980.0, 1_010.0), (97_120.0, 97_690.0), (5, 6),
            (22.6, 0.0, 9), (-48.3, 0.0, 17)),
    TagSeed("neutral", (391, 311), (5_100.0, 4_320.0), (95_460.0, 98_930.0), (246, 183),
            (118.4, 6.2, 37), (-342.7, 415.0, 268)),
    TagSeed("whale", (31, 30), (6_900.0, 6_350.0), (91_880.0, 100_720.0), (25, 21),
            (85.0, 0.0, 1), (607.0, 220.0, 3)),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class MoveSeed:
    """一次动向事件；成交价取样例行情里那一分钟的典型价。"""

    address: int
    ago_min: int
    tid: int
    tag: HlTag | None
    is_whale: bool
    action: MoveAction
    side: PositionSide
    delta_btc: float
    pos_btc: float
    leverage: float | None
    entry_px: float | None
    liq_px: float | None
    confirmed: bool
    recent: tuple[tuple[int, MoveAction, PositionSide, float], ...]  # (分钟前, 动作, 方向, 数量)
    d7: tuple[float, int, float | None] | None


MOVE_SEEDS: Final = (
    MoveSeed(3, 1, 906_118_240_117, "neutral", True, "add", _L, 85.0, 1_240.0, None, None, None,
             False, ((1_560, "add", _L, 120.0), (3_120, "open", _L, 1_035.0)),
             (412_800.0, 3, 66.7)),
    MoveSeed(1, 6, 906_117_880_402, "smart", False, "open", _S, 142.5, 142.5, 10.0, 97_430.0,
             106_820.0, True, ((1_170, "close", _L, 64.3), (3_030, "open", _L, 64.3)),
             (268_400.0, 6, 83.3)),
    MoveSeed(4, 52, 906_113_420_955, "weak", False, "add", _L, 36.2, 118.4, 25.0, 97_610.0,
             94_120.0, True, ((252, "open", _L, 82.2), (660, "close", _S, 40.0)),
             (-186_300.0, 11, 27.3)),
    MoveSeed(2, 192, 906_098_771_301, "smart", True, "flip", _L, 312.0, 196.0, 8.0, 97_440.0,
             86_350.0, True, ((1_200, "add", _S, 46.0), (2_820, "open", _S, 70.0)),
             (531_900.0, 4, 75.0)),
    MoveSeed(5, 420, 906_061_002_744, None, True, "reduce", _S, 210.0, 655.0, 5.0, 101_880.0,
             118_400.0, True, (), None),
    MoveSeed(1, 1_170, 905_964_310_028, "smart", False, "close", _L, 64.3, 0.0, None, None, None,
             True, ((3_030, "open", _L, 64.3),), (268_400.0, 6, 83.3)),
    MoveSeed(6, 1_800, 905_880_147_390, "weak", False, "open", _L, 57.8, 57.8, 40.0, 98_510.0,
             96_880.0, True, (), (-94_600.0, 5, 20.0)),
)  # fmt: skip
# 普通追踪地址的小额加仓：(地址序号, 分钟前, 方向, 加仓数量)。单户仓位都低于 HL_FOOTPRINT_MIN_USD，
# 所以不进足迹层与动向列表，只进各视图的加仓统计。
ENTRY_SEEDS: Final[tuple[tuple[int, int, PositionSide, float], ...]] = (
    (21, 95, _L, 6.4), (22, 170, _L, 3.8), (23, 260, _L, 5.1), (24, 310, _S, 4.2),
    (25, 355, _S, 4.6), (26, 510, _S, 8.9), (27, 640, _S, 2.7), (28, 905, _L, 9.3),
    (24, 980, _S, 5.5), (29, 1_260, _S, 6.1), (30, 1_690, _L, 7.7), (31, 1_910, _L, 8.4),
    (23, 2_350, _L, 4.2), (32, 2_980, _L, 9.6), (33, 3_050, _S, 9.1), (34, 4_400, _S, 6.6),
    (35, 5_900, _S, 7.9), (36, 6_620, _L, 8.8), (37, 9_300, _L, 5.0),
)  # fmt: skip
ENTRY_MIN_N: Final = 5
"""加仓统计里一侧的户数少于它就为 null。"""
EVENT_OFFSET_MS: Final = 20_000
"""事件时刻 = 那一分钟的开盘时刻 + 20 秒。"""

# 大户强平：(地址序号, 分钟前, 方向, 数量, 方式, 已实现盈亏, 之前账户价值)
LIQ_SEEDS: Final[tuple[tuple[int, int, PositionSide, float, str, float, float], ...]] = (
    (6, 845, _L, 57.8, "market", -107_300.0, 121_900.0),
    (7, 842, _L, 128.6, "market", -412_500.0, 468_200.0),
    (8, 298, _S, 21.4, "market", -61_800.0, 74_100.0),
)


@dataclass(frozen=True, slots=True)
class BatchSeed:
    """一个 CEX 估算批次；`ago_h` 是首小时距生成时刻的小时数（整数）。"""

    venue: CexVenue
    side: BatchSide
    ago_h: int
    hours: int
    size_btc: float
    cost: tuple[float, float, float]
    high_low: tuple[float, float]
    confidence: BatchConfidence
    retained_pct: float | None
    status: BatchStatus
    since_h: int
    reason: ClearedReason | None = None


BATCH_SEEDS: Final = (
    BatchSeed("binance", "long", 30, 2, 3_120.0, (98_050.0, 98_310.0, 98_560.0),
              (97_840.0, 98_640.0), "high", 62.4, "underwater_reducing", 14),
    BatchSeed("binance", "short", 14, 1, 1_640.0, (96_640.0, 96_820.0, 97_010.0),
              (96_480.0, 97_620.0), "high", 81.2, "underwater_holding", 5),
    BatchSeed("binance", "unknown", 21, 1, 1_210.0, (97_720.0, 97_840.0, 97_960.0),
              (97_600.0, 98_080.0), "low", None, "unlabeled", 20),
    BatchSeed("binance", "long", 5, 1, 1_050.0, (97_180.0, 97_300.0, 97_390.0),
              (97_060.0, 97_480.0), "mid", 94.6, "contested", 3),
    BatchSeed("bybit", "long", 30, 1, 1_180.0, (98_110.0, 98_340.0, 98_540.0),
              (97_880.0, 98_650.0), "mid", 28.5, "stopping_out", 1),
    BatchSeed("bybit", "short", 17, 1, 640.0, (97_480.0, 97_610.0, 97_760.0),
              (97_350.0, 97_880.0), "mid", 6.8, "cleared", 13, "profit"),
)  # fmt: skip
BASELINES: Final[dict[CexVenue, tuple[float, int] | None]] = {
    "binance": (946.0, 712), "bybit": (468.0, 712), "okx": None,
}  # fmt: skip
OKX_VALID_HOURS: Final = 218
# 在场 lot：(多头币数量, 空头币数量, 多头盈利占比, 空头盈利占比)
LOTS: Final[dict[CexVenue, tuple[float, float, float, float]]] = {
    "binance": (9_840.0, 7_310.0, 58.3, 47.9),
    "bybit": (3_260.0, 2_940.0, 61.7, 44.2),
}
BATCH_STATUS_LABELS: Final[dict[BatchStatus, str]] = {
    "cleared": "已出清", "expired": "已归档", "unlabeled": "方向不明", "stopping_out": "疑似止损",
    "underwater_holding": "浮亏扛单", "underwater_reducing": "浮亏减仓",
    "taking_profit": "获利止盈中", "in_profit_holding": "浮盈持有",
    "in_profit_reduced": "已部分止盈", "back_to_cost": "回本解套中", "fresh": "新批次",
    "contested": "成本区内博弈",
}  # fmt: skip
LOT_WINDOW_H: Final = 72.0

# 倾向：(多头占比 0–1, 1h 变化 pp, 24h 变化 pp, 分位, z)，顺序同 TILT_ROWS
TILT_SEEDS: Final = (
    (0.6235, 0.42, 2.18, 91.4, 1.36), (0.5480, 0.11, 0.94, 72.6, 0.61),
    (0.5912, -0.23, -1.37, 38.5, -0.29), (0.5871, 0.35, 1.62, 86.9, 1.12),
    (0.5324, 0.08, 0.41, 60.3, 0.27), (0.5649, -0.17, -0.88, 44.0, -0.15),
    (0.5734, -0.09, -0.52, 47.2, -0.08),
)  # fmt: skip
TILT_Z_MIN: Final = 1.0
TILT_NOTES: Final = (
    "币安「大户」= 保证金余额前 20% 的用户",
    "OKX「精英」= 持仓价值前 5% 的用户",
    "Bybit 只有全体账户口径",
    "比例型公开统计，含做市与期现套利盘，不是逐户实测",
)

# 清算估算带的峰：(档, 方向, 中心价, 权重, 半宽)；`band` = (下沿, 上沿, 强度)，None 表示不成带
PeakSeed = tuple[str, PositionSide, float, float, float, tuple[float, float, str] | None]
LIQ_PEAKS: Final[tuple[PeakSeed, ...]] = (
    ("short", _L, 96_500.0, 1.00, 320.0, (96_400.0, 96_700.0, "high")),
    ("short", _L, 95_250.0, 0.58, 380.0, (95_150.0, 95_450.0, "med")),
    ("short", _L, 93_500.0, 0.66, 420.0, (93_350.0, 93_700.0, "high")),
    ("short", _S, 98_500.0, 0.82, 300.0, (98_350.0, 98_700.0, "high")),
    ("short", _S, 99_250.0, 0.47, 340.0, (99_150.0, 99_400.0, "med")),
    ("short", _S, 101_250.0, 0.61, 460.0, (101_100.0, 101_450.0, "med")),
    ("major", _L, 93_500.0, 0.88, 700.0, (93_200.0, 93_800.0, "high")),
    ("major", _L, 90_000.0, 0.54, 800.0, (89_700.0, 90_300.0, "med")),
    ("major", _L, 87_500.0, 0.43, 900.0, None),
    ("major", _S, 101_250.0, 1.00, 760.0, (100_900.0, 101_600.0, "high")),
    ("major", _S, 107_000.0, 0.57, 900.0, (106_700.0, 107_300.0, "med")),
)
LIQ_RESONANCE: Final = (93_500.0, 101_250.0)
SweptSeed = tuple[int, int, float, tuple[float, float], PositionSide, str, float]
# 已扫：(几分钟前开始扫, 扫了几分钟, 最重一档, 扫过的价位, 方向, 档, 相对强度)；实际强平额从
# 样例行情里取。中间那条跨了两个 5 分钟桶：最重一档与开始扫的时刻不是同一个桶的
SWEPT_SEEDS: Final[tuple[SweptSeed, ...]] = (
    (300, 0, 97_250.0, (97_250.0, 97_300.0), _S, "short", 52.6),
    (845, 5, 96_750.0, (96_650.0, 96_850.0), _L, "short", 71.3),
    (3_010, 0, 95_900.0, (95_900.0, 95_950.0), _L, "short", 48.8),
)
MODEL_SHARE_PCT: Final = 61.4
LIQ_DATA_DAYS: Final = 3
# 校准进度：(已积累天数, 要求天数, 大波动日数, 要求的大波动日数, 最近一次尝试是几分钟前)
LIQ_PROGRESS: Final = (3.4, 30, 1, 5, 355)
DISCLAIMER: Final = (
    "模型估算 · 未校准：由 OI 增量与假设杠杆分布推算，不是真实持仓，强度只在同一张图内可比"
)

# 大额主动成交：(分钟前, 档位, 买币数量, 卖币数量)
BIG_SEEDS: Final = (
    (4, 2, 7.4, 0.0), (11, 1, 1.9, 1.2), (23, 3, 0.0, 18.6), (47, 1, 2.6, 0.4), (88, 2, 5.8, 6.1),
    (161, 3, 14.2, 0.0), (240, 1, 1.4, 1.1), (299, 3, 26.7, 3.2), (415, 2, 0.0, 9.3),
    (613, 1, 3.3, 2.0), (842, 3, 4.1, 61.5), (846, 2, 1.0, 22.8), (1_120, 1, 2.2, 1.7),
    (1_530, 2, 8.8, 0.0), (1_795, 3, 31.4, 5.5),
)  # fmt: skip
BIG_TIERS_USD: Final = (100_000.0, 500_000.0, 1_000_000.0)
BIG_SINCE_H: Final = 36
HL_FOOTPRINT_MIN_USD: Final = 1_000_000.0


def ago_min_ms(minutes: int) -> int:
    """样例生成时刻往前 `minutes` 分钟，UTC 毫秒。"""
    return GENERATED_MS - minutes * 60_000


def event_ms(minutes: int) -> int:
    """`minutes` 分钟前开盘的那一分钟里的事件时刻。"""
    return ago_min_ms(minutes) + EVENT_OFFSET_MS


def minute_ms(ts_ms: int) -> int:
    """所在分钟的起点。"""
    return ts_ms - ts_ms % 60_000
