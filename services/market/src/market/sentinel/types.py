"""哨兵引擎的数据类型（P2 规格第 4 节；地基阶段定稿，**不许改字段**）。

- `Snapshot`：本轮所有计算器输出的只读集合，规则只读它（和上一轮的它）。
- `Candidate`：规则产出的候选事件；引擎负责去重、冷却、限量、补上下文后变成 `SentinelEvent`。
- `RuleCfg` / `EngineCfg`：`rules/sentinels_v1.json` 的模型（阈值全部在规则文件里）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import Field

from contract import (
    DerivativesBlock,
    Dir3,
    MarketBlock,
    OptionsBlock,
    PivotsBlock,
    RangeBlock,
    SentinelCat,
    Severity,
)
from market.calc.ended import EndedBreakout
from market.domain import SourceHealth
from market.domain_p2 import BarAgg, Divergence, ExpiryStat, LiqBucket, Trap
from market.rules.model import Pos, PosInt, RuleModel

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
    "structure", "traps", "bars", "liq", "basis", "spot_flow", "options", "health"
]  # fmt: skip
"""规则依赖的数据种类（`RuleSpec.needs`）。`Snapshot.available` 里没有的种类，依赖它的规则本轮跳过：

- structure：箱体 / 破位 / 波段 / 拐点 / 背离（由主场所 K 线算出，历史可回放）；
- traps：套单（需要 OI 历史）；
- bars：`Snapshot.bars` 里的聚合条；
- liq：强平桶（只有实时流，没有历史）；
- basis：`derivatives.basis`；
- spot_flow：现货与永续的 4H 主动净量；
- options：`options` 块与 `expiry_stats_prev`；
- health：数据源健康。
"""
DATA_KINDS: Final[frozenset[DataKind]] = frozenset(
    {"structure", "traps", "bars", "liq", "basis", "spot_flow", "options", "health"}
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

ChannelName = Literal["telegram", "feishu", "wecom"]
CHANNEL_NAMES: Final[tuple[ChannelName, ...]] = ("telegram", "feishu", "wecom")

NonNegInt = Annotated[int, Field(ge=0)]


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
        ended_breakouts: **本轮刚结束**的破位跟踪及其最终视图（评审 L-03 后补的可选字段）。
            跟踪结束那一轮 `range_block` 里已经没有这次破位，结束那根 K 线上记下的 TP 命中 /
            破位失败只能从这里读到；只含本轮的，不沿用上一轮。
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
    ended_breakouts: tuple[EndedBreakout, ...] = ()


@dataclass(frozen=True, slots=True)
class Candidate:
    """规则产出的候选事件（还没去重 / 限量）。

    Attributes:
        rule_id: 产出它的规则，必须等于所属 `RuleSpec.rule_id`。
        dir: 1 偏多 / 向上，-1 偏空 / 向下，0 无方向。
        severity: 严重度；一般取 `rule_cfg.severity`，规则可按情形升降（在规则文档里写明）。
        title: 标题，一行，不含换行。
        lines: 要点行，每行一句、不含换行；按 `sentinel.texts` 的约定书写。
        kv: 明细键值，都是已格式化的字符串。
        dedup_key: 去重键，格式见各规则文档（以 `"{rule_id}:"` 开头）。同一件事在任何一轮
            都必须产出相同的键——规则在条件持续成立的每一轮都可以重复出候选，由引擎按键去重。
        price: 事件关联的现价，一般取 `snapshot.price`。
    """

    rule_id: str
    dir: Dir3
    severity: Severity
    title: str
    lines: tuple[str, ...]
    kv: tuple[tuple[str, str], ...]
    dedup_key: str
    price: float | None = None


class RuleCfg(RuleModel):
    """一条规则的配置。"""

    enabled: bool
    severity: Severity = Field(description="默认严重度")
    dedup_s: NonNegInt = Field(description="同一 dedup_key 在这么多秒内不重复出事件")
    cooldown_s: NonNegInt = Field(description="同一规则两次事件的最小间隔，秒；0 表示不限")
    notify: bool = Field(description="是否推送到外部渠道（false 只进事件流）")
    params: dict[str, float] = Field(
        description="该规则的数值阈值，键见 `registry.RuleSpec.params`"
    )

    def param(self, name: str) -> float:
        """取一个阈值；规则文件加载时已校验必需的键都在，缺了说明代码与规则文件不同步。

        Raises:
            KeyError: 没有这个键。
        """
        return self.params[name]


class EngineLimits(RuleModel):
    """引擎的总量与保留期。"""

    max_per_round: PosInt = Field(description="每轮最多产出的事件数；超限保留高严重度")
    max_per_hour: PosInt = Field(description="滚动一小时内最多产出的事件数")
    retention_days: Pos = Field(description="sentinel_events 的保留天数")
    block_events: Annotated[int, Field(gt=0, le=40)] = Field(description="sentinels 块里放最近几条")
    counts_window_h: Pos = Field(description="按类别计数的窗口，小时")
    recent_window_h: Pos = Field(
        description="每轮从库里取回多久以内的事件作 recent_events，小时；"
        "去重窗口比它长的规则由运行时用 `Store.sentinel_events_by_key` 补查"
    )


class ChannelCfg(RuleModel):
    """一个推送渠道的过滤条件。"""

    min_severity: Severity | None = Field(description="最低严重度；null 表示用 NOTIFY_MIN_SEVERITY")
    cats: tuple[SentinelCat, ...] | None = Field(description="类别白名单；null 表示全部类别")


class NotifyRules(RuleModel):
    """推送的重试与队列参数。"""

    retries: NonNegInt = Field(description="失败后的重试次数（不含首次发送）")
    backoff_base_s: Pos = Field(description="指数退避的基数：第 k 次重试前等 base × 2^(k−1)")
    backoff_max_s: Pos
    timeout_s: Pos = Field(description="单次 HTTP 请求超时")
    queue_max: PosInt = Field(description="进程内待发队列上限；满了丢最旧的并记日志")
    channels: dict[ChannelName, ChannelCfg]
    uncertain_retries: NonNegInt = Field(
        default=1, description="「请求已发出、没等到响应」的失败至多重发几次（对方可能已收到）"
    )
    redeliver_window_s: Pos = Field(
        default=1800.0,
        description="事件发生后这么久之内，可重试的失败不算终态：渠道停一会儿再发；重启后也补发",
    )
    pause_max_s: Pos = Field(
        default=600.0, description="一条渠道因限频 / 连续失败暂停的最长秒数（渠道要求更久也按它）"
    )


class EngineCfg(RuleModel):
    """`rules/sentinels_v1.json` 的完整内容：引擎限额、类别中文名、各规则配置、推送参数。"""

    rule_version: str = Field(min_length=1)
    engine: EngineLimits
    categories: dict[SentinelCat, str]
    rules: dict[str, RuleCfg]
    notify: NotifyRules

    def rule(self, rule_id: str) -> RuleCfg:
        """某条规则的配置。

        Raises:
            KeyError: 规则文件里没有这条规则。
        """
        return self.rules[rule_id]
