"""sentinels 块 payload（P2 规格 4.1 / 4.4、P5 1.1，`sentinels-1.1`，cadence 60s）：哨兵事件流。

事件是结构化的（标题 + 要点行 + 键值明细），文案中文、自写；不放预排版的大段文本。
有新事件时发布方立即发布，不等周期。chain_sentinels 块复用同一个模型。

1.1 相对 1.0 的增量：`important` / `important_n_24h`。`events` 只有最近 40 条，低严重度的事件刷屏时
会把当天的重要事件挤出去，所以重要事件另列一份。1.0 的 payload 仍能通过校验，此时
`important_n_24h` 为 null，表示「旧快照不知道」，与 0 条区分开。
"""

from __future__ import annotations

import hashlib
from typing import Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegInt, PosFloat
from contract.range import Dir3

SentinelCat = Literal["structure", "market", "derivatives", "positioning", "options", "system"]
"""事件类别：结构 / 行情 / 衍生品 / 持仓 / 期权 / 系统。"""
Severity = Literal["info", "warn", "alert"]

SENTINEL_CATS: Final[tuple[SentinelCat, ...]] = (
    "structure", "market", "derivatives", "positioning", "options", "system",
)  # fmt: skip
SEVERITIES: Final[tuple[Severity, ...]] = ("info", "warn", "alert")
"""严重度由低到高；下标可直接比较大小。"""
MAX_BLOCK_EVENTS: Final = 40
IMPORTANT_MIN_SEVERITY: Final[Severity] = "warn"
"""达到这个严重度才算重要事件。"""
MAX_IMPORTANT_EVENTS: Final = 60
_ID_HEX_LEN: Final = 16


def sentinel_event_id(dedup_key: str, ts_ms: int) -> str:
    """事件 id 的唯一算法：`sha256("{dedup_key}|{ts_ms}")` 的前 16 个十六进制字符。

    `dedup_key + ts_ms` 在库里唯一，所以 id 也唯一且可重算（回放两次得到相同 id）。
    """
    digest = hashlib.sha256(f"{dedup_key}|{ts_ms}".encode()).hexdigest()
    return digest[:_ID_HEX_LEN]


class SentinelEvent(FrozenModel):
    """一条哨兵事件。"""

    id: str = Field(pattern=r"^[0-9a-f]{16}$", description="见 sentinel_event_id")
    ts_ms: Ms = Field(description="事件产生时刻（引擎那一轮的时刻）")
    cat: SentinelCat
    rule_id: str = Field(min_length=1, description='规则标识，如 "box_breakout"')
    rule_version: str = Field(min_length=1, description="哨兵规则文件版本")
    dir: Dir3 = Field(description="1 偏多 / 向上，-1 偏空 / 向下，0 无方向")
    severity: Severity
    price: PosFloat | None = Field(description="事件产生时的现价；取不到为 null")
    title: str = Field(min_length=1, description="标题，一行")
    lines: tuple[str, ...] = Field(description="要点行，每行一句，不含换行")
    context: str | None = Field(
        description="上下文行：当前 4H 箱体 / 破位状态的一句话；结构数据不可用时为 null"
    )
    kv: tuple[tuple[str, str], ...] = Field(
        description="明细：[[键, 值], ...]，都是已格式化的字符串"
    )
    dedup_key: str = Field(min_length=1, description="去重键：同一键在冷却期内不重复出事件")

    @model_validator(mode="after")
    def _checks(self) -> Self:
        if self.id != sentinel_event_id(self.dedup_key, self.ts_ms):
            raise ValueError("id 与 sentinel_event_id(dedup_key, ts_ms) 不一致")
        if any("\n" in text for text in (self.title, *self.lines, self.context or "")):
            raise ValueError("title / lines / context 不许含换行")
        return self


def is_important(event: SentinelEvent) -> bool:
    """事件是否达到「重要」的严重度（发布方与校验共用的唯一口径）。"""
    return SEVERITIES.index(event.severity) >= SEVERITIES.index(IMPORTANT_MIN_SEVERITY)


def _check_event_order(name: str, events: tuple[SentinelEvent, ...]) -> None:
    keys = [(-e.ts_ms, e.id) for e in events]
    if keys != sorted(keys):
        raise ValueError(f"{name} 必须按 ts_ms 降序、同刻按 id 升序")
    if len({e.id for e in events}) != len(events):
        raise ValueError(f"{name} 的 id 重复")


class CatCount(FrozenModel):
    """一个类别近 24 小时的事件数。"""

    cat: SentinelCat
    name: str = Field(min_length=1, description="类别中文名")
    n: NonNegInt


class SentinelsBlock(FrozenModel):
    """sentinels 块 payload。"""

    events: tuple[SentinelEvent, ...] = Field(
        max_length=MAX_BLOCK_EVENTS,
        description="最近 40 条事件，按 ts_ms 降序（最新在前），同刻按 id 升序",
    )
    counts_24h: tuple[CatCount, ...] = Field(
        description="各类别近 24 小时的事件数（含未进 events 的），固定 6 类，顺序同 SENTINEL_CATS"
    )
    rule_version: str = Field(min_length=1)
    important: tuple[SentinelEvent, ...] = Field(
        default=(),
        max_length=MAX_IMPORTANT_EVENTS,
        description=(
            "近 24 小时内 severity ≥ warn 的事件，排序同 events，最多 60 条；"
            "可与 events 重复，使用方按 id 去重"
        ),
    )
    important_n_24h: NonNegInt | None = Field(
        default=None,
        description="近 24 小时重要事件总数（含超出 60 条没列出的）；null 表示旧快照不知道，不是 0",
    )

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        _check_event_order("events", self.events)
        if tuple(c.cat for c in self.counts_24h) != SENTINEL_CATS:
            raise ValueError(f"counts_24h 必须依次为 {list(SENTINEL_CATS)}")
        return self

    @model_validator(mode="after")
    def _important_consistent(self) -> Self:
        _check_event_order("important", self.important)
        if not all(is_important(e) for e in self.important):
            raise ValueError(f"important 里只能放 severity ≥ {IMPORTANT_MIN_SEVERITY} 的事件")
        if self.important_n_24h is None:
            if self.important:
                raise ValueError("important_n_24h 为 null 时 important 必须为空")
        elif self.important_n_24h < len(self.important):
            raise ValueError(
                f"important_n_24h={self.important_n_24h} 小于列出的 {len(self.important)} 条"
            )
        return self
