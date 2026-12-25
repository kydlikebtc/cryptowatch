"""P2 结构计算器的状态类型（地基阶段定稿，**不许改字段**）。

状态全部是 frozen dataclass、序列一律 tuple；计算器是纯函数：
`step(state, bars, …) -> (新状态, 输出)`，旧状态不被修改。
状态可序列化成 JSON（`market.calc.state_codec` 的 `dump_state` / `load_state`），以便落库
（`Store.save_calc_state`）、重启恢复与历史回放核对：同样的输入序列必然得到逐字节相同的状态 JSON。

`cursor_ms` 约定（所有状态通用）：已处理的最后一根 K 线的 `open_ms`；初始为 `NO_CURSOR`（-1）。
计算器每次只处理 `open_ms > cursor_ms` 的条，所以对同一批数据重复调用是幂等的。
时间一律 UTC 毫秒；价格美元；方向 1 向上 / -1 向下 / 0 无。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from contract import PhaseCode, PivotKind, PivotLevelName, PivotTimeframe, RangeTimeframe, VolTag
from market.domain import Venue
from market.domain_p2 import Divergence, Timeframe, Trap

__all__ = [
    "NO_CURSOR",
    "STATE_TYPES",
    "AtrState",
    "Box",
    "BreakoutState",
    "BreakoutTrack",
    "ClosedBox",
    "DivergenceState",
    "Pivot",
    "RangeState",
    "TrapState",
    "WaveSeg",
    "WaveState",
    "ZigzagState",
]

NO_CURSOR: Final = -1
_HOUR_MS: Final = 3_600_000


@dataclass(frozen=True, slots=True)
class AtrState:
    """增量 Wilder ATR（与 `kpi.wilder_atr` 同口径）。

    Attributes:
        period: 周期（规则 `atr_period`，14）。
        count: 已消费的 TR 个数（第一根 K 线没有前收，不产生 TR）。
        prev_close: 上一根 K 线的收盘价；还没喂过为 None。
        tr_sum: 前 `period` 个 TR 的累计和（只在 `count ≤ period` 时有意义）。
        value: 当前 ATR，美元；`count < period` 时为 None。
    """

    period: int
    count: int = 0
    prev_close: float | None = None
    tr_sum: float = 0.0
    value: float | None = None


@dataclass(frozen=True, slots=True)
class Box:
    """一个进行中的箱体。

    Attributes:
        start_ms: 箱体第一根 K 线的开盘时刻。
        formed_ms: 箱体成立时刻 = 满足条件的第 `min_bars` 根 K 线的收盘时刻。
        high / low: 上下沿（成立时那 `min_bars` 根的最高 / 最低；之后不外扩）。
        atr: 成立时的 ATR14（`width_atr` 的分母）。
    """

    start_ms: int
    formed_ms: int
    high: float
    low: float
    atr: float

    @property
    def width(self) -> float:
        """箱宽 = high − low。"""
        return self.high - self.low

    @property
    def mid(self) -> float:
        """中轴。"""
        return (self.high + self.low) / 2


@dataclass(frozen=True, slots=True)
class ClosedBox:
    """一个已被破位的箱体。

    Attributes:
        start_ms / formed_ms / high / low / atr: 同 `Box`。
        end_ms: 破位那根 K 线的收盘时刻（箱体结束时刻、破位确认时刻）。
        exit_dir: 破位方向，1 向上 / -1 向下。
        break_open_ms: 破位那根 K 线的开盘时刻。
        break_close: 破位那根 K 线的收盘价。
        break_vol: 破位那根 K 线的成交量，标的币数量。
    """

    start_ms: int
    formed_ms: int
    end_ms: int
    high: float
    low: float
    atr: float
    exit_dir: Literal[1, -1]
    break_open_ms: int
    break_close: float
    break_vol: float

    @property
    def width(self) -> float:
        """箱宽 = high − low。"""
        return self.high - self.low

    @property
    def duration_h(self) -> float:
        """持续小时数 = (end_ms − start_ms) ÷ 1 小时。"""
        return (self.end_ms - self.start_ms) / _HOUR_MS


@dataclass(frozen=True, slots=True)
class RangeState:
    """动态箱体计算器的状态（每个周期一份）。

    Attributes:
        timeframe: "4h" | "1h"。
        cursor_ms: 见模块文档。
        atr: 该周期的增量 ATR。
        active: 进行中的箱体；没有为 None。
        closed: 已结束的箱体，按 `end_ms` 升序，最多保留规则 `range.history_max` 个
            （最后一个即 `prev_range`；持续时间分布由它们统计）。
        last_close: 最近处理的那根 K 线的收盘价；还没处理过为 None。
    """

    timeframe: RangeTimeframe
    cursor_ms: int
    atr: AtrState
    active: Box | None = None
    closed: tuple[ClosedBox, ...] = ()
    last_close: float | None = None


@dataclass(frozen=True, slots=True)
class BreakoutTrack:
    """一次破位的跟踪记录（规格 3.2）。

    Attributes:
        timeframe: 所属周期。
        box_start_ms: 被破位箱体的 `start_ms`（与 `ClosedBox` 对应）。
        high / low: 被破位箱体的上下沿。
        dir: 破位方向。
        brk_px / tp1 / tp2: 破位确认位与两个目标位（`_levels.breakout_levels`）。
        brk_ms: 破位那根 K 线的收盘时刻。
        break_close: 破位那根 K 线的收盘价。
        vol_rel / vol_tag: 破位那根成交量 ÷ 同周期 30 日均量及其分档；基线不足两者为 None。
        extreme_px: 破位后顺向到过的最远价（向上取各根最高、向下取各根最低），含破位那根。
        tp1_hit_ms / tp2_hit_ms: 首次触及目标位的那根 K 线的收盘时刻；未命中为 None。
        failed_ms: 首次收盘回到箱内（[low, high]）的那根 K 线的收盘时刻；未失败为 None。
        ended_ms: 跟踪结束时刻（新箱体成立，或超过规则 `breakout.track_h`；开关
            `breakout.track_with_new_box` 打开时新箱体成立不算）；跟踪中为 None。
        tp1_on_break_bar: 破位那根 K 线自己就越过了 TP1。与 `tp1_hit_ms` 分开记：开关
            `breakout.count_from_next_bar` 打开时那一下不算命中，但事实照样要写明。
    """

    timeframe: RangeTimeframe
    box_start_ms: int
    high: float
    low: float
    dir: Literal[1, -1]
    brk_px: float
    tp1: float
    tp2: float
    brk_ms: int
    break_close: float
    vol_rel: float | None
    vol_tag: VolTag | None
    extreme_px: float
    tp1_hit_ms: int | None = None
    tp2_hit_ms: int | None = None
    failed_ms: int | None = None
    ended_ms: int | None = None
    tp1_on_break_bar: bool = False


@dataclass(frozen=True, slots=True)
class BreakoutState:
    """破位跟踪计算器的状态（每个周期一份）。

    Attributes:
        active: 跟踪中的破位；不在破位后流程中为 None。
        past: 已结束的跟踪，按 `brk_ms` 升序，最多保留规则 `breakout.history_max` 个。
    """

    timeframe: RangeTimeframe
    cursor_ms: int
    active: BreakoutTrack | None = None
    past: tuple[BreakoutTrack, ...] = ()


@dataclass(frozen=True, slots=True)
class WaveSeg:
    """波段历程里的一段。

    Attributes:
        phase_code: 阶段代码。
        dir: 阶段 1–2 为 0，阶段 3–6 为破位方向。
        start_ms / start_px: 进入该阶段的时刻（对应 4H K 线的收盘时刻）与那一刻的收盘价。
        end_ms / end_px: 离开该阶段的时刻与收盘价；进行中的段两者为 None。
    """

    phase_code: PhaseCode
    dir: Literal[1, -1, 0]
    start_ms: int
    start_px: float
    end_ms: int | None = None
    end_px: float | None = None


@dataclass(frozen=True, slots=True)
class WaveState:
    """波段计算器的状态（只基于 4H）。

    Attributes:
        current: 进行中的段；null 阶段（等待新箱体）为 None。
        history: 已结束的段，按 `start_ms` 升序，最多保留规则 `wave.history_max`（30）段。
    """

    cursor_ms: int
    current: WaveSeg | None = None
    history: tuple[WaveSeg, ...] = ()


@dataclass(frozen=True, slots=True)
class Pivot:
    """一个已确认拐点（字段含义同契约 `PivotPoint`）。"""

    kind: PivotKind
    price: float
    extreme_ms: int
    confirmed_ms: int
    swing_pct: float | None
    swing_atr: float | None


@dataclass(frozen=True, slots=True)
class ZigzagState:
    """ZigZag 计算器的状态（每级一份）。

    Attributes:
        level / timeframe: 小 4h / 中 1d / 大 1w。
        atr: 该周期的增量 ATR（波动单位）。
        leg: 当前腿的方向：1 = 上行腿（在找高点，`ext_*` 是候选高点），-1 = 下行腿，
            0 = 尚未定向（K 线不足，或还没出现过 ≥ N × ATR 的摆动）。
        ext_px / ext_ms: 当前未确认极值的价格与所在 K 线的开盘时刻；没有为 None。
        last_close: 最近处理的那根 K 线的收盘价（未确认极值的回撤倍数用）。
        confirmed: 已确认拐点，按 `confirmed_ms` 升序、高低交替，最多保留规则
            `pivots.history_max` 个。
    """

    level: PivotLevelName
    timeframe: PivotTimeframe
    cursor_ms: int
    atr: AtrState
    leg: Literal[1, -1, 0] = 0
    ext_px: float | None = None
    ext_ms: int | None = None
    last_close: float | None = None
    confirmed: tuple[Pivot, ...] = ()


@dataclass(frozen=True, slots=True)
class DivergenceState:
    """CVD 背离计算器的状态（1H）。

    Attributes:
        timeframe: 运行周期（规则 `divergence.timeframe`，"1h"）。
        cvd: 截至 `cursor_ms` 那根 K 线收盘的累计 CVD，标的币数量（自计算器起算点累计，
            只有相对值有意义；缺买卖量的条按 0 计并使跨越它的比较失效）。
        open: 仍可能改判的背离（tentative / pending），按 `detected_ms` 升序。
        closed: 已改判为 confirmed / expired 的背离，按 `detected_ms` 升序，
            保留到 `verdict_ms` 之后规则 `divergence.keep_h` 小时。
    """

    timeframe: Timeframe
    cursor_ms: int
    cvd: float = 0.0
    open: tuple[Divergence, ...] = ()
    closed: tuple[Divergence, ...] = ()


@dataclass(frozen=True, slots=True)
class TrapState:
    """套单识别计算器的状态（每个场所一份，4H）。

    Attributes:
        venue: 场所。
        open: 跟踪期内的套单（status 不是 archived），按 `entry_ms` 升序。
        archived: 已归档的套单，按 `entry_ms` 升序，最多保留规则 `traps.history_max` 个。
    """

    venue: Venue
    cursor_ms: int
    open: tuple[Trap, ...] = ()
    archived: tuple[Trap, ...] = ()


STATE_TYPES: Final[tuple[type, ...]] = (
    RangeState, BreakoutState, WaveState, ZigzagState, DivergenceState, TrapState,
)  # fmt: skip
"""可以落库的顶层状态类型。"""
