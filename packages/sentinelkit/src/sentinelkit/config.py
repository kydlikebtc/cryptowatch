"""哨兵规则文件的模型：引擎限额、各规则配置、推送参数（阈值全部在规则文件里）。

本模块**有意不用** `from __future__ import annotations`：这些 pydantic 模型会被别的包以原
导入路径再导出（见 `sentinelkit.reexport`），注解必须在定义时就是真实类型，不能留成字符串等以后
按模块名解析。
"""

from typing import Annotated, Final, Literal

from pydantic import Field

from contract import SentinelCat, Severity
from sentinelkit.rulemodel import NonNegInt, Pos, PosInt, RuleModel

__all__ = [
    "CHANNEL_NAMES",
    "ChannelCfg",
    "ChannelName",
    "EngineCfg",
    "EngineLimits",
    "NotifyRules",
    "RuleCfg",
]

ChannelName = Literal["telegram", "feishu", "wecom"]
CHANNEL_NAMES: Final[tuple[ChannelName, ...]] = ("telegram", "feishu", "wecom")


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
    block_events: Annotated[int, Field(gt=0, le=40)] = Field(description="事件流块里放最近几条")
    counts_window_h: Pos = Field(description="按类别计数的窗口，小时")
    recent_window_h: Pos = Field(
        description="每轮从库里取回多久以内的事件作 recent_events，小时；"
        "去重窗口比它长的规则由运行时按去重键单独补查"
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
    """一份哨兵规则文件的完整内容：引擎限额、类别中文名、各规则配置、推送参数。"""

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
