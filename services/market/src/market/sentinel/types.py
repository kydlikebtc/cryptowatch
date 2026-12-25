"""哨兵引擎的数据类型（P2 规格第 4 节；地基阶段定稿，**不许改字段**）。

- `Snapshot`：本轮所有计算器输出的只读集合，规则只读它（和上一轮的它）。
- `Candidate`：规则产出的候选事件；引擎负责去重、冷却、限量、补上下文后变成 `SentinelEvent`。
- `RuleCfg` / `EngineCfg`：`rules/sentinels_v1.json` 的模型（阈值全部在规则文件里）。

快照之外的类型定义在 `sentinelkit`（各服务共用），这里原样再导出同一个类。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal

from contract import (
    DerivativesBlock,
    MarketBlock,
    OptionsBlock,
    PivotsBlock,
    RangeBlock,
)
from market.calc.ended import EndedBreakout
from market.domain import SourceHealth
from market.domain_p2 import BarAgg, Divergence, ExpiryStat, LiqBucket, Trap
from market.sentinel.macro_facts import MacroFacts
from sentinelkit.candidate import Candidate
from sentinelkit.config import (
    CHANNEL_NAMES,
    ChannelCfg,
    ChannelName,
    EngineCfg,
    EngineLimits,
    NotifyRules,
    RuleCfg,
)
from sentinelkit.reexport import rehome

__all__ = [
    "CHANNEL_NAMES",
    "DATA_KINDS",
    "RULE_IDS",
    "SERIES_PERP_1H",
    "SERIES_PERP_4H",
    "SERIES_PERP_15M",
    "SERIES_SPOT_4H",
    "Candidate",
    "ChannelCfg",
    "ChannelName",
    "DataKind",
    "EngineCfg",
    "EngineLimits",
    "NotifyRules",
    "RuleCfg",
    "Snapshot",
]

DataKind = Literal[
    "structure", "traps", "bars", "liq", "basis", "spot_flow", "options", "health", "macro"
]  # fmt: skip
"""规则依赖的数据种类（`RuleSpec.needs`）。`Snapshot.available` 里没有的种类，依赖它的规则本轮跳过：

- structure：箱体 / 破位 / 波段 / 拐点 / 背离（由主场所 K 线算出，历史可回放）；
- traps：套单（需要 OI 历史）；
- bars：`Snapshot.bars` 里的聚合条；
- liq：强平桶（只有实时流，没有历史）；
- basis：`derivatives.basis`；
- spot_flow：现货与永续的 4H 主动净量；
- options：`options` 块与 `expiry_stats_prev`；
- health：数据源健康；
- macro：经济日历（P4 出的 macro 块）与日度宏观数据；一样都没有时才算没有，历史回放里一直没有。
"""
DATA_KINDS: Final[frozenset[DataKind]] = frozenset(
    {"structure", "traps", "bars", "liq", "basis", "spot_flow", "options", "health", "macro"}
)

SERIES_PERP_15M: Final = "perp.15m"
SERIES_PERP_1H: Final = "perp.1h"
SERIES_PERP_4H: Final = "perp.4h"
SERIES_SPOT_4H: Final = "spot.4h"
"""`Snapshot.bars` 的键：主场所（币安）永续 15m / 1h / 4h 与现货 4h 的已收盘聚合条。"""

RULE_IDS: Final[tuple[str, ...]] = (
    "box_breakout", "breakout_failed", "target_hit", "wave_phase", "pivot_confirmed",
    "price_spike", "liq_burst",
    "basis_extreme", "spot_cvd_extreme",
    "new_trap", "trap_state", "cvd_divergence", "divergence_confirmed",
    "maxpain_shift",
    "data_health",
)  # fmt: skip
"""P2 的全部规则（规格 4.3），顺序即求值顺序。"""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """本轮所有计算器输出的只读集合（规则的唯一输入；上一轮的同类对象作为 `prev_snapshot`）。

    任何字段都只含 `ts_ms` 之前已收盘 / 已采到的数据。缺的部分为 None / 空，规则遇到缺失
    不出候选（不许猜）。

    Attributes:
        ts_ms: 本轮时刻（线上为周期时刻，回放为步进时刻）；事件的 `ts_ms` 取它。
        symbol: 标的。
        price: 现价；取不到为 None。
        available: 本轮实际具备的数据种类；回放里没有历史的种类不在内。
        market / derivatives / options: 本轮（或仍然有效的最近一次）P1 块；没有为 None。
        range_block: 本轮的 range 块（4H / 1H 箱体含各自的 breakout、波段）。
        pivots: 最近一次算出的 pivots 块。
        divergences: 背离计算器的输出（跟踪中 + 保留期内已改判的），按 `detected_ms` 升序。
        traps: 各场所套单计算器输出的合并（跟踪期内的），按 `(entry_ms, venue)` 升序。
        bars: 聚合条，键见 `SERIES_*`；每条序列升序，长度由运行时按规则里最长的基线天数取。
        liq: 近 `liq_burst.base_days` 天的 1 分钟强平桶，按 `(open_ms, venue)` 升序。
        expiry_stats_prev: `maxpain_shift.lookback_h` 小时前（容差内最近）那次期权计算的各交割日
            痛点与持仓；没有为空。
        health: 全部数据源的健康。
        health_since_ms: 数据源「已中断多久」最早从哪一刻算起：最近一次恢复运行的那一轮，自己睡着的
            那段不算（见 `runtime.p2.awake`）；没有中断过为 None。
        ended_breakouts: **本轮刚结束**的破位跟踪及其最终视图（评审 L-03 后补的可选字段）。
            跟踪结束那一轮 `range_block` 里已经没有这次破位，结束那根 K 线上记下的 TP 命中 /
            破位失败只能从这里读到；只含本轮的，不沿用上一轮。
        macro: 宏观哨兵的输入（P5 规格 2.5 补的可选字段）；日历与日度数据都没有为 None。
    """

    ts_ms: int
    symbol: str
    price: float | None
    available: frozenset[DataKind]
    market: MarketBlock | None = None
    derivatives: DerivativesBlock | None = None
    options: OptionsBlock | None = None
    range_block: RangeBlock | None = None
    pivots: PivotsBlock | None = None
    divergences: tuple[Divergence, ...] = ()
    traps: tuple[Trap, ...] = ()
    bars: Mapping[str, tuple[BarAgg, ...]] = field(default_factory=lambda: MappingProxyType({}))
    liq: tuple[LiqBucket, ...] = ()
    expiry_stats_prev: tuple[ExpiryStat, ...] = ()
    health: tuple[SourceHealth, ...] = ()
    health_since_ms: int | None = None
    ended_breakouts: tuple[EndedBreakout, ...] = ()
    macro: MacroFacts | None = None


rehome(__name__, Candidate, ChannelCfg, EngineCfg, EngineLimits, NotifyRules, RuleCfg)
