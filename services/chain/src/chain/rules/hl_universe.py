"""规则 `hl_universe_v1.json`：权重预算、地址来源、分层、新鲜度、保留期（5.1–5.4，自定基线）。"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Self

from pydantic import Field, model_validator

from chain.domain import BUDGET_CATEGORIES, BudgetCategory, HlTier
from chain.rules._base import (
    Pos,
    PosInt,
    RuleDoc,
    RuleModel,
    Unit,
    load_rule_doc,
    parse_rule_doc,
)

__all__ = [
    "HL_UNIVERSE_FILE",
    "RETENTION_TABLES",
    "BudgetRules",
    "CensusRules",
    "CtxRules",
    "EventRules",
    "FailureRules",
    "FreshnessRules",
    "HlUniverseRules",
    "ProbeRules",
    "QuotaRules",
    "RetentionRules",
    "SeedRules",
    "TierRules",
    "UserStreamRules",
    "WeightRules",
    "load_hl_universe",
    "parse_hl_universe",
]

HL_UNIVERSE_FILE: Final = "hl_universe_v1.json"
_WINDOW_S: Final = 60

RETENTION_TABLES: Final[dict[str, str]] = {
    "hl_position_changes": "changes",
    "hl_agg_samples": "agg_samples",
    "hl_tracked_trades": "tracked_trades",
    "hl_fills": "fills",
    "hl_cohorts": "cohorts_closed",
    "hl_liq_events": "liq_events",
    "hl_budget_minutes": "budget_minutes",
}
"""`ChainStore.prune` 支持的表名 → `RetentionRules` 的字段名。"""


class WeightRules(RuleModel):
    """各请求的权重（规格 2.1）。"""

    account: PosInt = Field(description="`clearinghouseState` 一次")
    ctx: PosInt = Field(description="`metaAndAssetCtxs` 一次")
    fills_page: PosInt = Field(description="成交明细每页的基础权重")
    fills_extra_per_rows: PosInt = Field(description="每返回这么多条加一次附加权重（未核实）")
    fills_extra: PosInt = Field(description="每次附加的权重（未核实）")


class QuotaRules(RuleModel):
    """各类别的软配额，权重 / 分；`cold` 没有配额，只用余量。"""

    event: PosInt
    hot: PosInt
    probe: PosInt
    warm: PosInt
    profile: PosInt
    tail: PosInt

    def of(self, category: BudgetCategory) -> int | None:
        """该类别的配额；`cold` 为 None。"""
        return None if category == "cold" else int(getattr(self, category))

    @property
    def total(self) -> int:
        """六类合计。"""
        return self.event + self.hot + self.probe + self.warm + self.profile + self.tail


class BudgetRules(RuleModel):
    """硬闸参数（规格 5.1）。任意 60 秒的最坏花费 = `burst + rate_per_min`。"""

    server_limit_per_min: PosInt = Field(description="服务端每 IP 每分钟额度")
    target_share: Unit = Field(description="本出口打算用掉的比例")
    external_reserve_per_min: PosInt = Field(description="留给同出口其他服务的权重 / 分")
    burst: PosInt = Field(description="桶容量")
    pause_s: Pos = Field(description="收到 429 后全体暂停多久")
    half_speed_s: Pos = Field(description="暂停结束后按降速运行多久")
    half_speed_factor: Unit = Field(description="降速倍率")
    weights: WeightRules
    quotas_per_min: QuotaRules
    priority: tuple[BudgetCategory, ...] = Field(description="从高到低；额度不足时低的先让")

    @property
    def rate_per_min(self) -> float:
        """正常速率，权重 / 分。"""
        return self.server_limit_per_min * self.target_share - self.external_reserve_per_min

    @property
    def rate_per_s(self) -> float:
        """正常速率，权重 / 秒。"""
        return self.rate_per_min / _WINDOW_S

    @model_validator(mode="after")
    def _within_limit(self) -> Self:
        if self.rate_per_min <= 0:
            raise ValueError("目标份额扣掉预留后没有余量")
        if self.burst + self.rate_per_min > self.server_limit_per_min:
            raise ValueError("burst + 速率超过服务端额度：最坏的 60 秒会撞限流")
        if self.burst < max(self.weights.account, self.weights.ctx, self.weights.fills_page):
            raise ValueError("burst 装不下最贵的单次请求：那类请求会一直失败")
        if self.quotas_per_min.total > self.rate_per_min:
            raise ValueError("各类别配额之和不能大于速率")
        if sorted(self.priority) != sorted(BUDGET_CATEGORIES):
            raise ValueError("priority 必须恰好包含全部类别各一次")
        return self


class EventRules(RuleModel):
    """成交触发的刷新。"""

    debounce_s: Pos = Field(description="同一地址去抖多久后重拉一次")
    max_per_min: PosInt = Field(description="每分钟至多触发多少次，溢出丢弃并记日志")


class ProbeRules(RuleModel):
    """从成交流里发现新地址。"""

    max_per_min: PosInt = Field(description="每分钟至多探测多少个")
    window_min: PosInt = Field(description="累计成交额的滚动窗口，分钟")
    cum_usd: Pos = Field(description="窗口内累计成交额达到它即进探测队列")
    single_usd: Pos = Field(description="单笔成交额达到它即进探测队列")
    admit_usd: Pos = Field(description="探测结果的名义额达到它才进分层，否则记为冷层")
    lru_max: PosInt = Field(description="内存里至多记多少个未知地址")


class CensusRules(RuleModel):
    """排行榜普查。"""

    interval_min: PosInt = Field(description="条件请求的间隔")
    min_account_value_usd: Pos = Field(description="近月无成交的地址，账户价值达到它才普查")


class TierRules(RuleModel):
    """分层容量与各层轮询间隔（规格 5.3）。"""

    hot_n: PosInt
    warm_n: PosInt
    min_usd: Pos = Field(description="名义额不小于它才进尾层及以上")
    retier_s: PosInt = Field(description="重排间隔")
    demote_ratio: float = Field(ge=1, description="排名超出层容量的多少倍才降层")
    hot_s: PosInt = Field(description="热层兜底轮询间隔")
    warm_s: PosInt
    tail_s: PosInt
    cold_recheck_days: Pos = Field(description="冷层全量复查周期")

    def interval_s(self, tier: HlTier) -> float:
        """该层的轮询间隔，秒。"""
        by_tier: dict[HlTier, float] = {
            "hot": self.hot_s,
            "warm": self.warm_s,
            "tail": self.tail_s,
            "cold": self.cold_recheck_days * 86_400,
        }
        return by_tier[tier]


class FreshnessRules(RuleModel):
    """新鲜度时限，秒；冷层的仓位从不计入。"""

    hot: PosInt
    warm: PosInt
    tail: PosInt

    def limit_s(self, tier: HlTier) -> int | None:
        """该层的时限；`cold` 为 None（一律不计入）。"""
        return None if tier == "cold" else int(getattr(self, tier))


class CtxRules(RuleModel):
    """标的上下文：平时走 WS，断线时退回 REST。"""

    max_age_s: PosInt = Field(description="超过它没更新视为没有上下文")
    fallback_poll_s: PosInt = Field(description="WS 断线期间 REST 兜底的间隔")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.fallback_poll_s >= self.max_age_s:
            raise ValueError("fallback_poll_s 必须小于 max_age_s")
        return self


class FailureRules(RuleModel):
    """连续失败的处理。"""

    max_consecutive: PosInt
    suspend_h: Pos


class UserStreamRules(RuleModel):
    """用户级订阅的名额。"""

    max_addresses: int = Field(ge=0, le=10, description="文档上限 10 个唯一用户；0 = 不用")


class SeedRules(RuleModel):
    """冷启动种子。"""

    enabled: bool = Field(description="是否允许 `seed-import`；默认关")
    attribution: str = Field(description="启用后随块下发的署名文案；不启用为空串")

    @model_validator(mode="after")
    def _needs_attribution(self) -> Self:
        if self.enabled and not self.attribution.strip():
            raise ValueError("启用种子必须写明署名文案")
        return self


class RetentionRules(RuleModel):
    """`hl_*` 各表的保留天数（`cex_*` 由环境变量 `CHAIN_RETENTION_DAYS` 管）。"""

    changes: Pos
    agg_samples: Pos
    tracked_trades: Pos
    fills: Pos
    fills_mm_detail: Pos = Field(
        description="做市地址的成交明细留几天，更早的折成按小时的汇总（汇总留到 `fills` 天）"
    )
    cohorts_closed: Pos = Field(description="关闭之后再留多久")
    liq_events: Pos
    budget_minutes: Pos


class HlUniverseRules(RuleDoc):
    """`hl_universe_v1.json`。"""

    budget: BudgetRules
    event: EventRules
    probe: ProbeRules
    census: CensusRules
    tiers: TierRules
    freshness_s: FreshnessRules
    ctx: CtxRules
    failure: FailureRules
    user_stream: UserStreamRules
    pinned: tuple[str, ...] = Field(description="置顶地址（小写完整地址），来源记为 manual")
    seed: SeedRules
    retention_days: RetentionRules

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for tier in ("hot", "warm", "tail"):
            if getattr(self.freshness_s, tier) <= getattr(self.tiers, f"{tier}_s"):
                raise ValueError(f"freshness_s.{tier} 必须大于该层的轮询间隔，否则仓位总是过期")
        if any(not _is_address(address) for address in self.pinned):
            raise ValueError("pinned 必须是小写的 0x + 40 位十六进制")
        if len(set(self.pinned)) != len(self.pinned):
            raise ValueError("pinned 有重复")
        return self


def _is_address(text: str) -> bool:
    body = text.removeprefix("0x")
    return len(text) == 42 and len(body) == 40 and set(body) <= set("0123456789abcdef")


def parse_hl_universe(raw: str | bytes) -> HlUniverseRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, HlUniverseRules, HL_UNIVERSE_FILE)


def load_hl_universe(path: Path | None = None) -> HlUniverseRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(HlUniverseRules, HL_UNIVERSE_FILE, path)
