"""score 块样例的原始数据：60 个因子的一行读数（虚构但量级真实）。

静态列（族、名称、级别、口径、单位、预设方向）与顺序必须与 `quant/rules/factors_v2.json` 一致，由
`packages/quant/tests/test_contract_alignment.py` 核对（契约包不依赖 quant）。读数取自同一时刻的
market / derivatives / options / structure / range / hl_positions / cex_positions 样例，权重是先验
等权版的那一套：它绑定 `LIVE_FACTOR_SET`，只用得到因子表里的一部分。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from contract.score import FactorFamily, FactorHistory, FactorLayer, FactorParity, FactorReason

FACTOR_SET_VERSION: Final = "factors-v2"
"""因子表用的因子集：线上服务的面板只出这一套，它包含旧版的全部因子。"""
LIVE_FACTOR_SET: Final = "factors-v1"
SHADOW_FACTOR_SET: Final = "factors-v2"
"""线上与影子两版评分各自绑定的因子集。"""


@dataclass(frozen=True, slots=True)
class FactorSeed:
    """因子表一行的种子；得分由 builder 按规格 5.1 的公式算。"""

    id: str
    family: FactorFamily
    label: str
    history: FactorHistory
    parity: FactorParity
    raw_unit: str
    raw: float | None
    norm: float | None
    cat: str | None = None
    reason: FactorReason | None = None
    baseline_n: int = 0
    seed_share: float = 0.0
    coverage: float = 1.0


WEIGHTS: Final[dict[str, tuple[int, Literal[1, -1], FactorLayer]]] = {
    "F_zperp_24h": (6, 1, "core"),
    "F_zperp_7d": (6, 1, "core"),
    "F_zspot_24h": (10, 1, "core"),
    "F_zspot_4h": (4, 1, "core"),
    "F_spot_perp24": (4, 1, "core"),
    "F_taker_ratio_4h": (4, 1, "core"),
    "F_cb_premium": (6, 1, "core"),
    "P_basis_z30": (6, -1, "core"),
    "P_funding_8h": (10, -1, "core"),
    "S_ma55_dist": (10, 1, "core"),
    "S_mom_24h": (5, 1, "core"),
    "S_mom_7d": (5, 1, "core"),
    "E_stable_chg_7d": (4, 1, "core"),
    "P_oi_px_quadrant": (4, 1, "satellite"),
    "O_maxpain_pull": (3, 1, "satellite"),
    "O_flip_dist_atr": (3, 1, "satellite"),
    "S_va_pos": (3, 1, "satellite"),
    "S_naked_poc_pull": (3, 1, "satellite"),
    "E_btc_qqq": (4, 1, "satellite"),
}
"""因子 → （权重，方向，层）；合计 100。"""
PRIOR_SIGNS: Final[dict[str, Literal[1, -1]]] = {
    "P_trap_net": 1,
    "S_breakout_state": 1,
    "S_wave_phase": 1,
}
"""不计分但有先验方向的因子；其余不计分因子的方向为 0。"""
CATEGORY_POINTS: Final = {"P_oi_px_quadrant": 1.0, "S_va_pos": 1.0}
"""两个计分的类别因子当前取值对应的映射值。"""
UNLICENSED: Final = frozenset({"E_stable_chg_7d"})
"""数据许可未清：有读数，但权重按缺失处理。"""

FACTORS: Final = (
    FactorSeed("F_zperp_24h", "F", "永续净买 24h", "A", "same", "z", 1.24, 0.4133),
    FactorSeed("F_zperp_7d", "F", "永续净买 7日", "A", "same", "z", 0.61, 0.2033),
    FactorSeed("F_zspot_24h", "F", "现货净买 24h", "A", "same", "z", 2.08, 0.6933),
    FactorSeed("F_zspot_4h", "F", "现货净买 4h", "A", "same", "btc", 412.6, 0.38, baseline_n=30),
    FactorSeed("F_spot_perp24", "F", "现货强于永续 24h", "A", "same", "z", -0.48, -0.16),
    FactorSeed(
        "F_taker_ratio_4h",
        "F",
        "主动买占比 4h",
        "A",
        "same",
        "share",
        0.5231,
        0.42,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed(
        "F_cb_premium", "F", "Coinbase 溢价", "A", "same", "pct", 0.0189, 0.36, baseline_n=180
    ),
    FactorSeed("F_cvd_px_gap", "F", "净买与价格背离 24h", "A", "same", "z", 0.62, 0.2067),
    FactorSeed(
        "F_spot_share_24h",
        "F",
        "现货成交占比 24h",
        "A",
        "same",
        "share",
        0.142,
        -0.18,
        baseline_n=180,
    ),
    FactorSeed("P_basis_z30", "P", "基差 30日 z", "A", "same", "z", 0.54, 0.18),
    FactorSeed("P_basis_chg_4h", "P", "基差变化 4h", "A", "same", "z", 0.68, 0.2267),
    FactorSeed(
        "P_funding_8h",
        "P",
        "资金费率（加权）",
        "A",
        "proxy",
        "pct",
        0.0141,
        0.24,
        baseline_n=2190,
        seed_share=0.83,
    ),
    FactorSeed(
        "P_funding_chg_24h",
        "P",
        "费率变化 24h",
        "A",
        "proxy",
        "pp",
        0.0052,
        0.31,
        baseline_n=2190,
        seed_share=0.83,
    ),
    FactorSeed(
        "P_funding_disp",
        "P",
        "费率跨所极差",
        "B",
        "proxy",
        "pp",
        0.0225,
        0.58,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed("P_oi_chg_4h", "P", "OI 变化 4h", "A", "same", "pct", 1.06, 0.35, baseline_n=180),
    FactorSeed("P_oi_chg_24h", "P", "OI 变化 24h", "A", "same", "pct", 2.75, 0.47, baseline_n=180),
    FactorSeed(
        "P_oi_px_quadrant",
        "P",
        "价仓四象限 4h",
        "B",
        "same",
        "category",
        None,
        None,
        cat="open_long",
    ),
    FactorSeed("P_oi_to_vol", "P", "OI ÷ 24h 成交额", "A", "same", "x", 0.88, 0.12, baseline_n=378),
    FactorSeed(
        "P_ls_top_pos",
        "P",
        "大户持仓多空比",
        "B",
        "same",
        "ratio",
        1.42,
        0.26,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed(
        "P_ls_global",
        "P",
        "全体账户多空比",
        "B",
        "same",
        "ratio",
        1.18,
        -0.08,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed(
        "P_ls_div",
        "P",
        "大户 ÷ 全体多空比",
        "B",
        "same",
        "ratio",
        1.2034,
        0.33,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed(
        "P_ls_acct",
        "P",
        "Bybit 账户多空比",
        "A",
        "same",
        "ratio",
        1.34,
        -0.05,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed("P_liq_imb_1h", "P", "强平多空失衡 1h", "C", "same", "sign", -0.36, -0.36),
    FactorSeed("P_trap_net", "P", "被套仓位净偏向", "B", "same", "share", 0.012, 0.24),
    FactorSeed("P_hl_magnet", "P", "链上清算磁力偏向", "C", "same", "sign", 0.2227, 0.2227),
    FactorSeed("P_hl_trap_skew", "P", "链上被套偏斜", "C", "same", "sign", 0.5277, 0.5277),
    FactorSeed(
        "P_hl_smart_chg",
        "P",
        "常盈利地址净加仓 24h",
        "C",
        "same",
        "btc",
        186.4,
        None,
        reason="short_baseline",
        baseline_n=54,
    ),
    FactorSeed(
        "P_hl_whale_chg",
        "P",
        "巨鲸净加仓 24h",
        "C",
        "same",
        "btc",
        -412.0,
        None,
        reason="short_baseline",
        baseline_n=54,
    ),
    FactorSeed(
        "P_cex_lots_skew",
        "P",
        "交易所批次偏向",
        "C",
        "same",
        "sign",
        0.1221,
        0.1221,
        coverage=0.6667,
    ),
    FactorSeed("P_hl_coverage", "P", "链上持仓覆盖率", "C", "same", "pct", 79.08, 0.7908),
    FactorSeed("O_dvol_pct", "O", "DVOL 1年分位", "A", "same", "pctile", 38.0, -0.24),
    FactorSeed(
        "O_dvol_chg_24h",
        "O",
        "DVOL 变化 24h",
        "A",
        "same",
        "points",
        0.62,
        0.11,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed(
        "O_rv_iv",
        "O",
        "已实现 ÷ 隐含波动",
        "A",
        "same",
        "ratio",
        0.81,
        -0.22,
        baseline_n=2190,
        seed_share=0.83,
    ),
    FactorSeed("O_maxpain_pull", "O", "最大痛点吸引", "C", "same", "sign", -0.178, -0.178),
    FactorSeed("O_flip_dist_atr", "O", "距 Gamma 翻转价", "C", "same", "atr", 0.5631, 0.1877),
    FactorSeed("O_gex_norm", "O", "净 GEX（归一）", "C", "same", "x", 0.41, 0.1367),
    FactorSeed(
        "O_skew_25d_7d",
        "O",
        "25Δ 偏度 7日",
        "C",
        "same",
        "points",
        2.37,
        None,
        reason="short_baseline",
        baseline_n=126,
    ),
    FactorSeed(
        "O_pc_ratio_oi",
        "O",
        "持仓 P/C",
        "C",
        "same",
        "ratio",
        0.62,
        None,
        reason="short_baseline",
        baseline_n=126,
    ),
    FactorSeed("V_mkt24h", "V", "全市场量能 24h", "A", "same", "x", 1.17, 0.1429),
    FactorSeed(
        "V_atr_pct_4h",
        "V",
        "4H ATR ÷ 价格",
        "A",
        "same",
        "pct",
        0.989,
        -0.14,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed("V_rv_ratio", "V", "波动 24h ÷ 7日", "A", "same", "x", 0.92, -0.0759),
    FactorSeed("V_vol_rel_4h", "V", "相对量能 4h", "A", "same", "x", 1.31, 0.2458),
    FactorSeed(
        "V_range_compress",
        "V",
        "24h 振幅 ÷ ATR",
        "A",
        "same",
        "atr",
        1.94,
        -0.4,
        baseline_n=540,
        seed_share=0.3,
    ),
    FactorSeed("V_liq_burst", "V", "强平放量 1h", "C", "same", "x", 0.74, -0.2741),
    FactorSeed("S_ma55_dist", "S", "距日线 MA55", "A", "same", "pct", 3.78, 0.189),
    FactorSeed("S_mom_24h", "S", "动量 24h", "A", "same", "z", 1.46, 0.4867),
    FactorSeed("S_mom_7d", "S", "动量 7日", "A", "same", "z", 2.31, 0.77),
    FactorSeed(
        "S_va_pos", "S", "上周价值区位置", "B", "proxy", "category", None, None, cat="above"
    ),
    FactorSeed("S_naked_poc_pull", "S", "裸 POC 吸引", "B", "proxy", "sign", 0.21, 0.21),
    FactorSeed("S_range_pos_4h", "S", "4H 箱内位置", "A", "same", "pctile", 57.59, 0.1518),
    FactorSeed("S_box_age_rel", "S", "4H 箱龄 ÷ 中位", "A", "same", "x", 1.2273, 0.1864),
    FactorSeed("S_pivot_leg", "S", "中级拐点回撤进度", "A", "same", "sign", -0.2336, -0.2336),
    FactorSeed("S_div_active", "S", "未过期背离方向", "A", "same", "sign", -1.0, -1.0),
    FactorSeed(
        "S_breakout_state", "S", "4H 破位状态", "B", "same", "category", None, None, cat="none"
    ),
    FactorSeed("S_wave_phase", "S", "波段阶段", "B", "same", "category", None, None, cat="mature"),
    FactorSeed(
        "E_stable_chg_7d",
        "E",
        "稳定币市值 7日",
        "A",
        "same",
        "pct",
        0.42,
        0.55,
        baseline_n=2190,
        seed_share=0.83,
    ),
    FactorSeed(
        "E_btc_qqq", "E", "BTC 相对纳指 7日", "B", "same", "pp", None, None, reason="not_connected"
    ),
    FactorSeed(
        "E_onchain_nrpl",
        "E",
        "链上净实现盈亏",
        "A",
        "same",
        "x",
        None,
        None,
        reason="not_connected",
    ),
    FactorSeed(
        "E_onchain_cdd", "E", "链上 CDD", "A", "same", "points", None, None, reason="not_connected"
    ),
    FactorSeed(
        "E_event_window",
        "E",
        "宏观事件窗口",
        "C",
        "same",
        "category",
        None,
        None,
        reason="not_connected",
    ),
)
