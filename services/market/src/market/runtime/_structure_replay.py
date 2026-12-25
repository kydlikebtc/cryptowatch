"""结构口径对照的回放：同一段历史、一份规则走一遍，记下箱体、破位、阶段、背离与哨兵事件。

走的是线上那个 `Runner` 与真实的计算器、哨兵引擎，只做两处与结果无关的裁剪，省下大半时间：

- **每小时一步**。箱体、破位、波段、背离都只在 1H / 4H 收盘时才变，15 分钟一步多出来的三步什么也
  不发生；
- **不算用不到的部分**：助推因子、拐点、套单都不影响箱体与破位，相应的哨兵规则也不求值，只留六条
  结构类规则；箱内成交量分布只用来写上下文行，规则求值用的是没补分布的快照，也不算。单轮与每小时的事件上限因此不会被别的规则占用，比线上多出极少数本来会被限掉的事件。

全程只在内存里：不写库、不发布、不推送、不读系统时钟。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from common.logging import get_logger
from contract import PIVOT_LEVELS, PhaseCode, PivotLevel, RangeTimeframe
from market.calc.states import BreakoutTrack, TrapState, ZigzagState
from market.calc.types_p2 import BoosterInputs, TrapCtx
from market.domain import Bar1m
from market.domain_p2 import BarAgg, Divergence, Trap
from market.p4._replay_rows import FrameSource, steps
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.frames import Frame
from market.runtime.p2.runner import Runner
from market.runtime.p2.states import P2States
from market.sentinel.registry import Registry
from market.sentinel.types import EngineCfg

__all__ = ["RULES_KEPT", "EventFact", "Facts", "lean_calcs", "lean_cfg", "replay_facts"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000

RULES_KEPT: Final = (
    "box_breakout", "breakout_failed", "target_hit", "wave_phase", "cvd_divergence",
    "divergence_confirmed",
)  # fmt: skip
"""对照里求值的六条哨兵规则：输出只由箱体、破位、波段与背离决定的那几条。"""


@dataclass(frozen=True, slots=True)
class EventFact:
    """一条哨兵事件里对照要用的几项。"""

    rule_id: str
    dir: Literal[1, -1, 0]
    ts_ms: int
    price: float | None
    dedup_key: str


@dataclass(frozen=True, slots=True)
class Facts:
    """一份规则走完一段历史的全部事实。

    Attributes:
        steps: 步数。
        boxes: 周期 → 成立过的箱体数（含结束时仍在进行的）。
        tracks: 全部破位跟踪，按（周期，破位时刻）排列，都是各自最后的样子。
        phases: 波段阶段 → 进入过几次。
        divergences: 全部背离，按出现时刻升序，都是各自最后的判定。
        events: 六条规则的事件，按产生顺序。
    """

    steps: int
    boxes: Mapping[RangeTimeframe, int]
    tracks: tuple[BreakoutTrack, ...]
    phases: Mapping[PhaseCode, int]
    divergences: tuple[Divergence, ...]
    events: tuple[EventFact, ...]


@dataclass(slots=True)
class _Collector:
    """逐步收集。状态里的历史有长度上限，几年的历史装不下，所以要边走边记。"""

    steps: int = 0
    boxes: set[tuple[RangeTimeframe, int]] = field(default_factory=set)
    tracks: dict[tuple[RangeTimeframe, int], BreakoutTrack] = field(default_factory=dict)
    phases: dict[int, PhaseCode] = field(default_factory=dict)
    divergences: dict[str, Divergence] = field(default_factory=dict)
    events: list[EventFact] = field(default_factory=list)

    def take(self, states: P2States) -> None:
        """一步最多处理每个周期一根新 K 线，所以只看各段历史的最后一项就不会漏。"""
        self.steps += 1
        for box in (states.box_4h, states.box_1h):
            timeframe, active = box.range.timeframe, box.range.active
            ended = [closed.start_ms for closed in box.range.closed[-1:]]
            current = [] if active is None else [active.start_ms]
            self.boxes.update((timeframe, start_ms) for start_ms in (*ended, *current))
            running = () if box.breakout.active is None else (box.breakout.active,)
            for track in (*box.breakout.past[-1:], *running):
                self.tracks[timeframe, track.brk_ms] = track
        wave = states.box_4h.wave
        if wave is not None:
            for seg in (*wave.history[-1:], *(() if wave.current is None else (wave.current,))):
                self.phases[seg.start_ms] = seg.phase_code
        for div in (*states.divergence.open, *states.divergence.closed):
            self.divergences[div.key] = div

    def facts(self) -> Facts:
        """收尾。"""
        return Facts(
            steps=self.steps,
            boxes=Counter(timeframe for timeframe, _ in self.boxes),
            tracks=tuple(self.tracks[key] for key in sorted(self.tracks)),
            phases=Counter(self.phases.values()),
            divergences=tuple(
                sorted(self.divergences.values(), key=lambda d: (d.detected_ms, d.key))
            ),
            events=tuple(self.events),
        )


def _no_bars(_start_ms: int) -> tuple[Bar1m, ...]:
    return ()


@dataclass(frozen=True, slots=True)
class _NoProfile:
    """同一份历史，只是不给算成交量分布的 1 分钟条（读它们占近期一节的八成时间）。"""

    source: FrameSource

    def frame(self, t_ms: int) -> Frame:
        """`t_ms` 时刻的输入视图。"""
        return replace(self.source.frame(t_ms), profile_bars=_no_bars)


def lean_calcs(calcs: Calcs, rules: StructureRules) -> Calcs:
    """换掉与箱体、破位、波段、背离无关的部分：助推因子、拐点、套单、上下文行。"""
    levels = {
        name: calcs.step_zigzag(calcs.init_zigzag(name, rules), (), rules)[1]
        for name in PIVOT_LEVELS
    }
    block = calcs.build_pivots_block([levels[name] for name in PIVOT_LEVELS], rules)

    def no_boosters(_inputs: BoosterInputs, _now_ms: int, _rules: StructureRules) -> tuple[()]:
        return ()

    def idle_traps(
        state: TrapState, bars: Sequence[BarAgg], _ctx: TrapCtx, _rules: StructureRules
    ) -> tuple[TrapState, tuple[Trap, ...]]:
        return replace(state, cursor_ms=bars[-1].open_ms), ()

    def idle_zigzag(
        state: ZigzagState, _bars: Sequence[BarAgg], _rules: StructureRules
    ) -> tuple[ZigzagState, PivotLevel]:
        return state, levels[state.level]

    kept = Registry(tuple(s for s in calcs.registry.specs if s.rule_id in RULES_KEPT))
    return replace(
        calcs, build_boosters=no_boosters, step_zigzag=idle_zigzag,
        build_pivots_block=lambda _levels, _rules: block, step_traps=idle_traps,
        context_line=lambda _snapshot: None, registry=kept,
    )  # fmt: skip


def lean_cfg(cfg: EngineCfg) -> EngineCfg:
    """只留六条规则的配置；去重、冷却与每小时上限照旧。"""
    return cfg.model_copy(update={"rules": {k: cfg.rules[k] for k in RULES_KEPT}})


def replay_facts(
    calcs: Calcs, rules: StructureRules, cfg: EngineCfg, symbol: str, source: FrameSource,
    times: range,
) -> Facts:  # fmt: skip
    """用 `rules` 把 `times` 走一遍。

    Args:
        calcs / cfg: 已经裁剪过的计算器与哨兵规则（`lean_calcs` / `lean_cfg`）。
        source: 任一时刻的输入视图；只给得出那一刻之前的数据。
        times: 步进时刻，间隔不得大于 1 小时（一步只能处理一根 1H）。

    Raises:
        ValueError: 步长大于 1 小时。
        Exception: 计算器或规则抛出的异常原样上抛：要么完整、要么失败。
    """
    if times.step > _HOUR_MS:
        raise ValueError(f"步长不能大于 1 小时: {times.step} 毫秒")
    runner, seen = Runner(calcs, rules, cfg, symbol), _Collector()
    for _, result in steps(runner, _NoProfile(source), times):
        seen.take(result.states)
        seen.events.extend(
            EventFact(e.rule_id, e.dir, e.ts_ms, e.price, e.dedup_key) for e in result.events
        )
    facts = seen.facts()
    _log.info(
        "structure_variant_replayed", rule_version=rules.rule_version, steps=facts.steps,
        boxes=dict(facts.boxes), breakouts=len(facts.tracks), phases=dict(facts.phases),
        divergences=len(facts.divergences), events=len(facts.events),
    )  # fmt: skip
    return facts
