"""P2 计算器与哨兵引擎的入口集合：运行时只通过 `Calcs` 调用它们。

真实实现由 `default_calcs()` 在装配时才导入；测试里换成自己的替身，不依赖真实计算器。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from contract import (
    Booster,
    PivotLevel,
    PivotLevelName,
    PivotsBlock,
    RangeInfo,
    SentinelEvent,
    SentinelsBlock,
    VpLevels,
)
from market.calc.states import DivergenceState, TrapState, ZigzagState
from market.calc.structure import BoxCtx, BoxOutput, BoxStates
from market.calc.types_p2 import BoosterInputs, TrapCtx
from market.domain import Bar1m, Venue
from market.domain_p2 import BarAgg, Divergence, Trap
from market.rules.structure_model import StructureRules
from market.sentinel.registry import Registry
from market.sentinel.types import Candidate, EngineCfg, Snapshot

__all__ = ["Calcs", "RunEngine", "default_calcs"]


class RunEngine(Protocol):
    """`sentinel.engine.run` 的形状（`context` 只能按关键字传）。"""

    def __call__(
        self,
        candidates: Sequence[Candidate],
        recent_events: Sequence[SentinelEvent],
        now_ms: int,
        cfg: EngineCfg,
        *,
        context: str | None = None,
    ) -> list[SentinelEvent]: ...


@dataclass(frozen=True, slots=True)
class Calcs:
    """一组纯函数入口（字段与地基阶段定稿的签名一一对应）。

    Attributes:
        init_box / advance: `calc.structure.init_states` / `advance`（箱体 → 破位 → 波段逐根驱动）。
        attach_profile / vp_levels: 箱内成交量分布（`calc.range.attach_profile`、
            `calc.vp.vp_levels`）。
        build_boosters: `calc.wave.build_boosters`。
        init_zigzag / step_zigzag / build_pivots_block: `calc.pivots`。
        init_divergence / step_divergence: `calc.divergence`。
        init_traps / step_traps: `calc.traps`。
        evaluate_rules / run_engine / build_sentinels_block: `sentinel.engine`。
        context_line: `sentinel.context.context_line`。
        registry: 规则注册表（回放用它列出因缺数据而跳过的规则）。
        macro_registry: 宏观哨兵那一组的注册表（另一份规则文件、另一个规则版本）；缺省为空。
    """

    init_box: Callable[[str, StructureRules], BoxStates]
    advance: Callable[
        [BoxStates, Sequence[BarAgg], BoxCtx, StructureRules], tuple[BoxStates, BoxOutput]
    ]
    attach_profile: Callable[[RangeInfo, VpLevels | None, float | None], RangeInfo]
    vp_levels: Callable[[Sequence[Bar1m], float, float, float | None], VpLevels | None]
    build_boosters: Callable[[BoosterInputs, int, StructureRules], tuple[Booster, ...]]
    init_zigzag: Callable[[PivotLevelName, StructureRules], ZigzagState]
    step_zigzag: Callable[
        [ZigzagState, Sequence[BarAgg], StructureRules], tuple[ZigzagState, PivotLevel]
    ]
    build_pivots_block: Callable[[Sequence[PivotLevel], StructureRules], PivotsBlock]
    init_divergence: Callable[[StructureRules], DivergenceState]
    step_divergence: Callable[
        [DivergenceState, Sequence[BarAgg], StructureRules],
        tuple[DivergenceState, tuple[Divergence, ...]],
    ]
    init_traps: Callable[[Venue], TrapState]
    step_traps: Callable[
        [TrapState, Sequence[BarAgg], TrapCtx, StructureRules], tuple[TrapState, tuple[Trap, ...]]
    ]
    evaluate_rules: Callable[[Snapshot, Snapshot | None, EngineCfg, Registry], list[Candidate]]
    run_engine: RunEngine
    build_sentinels_block: Callable[[Sequence[SentinelEvent], int, EngineCfg], SentinelsBlock]
    context_line: Callable[[Snapshot], str | None]
    registry: Registry
    macro_registry: Registry = field(default_factory=lambda: Registry(()))


def default_calcs() -> Calcs:
    """真实实现（延迟导入：回放夹具、`backfill` 等命令不需要加载它们）。

    Raises:
        market.sentinel.registry.RegistryError: 规则模块注册有误。
    """
    from market.calc import divergence, pivots, structure, traps, vp, wave
    from market.calc import range as range_calc
    from market.sentinel import context, engine
    from market.sentinel.macro_registry import macro_registry
    from market.sentinel.registry import default_registry

    return Calcs(
        init_box=structure.init_states,
        advance=structure.advance,
        attach_profile=range_calc.attach_profile,
        vp_levels=vp.vp_levels,
        build_boosters=wave.build_boosters,
        init_zigzag=pivots.init_state,
        step_zigzag=pivots.step,
        build_pivots_block=pivots.build_pivots_block,
        init_divergence=divergence.init_state,
        step_divergence=divergence.step,
        init_traps=traps.init_state,
        step_traps=traps.step,
        evaluate_rules=engine.evaluate_rules,
        run_engine=engine.run,
        build_sentinels_block=engine.build_sentinels_block,
        context_line=context.context_line,
        registry=default_registry(),
        macro_registry=macro_registry(),
    )
