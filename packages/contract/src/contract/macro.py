"""macro 块 payload（P1 规格 3.6 / P4 规格 9.4，`macro-1.1`，cadence 3600s）：宏观背景条目与日历。

没有已核实免费数据源的条目保留在列表里，`available=false` 并给出 `reason`，前端显示「未接入」。
「拉取失败但保留上次的值」用 `available=true` + 旧的 `as_of_ms` + `stale=true` 表达。

1.1 相对 1.0 的增量：条目的 `kv` / `note` / `attribution` / `stale`，块的 `events`（经济日历，只有
日程、没有实际值）。新键全部带默认值，1.0 的 payload 仍能通过本模型校验；信封层仍按版本号精确匹配。
"""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms

MacroEventKind = Literal["fomc", "cpi", "nfp", "ppi", "gdp", "pce"]
"""议息会议 / 消费者价格 / 非农就业 / 生产者价格 / 国内生产总值 / 个人消费支出价格。"""
MacroImportance = Literal["high", "med"]
MAX_MACRO_EVENTS: Final = 12


class MacroItem(FrozenModel):
    """一个宏观条目。`available=false` 时必须有 reason，且 value / change_7d_pct 为 null。"""

    id: str = Field(min_length=1, description='稳定标识，如 "stablecoin_cap"、"etf_flow"')
    title: str = Field(min_length=1, description="中文标题")
    available: bool = Field(description="本期是否已接入且本轮取到了数据")
    reason: str | None = Field(description="不可用的原因（未接入 / 拉取失败）；可用时为 null")
    value: float | None = Field(description="当前值，单位见 unit")
    unit: str | None = Field(description='value 的单位，如 "usd_bn"（十亿美元）')
    change_7d_pct: float | None = Field(description="较 7 日前的变化幅度")
    as_of_ms: Ms | None = Field(description="数据源给出的数据时刻")
    source: str | None = Field(description='数据来源名，如 "DefiLlama"')
    kv: tuple[tuple[str, str], ...] = Field(
        default=(), description="附加明细：[[键, 值], ...]，都是已格式化的字符串"
    )
    note: str | None = Field(default=None, description="口径小字，页面原样显示")
    attribution: str | None = Field(default=None, description="许可要求的署名，页面原样显示")
    stale: bool = Field(default=False, description="true = 本轮没拉到新数据，value 是上次的值")

    @model_validator(mode="after")
    def _availability(self) -> Self:
        if self.available:
            if self.value is None:
                raise ValueError("available=true 时 value 不能为 null")
            return self
        if not self.reason:
            raise ValueError("available=false 时必须给出 reason")
        if self.value is not None or self.change_7d_pct is not None:
            raise ValueError("available=false 时 value 与 change_7d_pct 必须为 null")
        if self.stale:
            raise ValueError("available=false 时 stale 必须为 false（过期值还在才叫过期）")
        return self


class MacroEvent(FrozenModel):
    """经济日历上的一个未来事件（只有日程，没有预期值与实际值）。"""

    id: str = Field(min_length=1, description='稳定标识，如 "fomc-2027-01-27"')
    kind: MacroEventKind
    title: str = Field(min_length=1, description="中文标题")
    ts_ms: Ms = Field(description="公布 / 声明时刻")
    importance: MacroImportance
    tentative: bool = Field(description="官方尚未确认的暂定日期")
    verified: bool = Field(
        description="本轮在线核对过官方日程；false 不等于没校验过，是否未校验看 verified_ms"
    )
    verified_ms: Ms | None = Field(
        description="最近一次核对成功的时刻；从未核对过为 null，页面据此显示「日程未校验」"
    )
    source: str = Field(min_length=1, description="来源机构名")

    @model_validator(mode="after")
    def _verified(self) -> Self:
        if self.verified and self.verified_ms is None:
            raise ValueError("verified=true 时必须给出 verified_ms")
        return self


class MacroBlock(FrozenModel):
    """macro 块 payload。"""

    items: tuple[MacroItem, ...] = Field(description="固定条目集合，顺序即展示顺序")
    events: tuple[MacroEvent, ...] = Field(
        default=(),
        max_length=MAX_MACRO_EVENTS,
        description="未来 45 天内的事件，按 ts_ms 升序，最多 12 条；日历不可用为空",
    )

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        for name, ids in (
            ("items", [i.id for i in self.items]),
            ("events", [e.id for e in self.events]),
        ):
            if len(ids) != len(set(ids)):
                raise ValueError(f"{name} 的 id 重复: {ids}")
        times = [e.ts_ms for e in self.events]
        if times != sorted(times):
            raise ValueError("events 必须按 ts_ms 升序")
        return self
