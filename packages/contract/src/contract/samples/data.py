"""样例原始数据：虚构币种的候选行与信号行（手工编排，覆盖全部阶段与双所标签）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from contract.base import Exchange, StageCode

GENERATED_MS: Final = 1_797_674_400_000
"""样例生成时刻：2026-12-19T10:00:00Z。"""

CADENCE_S: Final = 600


@dataclass(frozen=True, slots=True)
class CandidateSeed:
    """一行候选的原始输入与手工核对过的评分结果。"""

    exchange: Exchange
    sym: str
    price: float
    chg_4h_pct: float | None
    chg_24h_pct: float
    vol_24h_m: float
    oi_m: float | None
    doi_24h_pct: float | None
    doi_48h_pct: float | None
    has_spot: bool
    fr_int_h: int | None
    funding_pct: float | None
    basis_pct: float | None
    top_ls: float | None
    glb_ls: float | None
    taker_bs: float | None
    dd_7d_pct: float | None
    max_3d_30d_pct: float | None
    factors: tuple[int, int, int, int, int, int]
    stage: StageCode


Bench = Literal["both", "btc", "none"]


@dataclass(frozen=True, slots=True)
class SignalSeed:
    """一条信号：`age_min` 是距样例生成时刻的分钟数，`outcomes` 按窗口从短到长只列已回填的。

    `prev` 是触发前的阶段（None = 首次见到该合约）；`given_up_h` 是已放弃回填的窗口；`bench` 是
    归因时取到了哪些同期基准：两种都有、只有 BTC、都没有（基准上线之前回填的）。
    """

    exchange: Exchange
    sym: str
    stage: StageCode
    score: int
    price: float
    age_min: int
    outcomes: tuple[tuple[float, float, float], ...] = ()
    prev: StageCode | None = None
    given_up_h: tuple[int, ...] = ()
    bench: Bench = "both"


_B: Final[Exchange] = "binance"
_O: Final[Exchange] = "okx"

# fmt: off
CANDIDATES: Final[tuple[CandidateSeed, ...]] = (
    CandidateSeed(_B, "ZEPH", 0.4821, 12.1, 58.4, 412.5, 31.2, 96.3, 142.0, False, 4, -0.182, -0.52,
                  1.92, 0.88, 1.21, -3.2, 112.5, (32, 10, 26, 18, 12, 10), "PUMPING"),
    CandidateSeed(_O, "ZEPH", 0.4817, 11.8, 56.9, 188.3, 14.6, 88.1, 120.4, False, 4, -0.141, -0.47,
                  1.75, 0.91, 1.15, -3.4, 111.9, (32, 10, 26, 18, 12, 10), "PUMPING"),
    CandidateSeed(_B, "KRKN", 2.314, 6.4, 23.6, 96.4, 22.8, 44.2, 51.7, True, 4, -0.032, -0.12,
                  1.48, 1.05, 1.32, -6.1, 52.3, (12, 6, 20, 8, 6, 6), "IGNITE"),
    CandidateSeed(_O, "KRKN", 2.3125, 6.1, 22.9, 41.7, 9.3, 38.5, 47.0, True, 8, -0.008, -0.09,
                  1.36, 1.02, 1.27, -6.3, 51.8, (0, 6, 20, 6, 6, 6), "WATCH"),
    CandidateSeed(_B, "LUMO", 0.07315, 1.1, 4.2, 38.6, 12.4, 22.5, 31.0, False, 4, -0.021, -0.38,
                  1.62, 0.93, 1.08, -18.5, 48.0, (32, 6, 14, 12, 12, 12), "STEALTH"),
    CandidateSeed(_O, "LUMO", 0.07309, 0.9, 3.9, 17.2, 6.1, 18.0, 26.4, False, 4, -0.015, -0.36,
                  1.55, 0.94, 1.05, -18.9, 47.5, (32, 6, 14, 12, 12, 12), "STEALTH"),
    CandidateSeed(_B, "ORBX", 1.052, -2.3, -7.8, 64.9, 41.5, -12.4, -20.1, True, 8, -0.018, -0.05,
                  1.10, 1.21, 0.86, -32.6, 74.0, (0, 0, 0, 8, 0, 12), "WASHOUT"),
    CandidateSeed(_O, "ORBX", 1.0514, -2.5, -8.1, 22.3, 15.8, -9.8, -17.5, True, 8, -0.012, -0.04,
                  1.05, 1.18, 0.90, -33.0, 73.2, (0, 0, 0, 8, 0, 12), "WASHOUT"),
    CandidateSeed(_B, "VANTA", 12.84, 2.0, 9.5, 210.0, 88.0, 12.3, 21.0, True, 1, -0.006, -0.02,
                  1.40, 1.04, 1.02, -11.0, 30.0, (14, 0, 14, 6, 6, 6), "WATCH"),
    CandidateSeed(_O, "VANTA", 12.83, 1.8, 9.2, 95.0, 40.2, 11.0, 20.5, True, 1, 0.004, 0.01,
                  1.38, 1.03, 1.00, -11.2, 29.5, (14, 0, 14, 0, 6, 6), "WATCH"),
    CandidateSeed(_B, "PYRE", 0.009412, 18.9, 47.3, 156.0, 19.5, 61.0, 58.2, True, 8, 0.031, 0.08,
                  0.92, 1.35, 1.40, -1.0, 66.0, (0, 10, 20, 0, 0, 6), "PUMPING"),
    CandidateSeed(_O, "NIMB", 0.3344, 5.5, 15.8, 28.4, 7.9, 82.5, 64.0, False, 4, -0.058, -0.21,
                  1.20, 0.97, 1.18, -5.0, 38.0, (32, 6, 26, 14, 0, 0), "IGNITE"),
    CandidateSeed(_B, "QUILL", 0.1875, None, -2.4, 12.6, 4.4, 41.0, None, False, 4, -0.074, None,
                  None, None, None, -22.0, 85.0, (32, 6, 20, 14, 0, 16), "STEALTH"),
    CandidateSeed(_O, "HALO", 5.612, 0.4, 3.1, 33.0, 37.5, 2.0, -6.0, True, 8, 0.010, 0.03,
                  1.15, 1.02, 0.97, -28.4, 92.0, (0, 0, 0, 0, 0, 16), "WASHOUT"),
    CandidateSeed(_B, "EMBER", 0.845, 9.7, 31.2, 74.0, 28.0, 35.0, 29.0, True, 1, -0.26, -0.61,
                  2.05, 0.90, 1.50, -12.5, 58.0, (14, 6, 14, 18, 12, 12), "IGNITE"),
    # 与币安的 PYRE 只是代号相同，价差 137%，不是同一个币：不配对，进 unpaired。
    CandidateSeed(_O, "PYRE", 0.02231, -0.6, -4.0, 9.8, 3.1, 24.0, 9.0, False, 8, -0.004, -0.10,
                  1.10, 1.00, 0.95, -8.0, 20.0, (20, 6, 14, 0, 0, 0), "WATCH"),
)

WATCH_ENTERED_MIN: Final[dict[tuple[Exchange, str], int]] = {
    (_O, "KRKN"): 2_610, (_B, "VANTA"): 4_020, (_O, "VANTA"): 4_050,
}
"""没有信号的候选进入当前阶段的时刻（分钟前）；其余取最近一条同阶段信号的触发时刻，没有为 null。"""

SIGNALS: Final[tuple[SignalSeed, ...]] = (
    SignalSeed(_O, "ZEPH", "PUMPING", 100, 0.4349, 84, prev="IGNITE"),
    SignalSeed(_B, "ZEPH", "PUMPING", 100, 0.4352, 90, prev="IGNITE"),
    SignalSeed(_B, "EMBER", "IGNITE", 76, 0.812, 180, prev="STEALTH"),
    SignalSeed(_O, "NIMB", "IGNITE", 78, 0.319, 330, ((4.83, 7.21, -1.12),), "WATCH"),
    SignalSeed(_B, "QUILL", "STEALTH", 88, 0.1902, 540, ((-1.42, 2.10, -3.31),), "WATCH"),
    SignalSeed(_B, "KRKN", "IGNITE", 58, 2.105, 840, ((6.18, 9.93, -0.84),), "WATCH"),
    SignalSeed(_O, "LUMO", "STEALTH", 84, 0.0689, 1590, ((1.02, 2.35, -1.87), (5.95, 8.42, -2.60)),
               "WATCH"),
    SignalSeed(_B, "LUMO", "STEALTH", 84, 0.0688, 1620, ((0.87, 2.47, -2.03), (6.32, 8.72, -2.76)),
               "WATCH"),
    SignalSeed(_B, "ORBX", "WASHOUT", 20, 1.142, 1860,
               ((-2.10, 0.96, -4.47), (-7.88, 0.96, -10.25)), "WATCH"),
    SignalSeed(_O, "HALO", "WASHOUT", 16, 5.48, 3000,
               ((0.55, 1.82, -1.28), (-1.64, 2.92, -5.11), (2.41, 4.20, -5.11))),
    SignalSeed(_B, "PYRE", "PUMPING", 36, 0.00702, 3180,
               ((9.26, 15.38, -2.42), (21.37, 30.06, -2.42), (34.08, 41.60, -2.42)), "IGNITE"),
    SignalSeed(_B, "ZEPH", "IGNITE", 72, 0.2985, 4560,
               ((3.45, 6.10, -1.94), (12.83, 17.02, -1.94), (31.59, 38.86, -1.94),
                (45.80, 52.43, -1.94)), "STEALTH"),
    SignalSeed(_O, "TORQ", "STEALTH", 62, 1.905, 5880,
               ((-0.63, 1.31, -2.26), (-4.72, 1.31, -7.09), (-9.45, 1.31, -12.34)),
               given_up_h=(72,), bench="btc"),
    SignalSeed(_B, "EMBER", "STEALTH", 66, 0.612, 7200,
               ((1.96, 3.59, -0.82), (8.50, 11.27, -0.82), (14.38, 19.93, -0.82),
                (27.61, 33.99, -0.82)), "WATCH"),
    SignalSeed(_O, "ORBX", "WASHOUT", 22, 1.31, 8400,
               ((-1.07, 0.61, -3.05), (3.21, 5.50, -3.82), (-6.87, 5.50, -9.92),
                (-12.90, 5.50, -15.27)), "WATCH", bench="none"),
    SignalSeed(_B, "DRFT", "PUMPING", 44, 0.0531, 9000,
               ((-5.84, 3.01, -11.86), (-18.27, 3.01, -24.67), (-26.74, 3.01, -31.07),
                (-22.41, 3.01, -33.52)), bench="none"),
)
# fmt: on
