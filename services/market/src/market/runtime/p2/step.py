"""把全部计算器推进到某一时刻：线上每轮、启动重建、停机补算、历史回放都只走这里。

分四部分，各自独立：结构（助推因子 → 4H / 1H 箱体、破位、波段）、拐点（三级）、背离、套单。
`isolate=True`（线上与重建）时某一部分抛异常只丢它自己——状态原地不动、输出为 None，下一轮重试；
`isolate=False`（历史回放）时异常直接抛出：回放要么完整、要么失败，不许悄悄少算一部分。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from common.logging import get_logger
from contract import PIVOT_LEVELS, Booster, PivotsBlock, RangeBlock, RangeInfo, WaveInfo
from market.calc import breakout as breakout_calc
from market.calc._bars import pending_bars
from market.calc.ended import EndedBreakout, newly_ended
from market.calc.states import TrapState
from market.calc.structure import BoxCtx, BoxStates
from market.calc.types_p2 import BoosterInputs, TrapCtx
from market.domain import MarketKind, Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Divergence, Timeframe, Trap
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.frames import DAY_MS, PERP, SPOT, Frame
from market.runtime.p2.states import P2States

__all__ = [
    "PART_DIVERGENCE",
    "PART_PIVOTS",
    "PART_STRUCTURE",
    "PART_TRAPS",
    "StepOutput",
    "Stepper",
    "without_traps",
]

_log = get_logger(__name__)

PART_STRUCTURE = "structure"
PART_PIVOTS = "pivots"
PART_DIVERGENCE = "divergence"
PART_TRAPS = "traps"
_BOOSTER_TF: Timeframe = "1h"


@dataclass(frozen=True, slots=True)
class StepOutput:
    """一步的全部计算器输出。某一部分失败（或被隔离）时对应字段为 None。

    Attributes:
        now_ms / price: 这一步的时刻与现价。
        range_4h / range_1h: 箱体视图，`breakout` 与 `prior_breakout` 已填，**不含**箱内成交量分布
            （`poc/vah/val` 为 None，由 `profile.with_profile` 另补）。
        wave: 波段视图。
        ended_breakouts: 这一步里结束的破位跟踪（4H 在前、1H 在后）及其最终视图；哨兵用它
            报出结束那根 K 线上才记下的 TP 命中 / 破位失败。
        pivots: 拐点块。
        divergences / traps: 背离与（各场所合并后的）套单。
        failed: 本步抛了异常的部分。
    """

    now_ms: int
    price: float | None
    range_4h: RangeInfo | None = None
    range_1h: RangeInfo | None = None
    wave: WaveInfo | None = None
    ended_breakouts: tuple[EndedBreakout, ...] = ()
    pivots: PivotsBlock | None = None
    divergences: tuple[Divergence, ...] | None = None
    traps: tuple[Trap, ...] | None = None
    failed: tuple[str, ...] = ()

    def range_block(self, rule_version: str) -> RangeBlock | None:
        """组装 range 块；结构部分没算出来为 None。"""
        if self.range_4h is None or self.range_1h is None or self.wave is None:
            return None
        return RangeBlock(
            range_4h=self.range_4h, range_1h=self.range_1h, wave=self.wave,
            rule_version=rule_version,
        )  # fmt: skip


def without_traps(out: StepOutput) -> StepOutput:
    """套单那一部分当作没算出来：状态缺着本该用上的未平仓量时，它的读数是错的，记成空着。"""
    failed = out.failed if PART_TRAPS in out.failed else (*out.failed, PART_TRAPS)
    return replace(out, traps=None, failed=failed)


_Part = Callable[[P2States, Frame, StepOutput], tuple[P2States, StepOutput]]


class Stepper:
    """逐步推进器。除助推因子的缓存外没有可变状态；计算器状态由调用方传入传出。"""

    def __init__(self, calcs: Calcs, rules: StructureRules) -> None:
        self._calcs = calcs
        self._rules = rules
        self._booster_key: tuple[int | None, ...] | None = None
        self._boosters: tuple[Booster, ...] = ()

    def step(self, states: P2States, frame: Frame, *, isolate: bool) -> tuple[P2States, StepOutput]:
        """把 `states` 推进到 `frame.now_ms`，返回新状态与输出。不改入参。"""
        out = StepOutput(now_ms=frame.now_ms, price=frame.price)
        parts: tuple[tuple[str, _Part], ...] = (
            (PART_STRUCTURE, self._structure),
            (PART_PIVOTS, self._pivots),
            (PART_DIVERGENCE, self._divergence),
            (PART_TRAPS, self._traps),
        )
        for name, part in parts:
            if not isolate:
                states, out = part(states, frame, out)
                continue
            try:
                states, out = part(states, frame, out)
            except Exception as exc:  # 一部分失败不许拖垮其余部分
                _log.exception(
                    "p2_part_failed", part=name, now_ms=frame.now_ms, error=type(exc).__name__
                )
                out = replace(out, failed=(*out.failed, name))
        return states, out

    # ------------------------------------------------------------ 结构
    def _booster_window(self, bars: Sequence[BarAgg], now_ms: int) -> tuple[BarAgg, ...]:
        """取数范围：当前整点往前 `base_days + 1` 天，再多一根 1H 条。

        按整点截而不是按此刻截：计算器以最后一根已收盘 1H 条的收盘时刻为右端、往前数满
        `base_days + 1` 天的小时格，整点后几分钟才跑到的那一轮不能把最早一格截掉，否则线上落库的
        值与按整点重算的值对不上。多留的一根给「刚过整点、最后一根还没到、右端落后一小时」的情况；
        用不上时计算器自己会忽略它。
        """
        bar_ms = TIMEFRAME_MS[_BOOSTER_TF]
        range_ms = round((self._rules.wave.boosters.base_days + 1) * DAY_MS)
        start_ms = now_ms // bar_ms * bar_ms - range_ms - bar_ms
        return tuple(bar for bar in bars if bar.open_ms >= start_ms)

    def _booster_series(self, frame: Frame) -> dict[tuple[Venue, MarketKind], tuple[BarAgg, ...]]:
        """助推因子用到的全部 1H 序列：主序列永续与现货、合成成交量的各所永续（顺序稳定）。"""
        rules, primary = self._rules, self._rules.primary
        keys: list[tuple[Venue, MarketKind]] = [
            (primary.venue, primary.market),
            (primary.venue, SPOT),
        ]
        keys.extend((venue, PERP) for venue in rules.wave.boosters.volume_venues)
        return {key: frame.bars(key[0], key[1], _BOOSTER_TF) for key in dict.fromkeys(keys)}

    def _build_boosters(self, frame: Frame) -> tuple[Booster, ...]:
        """助推因子只随 1H 收盘与 DVOL 更新而变：参与计算的各序列最新一根 1H 条与 DVOL 点都
        没变就沿用上次的。

        键里要带**每一条**输入序列的水位，不能只看主序列：整点那一轮现货或另两所的最后一分钟
        可能还没入库，各序列允许各自落后一根，晚到的那一根到了就得重算（评审 L-09）。
        """
        rules, primary = self._rules, self._rules.primary
        series = self._booster_series(frame)
        key = (
            *(bars[-1].open_ms if bars else None for bars in series.values()),
            None if frame.dvol is None else frame.dvol.ts_ms,
            len(frame.dvol_history),
        )
        if key == self._booster_key:
            return self._boosters
        now_ms = frame.now_ms
        volume = {
            venue: self._booster_window(series[(venue, PERP)], now_ms)
            for venue in rules.wave.boosters.volume_venues
        }
        inputs = BoosterInputs(
            perp_bars=self._booster_window(series[(primary.venue, primary.market)], now_ms),
            spot_bars=self._booster_window(series[(primary.venue, SPOT)], now_ms),
            volume_bars={venue: bars for venue, bars in volume.items() if bars},
            dvol=frame.dvol,
            dvol_history=frame.dvol_history,
        )
        boosters = tuple(self._calcs.build_boosters(inputs, now_ms, rules))
        self._booster_key, self._boosters = key, boosters
        _log.debug(
            "p2_boosters_built",
            now_ms=now_ms,
            last_1h_ms={
                f"{venue}.{market}": bars[-1].open_ms if bars else None
                for (venue, market), bars in series.items()
            },
            available=[b.id for b in boosters if b.available],
        )
        return boosters

    def _with_prior(self, info: RangeInfo, box: BoxStates, now_ms: int) -> RangeInfo:
        """新箱体旁边还有旧破位在跟踪时补上 `prior_breakout`；没有（或开关没开）原样返回。"""
        prior = breakout_calc.prior_breakout(box.breakout, box.range, now_ms, self._rules)
        return info if prior is None else info.model_copy(update={"prior_breakout": prior})

    def _structure(
        self, states: P2States, frame: Frame, out: StepOutput
    ) -> tuple[P2States, StepOutput]:
        rules, primary = self._rules, self._rules.primary
        boosters = self._build_boosters(frame)
        box_4h, out_4h = self._calcs.advance(
            states.box_4h,
            frame.bars(primary.venue, primary.market, "4h"),
            BoxCtx(frame.now_ms, frame.price, boosters),
            rules,
        )
        box_1h, out_1h = self._calcs.advance(
            states.box_1h,
            frame.bars(primary.venue, primary.market, "1h"),
            BoxCtx(frame.now_ms, frame.price),
            rules,
        )
        range_4h = self._with_prior(out_4h.range_info, box_4h, frame.now_ms)
        range_1h = self._with_prior(out_1h.range_info, box_1h, frame.now_ms)
        ended = (
            *newly_ended(states.box_4h.breakout, box_4h.breakout, rules),
            *newly_ended(states.box_1h.breakout, box_1h.breakout, rules),
        )
        out = replace(
            out,
            range_4h=range_4h,
            range_1h=range_1h,
            wave=out_4h.wave,
            ended_breakouts=ended,
        )
        return replace(states, box_4h=box_4h, box_1h=box_1h), out

    # ------------------------------------------------------------ 拐点
    def _pivots(
        self, states: P2States, frame: Frame, out: StepOutput
    ) -> tuple[P2States, StepOutput]:
        rules, primary = self._rules, self._rules.primary
        by_level = {state.level: state for state in states.zigzag}
        new_states, levels = [], []
        for name in PIVOT_LEVELS:
            state = by_level[name]
            bars = frame.bars(primary.venue, primary.market, state.timeframe)
            new_state, level = self._calcs.step_zigzag(state, bars, rules)
            new_states.append(new_state)
            levels.append(level)
        block = self._calcs.build_pivots_block(levels, rules)
        return replace(states, zigzag=tuple(new_states)), replace(out, pivots=block)

    # ------------------------------------------------------------ 背离与套单
    def _traps_for(self, state: TrapState, frame: Frame) -> tuple[TrapState, tuple[Trap, ...]]:
        """一个场所的套单。没有新收盘的 K 线时不调用计算器（它也只会原样返回 `state.open`），

        省掉每轮读一遍 30 天 OI 快照。
        """
        cfg = self._rules.traps
        bars = frame.bars(state.venue, PERP, cfg.timeframe)
        if not pending_bars(bars, state.cursor_ms):
            return state, state.open
        ctx = TrapCtx(
            oi=frame.oi(state.venue), spot_bars=frame.bars(cfg.spot_venue, SPOT, cfg.timeframe)
        )
        return self._calcs.step_traps(state, bars, ctx, self._rules)

    def _divergence(
        self, states: P2States, frame: Frame, out: StepOutput
    ) -> tuple[P2States, StepOutput]:
        rules, primary = self._rules, self._rules.primary
        state, found = self._calcs.step_divergence(
            states.divergence,
            frame.bars(primary.venue, primary.market, rules.divergence.timeframe),
            rules,
        )
        return replace(states, divergence=state), replace(out, divergences=tuple(found))

    def _traps(
        self, states: P2States, frame: Frame, out: StepOutput
    ) -> tuple[P2States, StepOutput]:
        trap_states: list[TrapState] = []
        traps: list[Trap] = []
        for state in states.traps:
            new_state, found = self._traps_for(state, frame)
            trap_states.append(new_state)
            traps.extend(found)
        merged = tuple(sorted(traps, key=lambda trap: (trap.entry_ms, trap.venue)))
        return replace(states, traps=tuple(trap_states)), replace(out, traps=merged)
