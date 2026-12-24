"""P2 计算器的上下文与输入打包类型（地基阶段定稿，不许改字段）。全部 frozen；序列按时间升序。

「上下文」是计算器在 K 线序列与自身状态之外还需要的东西：当前时刻、现价、上游计算器的状态等。
计算器不碰时钟，时刻一律由这里的 `now_ms` 传入。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from contract import Booster, Breakout, PivotsBlock, RangeBlock
from market.calc.states import BreakoutState, BreakoutTrack, RangeState
from market.domain import DvolPoint, OiSnap
from market.domain_p2 import BarAgg, Divergence, Trap
from market.rules.structure_model import BreakoutRules, LadderP2Rules

__all__ = [
    "BoosterInputs",
    "BreakoutCtx",
    "LadderExtras",
    "RangeCtx",
    "TrapCtx",
    "WaveCtx",
]


@dataclass(frozen=True, slots=True)
class RangeCtx:
    """`range.step` 的上下文。

    Attributes:
        now_ms: 当前时刻（`age_h` / `wait_h` 的右端点）；不早于最后一根 K 线的收盘时刻。
        price: 现价（`pos_range_pct` 与 `dev_state` 用）；取不到为 None。
    """

    now_ms: int
    price: float | None


@dataclass(frozen=True, slots=True)
class BreakoutCtx:
    """`breakout.step` 的上下文。

    Attributes:
        now_ms: 当前时刻（`age_h`、黄金窗口用）。
        range_state: **同一周期、已处理到同一根 K 线**的箱体状态（`range.step` 刚返回的那个）。
            破位由它的 `closed[-1]` 给出；新箱体成立由它的 `active` 给出。
    """

    now_ms: int
    range_state: RangeState


@dataclass(frozen=True, slots=True)
class WaveCtx:
    """`wave.step` 的上下文（只基于 4H）。

    Attributes:
        now_ms: 当前时刻。
        range_state / breakout_state: 4H 的箱体与破位状态，都已处理到与 `bars` 相同的最后一根。
        breakout: 4H 当前破位的契约视图（`breakout.step` 的输出），原样进 `WaveInfo.breakout`。
        boosters: 本轮的助推因子（`wave.build_boosters` 的输出），原样进 `WaveInfo.boosters`。
    """

    now_ms: int
    range_state: RangeState
    breakout_state: BreakoutState
    breakout: Breakout | None
    boosters: Sequence[Booster]


@dataclass(frozen=True, slots=True)
class BoosterInputs:
    """`wave.build_boosters` 的输入。全部已收盘 1H 聚合条，覆盖当前整点之前 `boosters.base_days + 1`
    天再加一根（最后一根可能还没到，窗口右端允许落后一小时）。

    Attributes:
        perp_bars: 主场所永续 1H 条（带买卖量）：`F_zperp_24h` / `F_zperp_7d`。
        spot_bars: 主场所现货 1H 条（带买卖量）：`F_spot_perp24`（现货 z − 永续 z）。
        volume_bars: 场所名 → 该所永续 1H 条：`V_mkt24h`（三所合成 24h 成交量 ÷ 30 日均值）。
            某所没数据就不放这个键。
        dvol: 最新 DVOL 点；没有或过旧为 None。
        dvol_history: 近 `boosters.dvol_days` 天的 DVOL 点，升序：`O_dvol_pct`。
    """

    perp_bars: Sequence[BarAgg]
    spot_bars: Sequence[BarAgg]
    volume_bars: Mapping[str, Sequence[BarAgg]]
    dvol: DvolPoint | None
    dvol_history: Sequence[DvolPoint]


@dataclass(frozen=True, slots=True)
class TrapCtx:
    """`traps.step` 的上下文（每个场所一份）。

    Attributes:
        oi: 该所近 `traps.oi_base_days` 天（加一根 K 线的余量）的 OI 快照，升序。
            K 线开 / 收盘时刻的 OI 取时间上最近、偏差不超过 `oi_tolerance_min` 的快照，取不到则
            该根不参与（既不触发也不进分位样本）。
        spot_bars: `traps.spot_venue` 现货的同周期聚合条（带买卖量），升序：强度用。
    """

    oi: Sequence[OiSnap]
    spot_bars: Sequence[BarAgg]


@dataclass(frozen=True, slots=True)
class LadderExtras:
    """`ladder.build_ladder_block` 的 P2 输入（梯度图 1.1 的新条目）。

    Attributes:
        now_ms: 当前时刻（裁掉过旧的已发生条目用）。
        range_block: 本轮的 range 块：`upcoming` 的 `range` 类别（有箱体的周期出上沿 / VAH / POC /
            VAL / 下沿、上下破位确认位、两个方向的 TP1 / TP2；破位后的周期出还没命中的 TP1 / TP2）。
        pivots: 最近一次的 pivots 块：`past` 的 `pivot` 类别（同价位多级出现时只留最大一级）。
        breakouts: 4H 与 1H 的破位跟踪记录（进行中的与已结束的），按 `brk_ms` 升序：
            `past` 的 `breakout` 类别（破位确认位，以及已命中的 TP1 / TP2，时刻取 `tp*_hit_ms`）。
        divergences / traps: 背离与套单：`past` 的 `div_trap` 类别（背离取第二个极值价，
            套单取成本区中点并在 kv 里给出区间）。
        rules: 梯度图 P2 规则（类别、优先级、强度阈值、`view_pct`、已发生条目的最长保留时间）。
        breakout: 破位规则：箱内时两个方向的破位确认位与 TP1 / TP2 由它的三个系数算出
            （`_levels.breakout_levels`）。集成阶段补的字段——range 块在箱内时不带这些价位。
        rule_version: 结构规则文件的版本号，写进块的 `rule_version`（P5 规格 1.2 补的字段）。
    """

    now_ms: int
    range_block: RangeBlock | None
    pivots: PivotsBlock | None
    breakouts: Sequence[BreakoutTrack]
    divergences: Sequence[Divergence]
    traps: Sequence[Trap]
    rules: LadderP2Rules
    breakout: BreakoutRules
    rule_version: str
