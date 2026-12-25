"""P2 样例的原始数据：箱体、波段、拐点、哨兵事件的「种子」数值（虚构但量级真实，手工编排）。

与 P1 样例同一时刻（2026-12-19T10:00:00Z）、同一现价（97,412.5）。故事线：
4H 箱体 95,800–98,600 已运行 54 小时（超过历史中位数 → 波段处于「箱体成熟」）；
1H 小箱体 96,650–97,150 在 5 小时前向上破位，尚未触及 TP1。
派生量（箱宽、破位位、目标位、占比、涨跌幅）都在 builder 里算。
偏移量单位：小时（相对生成时刻往前）。
"""

from __future__ import annotations

from typing import Final

STRUCTURE_RULE_VERSION: Final = "structure-rules-v1"
SENTINEL_RULE_VERSION: Final = "sentinel-rules-v2"
MACRO_SENTINEL_RULE_VERSION: Final = "macro-sentinel-rules-v2"

LAST_CLOSE_4H: Final = 97_380.0
"""最近一根已收盘 4H K 线的收盘价（拐点的回撤倍数以它为准）。"""

# ---------------------------------------------------------------- 箱体
# 当前 4H 箱体：(起点偏移 h, high, low, 成立时 ATR14, poc, vah, val)
BOX_4H: Final = (54.0, 98_600.0, 95_800.0, 940.0, 97_350.0, 98_050.0, 96_500.0)
# 上一个 4H 箱体：(起点偏移 h, 终点偏移 h, high, low, 破位方向)
PREV_BOX_4H: Final = (178.0, 110.0, 94_900.0, 92_400.0, 1)
DURATIONS_4H: Final = (28.0, 36.0, 40.0, 44.0, 52.0, 68.0, 76.0)
"""历史 4H 箱体持续小时数（含上一个箱体的 68）。"""
VERDICT_4H: Final = "已超过历史中位数，箱体偏成熟"

# 上一个 1H 箱体（已被向上破位）：(起点偏移 h, 终点偏移 h, high, low, 破位方向)
PREV_BOX_1H: Final = (26.0, 5.0, 97_150.0, 96_650.0, 1)
DURATIONS_1H: Final = (13.0, 15.0, 18.0, 21.0, 24.0, 26.0, 31.0, 38.0, 47.0)
# 1H 破位跟踪：(量能倍数, 破位后最高价, 破位那根收盘价)
BREAKOUT_1H: Final = (1.82, 97_480.0, 97_290.0)

CONFIRM_W: Final = 0.25
TP1_W: Final = 0.75
TP2_W: Final = 1.15
VOL_WARM: Final = 1.5
VOL_HOT: Final = 2.5
GOLDEN_H: Final = (8.0, 24.0)

# ---------------------------------------------------------------- 波段
WAVE_PHASE: Final = (
    "mature",
    "箱体成熟",
    "箱龄已过历史中位数，盯住上下破位确认位，放量收盘越线再跟",
)
PHASE_DURATION: Final = (10.0, 26.0, 6)
"""(当前阶段已持续 h, 历史同阶段中位数 h, 样本数)。"""
# 波段历程：(phase_code, dir, 起点偏移 h, 终点偏移 h, 涨跌幅 %)
WAVE_HISTORY: Final = (
    ("forming", 0, 178.0, 134.0, 0.42),
    ("mature", 0, 134.0, 110.0, 1.31),
    ("breakout", 1, 110.0, 102.0, 1.12),
    ("expansion", 1, 102.0, 94.0, 1.05),
    ("target", 1, 94.0, 62.0, 0.9),
    ("forming", 0, 30.0, 10.0, 0.35),
)
# 助推因子：(id, 中文名, 值, 解读 / 不可用原因)
BOOSTERS: Final = (
    ("F_zperp_24h", "永续净买 24h", 1.24, "永续主动买盘高于 30 日常态"),
    ("F_zperp_7d", "永续净买 7d", 0.61, "一周维度温和偏多"),
    ("F_spot_perp24", "现货减永续 24h", -0.48, "现货弱于永续，上行更多靠杠杆推动"),
    ("O_dvol_pct", "DVOL 一年分位", 38.0, "隐含波动率处在近一年偏低区间"),
    ("V_mkt24h", "三所成交量 24h", 1.17, "成交量略高于 30 日均值"),
    ("E_btc_qqq", "BTC 与纳指联动", None, "未接入：暂无已核实的数据源"),
)

# ---------------------------------------------------------------- 拐点
# 每级：(level, timeframe, ATR14, N, 已确认 [(kind, price, 极值偏移 h, 确认偏移 h, 确认时 ATR)],
#        未确认 (kind, price, 极值偏移 h))
_D: Final = 24.0
ConfirmedSeed = tuple[str, float, float, float, float]
PendingSeed = tuple[str, float, float]
PivotLevelSeed = tuple[str, str, float, float, tuple[ConfirmedSeed, ...], PendingSeed]
PIVOT_LEVELS: Final[tuple[PivotLevelSeed, ...]] = (
    (
        "small", "4h", 963.4, 2.0,
        (
            ("high", 94_480.0, 262.0, 250.0, 905.0),
            ("low", 92_150.0, 214.0, 202.0, 918.0),
            ("high", 98_240.0, 98.0, 70.0, 951.0),
            ("low", 95_800.0, 50.0, 38.0, 958.0),
            ("high", 98_600.0, 30.0, 14.0, 961.0),
        ),
        ("low", 96_420.0, 18.0),
    ),
    (
        "mid", "1d", 2_612.0, 2.0,
        (
            ("high", 108_400.0, 52 * _D + 10, 46 * _D + 10, 2_950.0),
            ("low", 84_300.0, 28 * _D + 10, 23 * _D + 10, 3_120.0),
            ("high", 99_850.0, 16 * _D + 10, 10 * _D + 10, 2_780.0),
            ("low", 92_150.0, 9 * _D + 10, 6 * _D + 10, 2_655.0),
        ),
        ("high", 98_600.0, 1 * _D + 10),
    ),
    (
        "large", "1w", 6_480.0, 1.5,
        (
            ("high", 108_400.0, 54 * _D + 10, 40 * _D + 10, 6_910.0),
            ("low", 84_300.0, 33 * _D + 10, 12 * _D + 10, 6_720.0),
        ),
        ("high", 99_850.0, 19 * _D + 10),
    ),
)  # fmt: skip
SUSPECTED_REASON: Final = "第 5 期"
# 确认那一刻的盘面：（级别, 第几个已确认拐点）→ 依次为 PivotContext 的七项。
# 价格、净买、持仓变化与强平额参照 `chain_path` 同一窗口的数字；更早的拐点没有这些数据，不在表里。
PivotContextSeed = tuple[
    float | None, float | None, float | None, float | None, float | None, float | None, float | None
]
PIVOT_CONTEXTS: Final[dict[tuple[str, int], PivotContextSeed]] = {
    ("small", 2): (0.94, -418.7, None, -0.13, None, None, 88.0),
    ("small", 3): (1.31, 1_060.2, 379.2, 1.02, 10.86, 2.5, 18.0),
    ("small", 4): (1.07, -640.5, -210.6, 0.15, 20.47, 3.94, 62.0),
    ("mid", 3): (1.46, None, None, None, None, None, 9.0),
}

# ---------------------------------------------------------------- 背离与套单（进哨兵事件与梯度图）
# CVD 背离：(方向, 第二个极值价, 出现偏移 h, 当时现价)
DIVERGENCE: Final = (-1, 98_560.0, 28.0, 98_480.0)
# 套单：(场所中文, 方向 "long"|"short", 成本区下沿, 上沿, 进场偏移 h, 被套偏移 h, 被套时现价)
TRAP: Final = ("币安", "long", 98_050.0, 98_600.0, 30.0, 14.0, 96_650.0)

# ---------------------------------------------------------------- 梯度图（P2 类别）
LADDER_VIEW_PCT: Final = 15.0
LADDER_P2_CATEGORIES: Final = (
    ("range", "动态箱体", "upcoming"),
    ("div_trap", "背离与套单", "past"),
    ("pivot", "已确认拐点", "past"),
    ("breakout", "破位与目标", "past"),
)
# 箱体条目优先级：(边沿, 破位确认位, POC, VAH / VAL, TP1, TP2)；1H 在此基础上减 RANGE_1H_PENALTY。
RANGE_PRIORITY: Final = (82, 78, 68, 64, 62, 58)
RANGE_1H_PENALTY: Final = 14
PIVOT_PRIORITY: Final = {"large": 86, "mid": 74, "small": 60}
PIVOT_CN: Final = {"large": "大级别", "mid": "中级别", "small": "小级别"}
BREAKOUT_PRIORITY: Final = 72
DIV_PRIORITY: Final = 66
TRAP_PRIORITY: Final = 70
PAST_MAX_AGE_H: Final = 720.0
"""已发生的条目最多往回列多久。"""
