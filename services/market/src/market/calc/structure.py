"""箱体 → 破位 → 波段的逐根驱动（P2 规格 3.1–3.3）。本模块是已实现的胶水，不是桩。

`breakout.step` 依赖同一根 K 线处理完之后的箱体状态，`wave.step` 又依赖两者，所以一次补多根
（首次启动、重启后补缺、历史回放）时不能各自一口气跑完，必须**逐根**依次调用三者。
`advance` 封装了这个顺序；线上与回放都只通过它推进箱体 / 破位 / 波段，保证两边走同一条路径。

中间各根用「那根 K 线的收盘时刻 / 收盘价」作当前时刻与现价（因此不含任何未来数据），最后再用
调用方给的 `now_ms` / `price` 刷新一次视图。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from common.logging import get_logger
from contract import Booster, RangeInfo, WaveInfo
from market.calc import breakout as breakout_calc
from market.calc import range as range_calc
from market.calc import wave as wave_calc
from market.calc._bars import pending_bars
from market.calc.states import BreakoutState, RangeState, WaveState
from market.calc.types_p2 import BreakoutCtx, RangeCtx, WaveCtx
from market.domain_p2 import BarAgg
from market.rules.structure_model import StructureRules

__all__ = ["BoxCtx", "BoxOutput", "BoxStates", "advance", "init_states"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BoxStates:
    """一个周期的箱体 / 破位状态；4H 另带波段状态（1H 的 `wave` 为 None）。"""

    range: RangeState
    breakout: BreakoutState
    wave: WaveState | None = None


@dataclass(frozen=True, slots=True)
class BoxCtx:
    """`advance` 的上下文。

    Attributes:
        now_ms: 当前时刻（线上为本轮时刻，回放为步进时刻）。
        price: 现价；取不到为 None。
        boosters: 本轮助推因子（只有带波段的 4H 用得到；1H 传空）。
    """

    now_ms: int
    price: float | None
    boosters: Sequence[Booster] = ()


@dataclass(frozen=True, slots=True)
class BoxOutput:
    """`advance` 的输出。

    Attributes:
        range_info: 箱体视图，`breakout` 已填好；`poc / vah / val` 仍为 None，
            由调用方算出箱内成交量分布后用 `range.attach_profile` 补上。
        wave: 波段视图；`states.wave` 为 None（1H）时为 None。
    """

    range_info: RangeInfo
    wave: WaveInfo | None


def init_states(timeframe: str, rules: StructureRules) -> BoxStates:
    """某周期的空状态；"4h" 带波段，"1h" 不带。

    Raises:
        ValueError: 周期不是 "4h" / "1h"。
    """
    if timeframe == "4h":
        return BoxStates(
            range_calc.init_state("4h", rules),
            breakout_calc.init_state("4h"),
            wave_calc.init_state(),
        )
    if timeframe == "1h":
        return BoxStates(range_calc.init_state("1h", rules), breakout_calc.init_state("1h"))
    raise ValueError(f"箱体只跑 4h / 1h: {timeframe}")


def _one(
    states: BoxStates, seen: Sequence[BarAgg], ctx: BoxCtx, rules: StructureRules
) -> tuple[BoxStates, BoxOutput]:
    range_state, info = range_calc.step(states.range, seen, RangeCtx(ctx.now_ms, ctx.price), rules)
    breakout_state, brk = breakout_calc.step(
        states.breakout, seen, BreakoutCtx(ctx.now_ms, range_state), rules
    )
    info = info.model_copy(update={"breakout": brk})
    if states.wave is None:
        return BoxStates(range_state, breakout_state), BoxOutput(info, None)
    wave_ctx = WaveCtx(ctx.now_ms, range_state, breakout_state, brk, tuple(ctx.boosters))
    wave_state, wave_info = wave_calc.step(states.wave, seen, wave_ctx, rules)
    return BoxStates(range_state, breakout_state, wave_state), BoxOutput(info, wave_info)


def advance(
    states: BoxStates, bars: Sequence[BarAgg], ctx: BoxCtx, rules: StructureRules
) -> tuple[BoxStates, BoxOutput]:
    """把一个周期的箱体 / 破位（/ 波段）状态推进到 `bars` 的最后一根，并给出当前视图。

    Args:
        states: 上一状态（不被修改）。三个状态的 `cursor_ms` 应当相同（都由本函数推进）。
        bars: 该周期主场所全部可用的已收盘聚合条，升序。
        ctx: 当前时刻、现价、助推因子。
        rules: 结构规则。

    Returns:
        `(新状态, 输出)`。没有新 K 线时状态不变，只按 `ctx` 刷新视图。
        从空状态对全部历史调用一次即「从零重建」。
    """
    pending = pending_bars(bars, states.range.cursor_ms)
    first_new = len(bars) - len(pending)
    for offset, bar in enumerate(pending[:-1]):
        seen = bars[: first_new + offset + 1]
        states, _ = _one(states, seen, BoxCtx(bar.close_ms, bar.close, ctx.boosters), rules)
    if len(pending) > 1:
        _log.info(
            "structure_catch_up",
            timeframe=states.range.timeframe,
            bars=len(pending),
            from_ms=pending[0].open_ms,
            to_ms=pending[-1].open_ms,
        )
    return _one(states, bars, ctx, rules)
