"""`quant.exchange` 的内部零件：清单之外的两份说明文件——长回放的 `summary.json` 与面板的旁挂说明。

规格 4.2 要求交换文件带版本与校验：导出目录有 `manifest.json`，长回放产物由 `summary.json` 承担
同样的角色（各文件的行数与校验和都写在里面），单文件的面板则另写一个 `<文件名>.meta.json`。
三者都最后才写，写到一半中断的产物没有说明文件，读取方据此拒绝。

三份说明都带开发区终点 `dev_end_ms` 与越界标记 `past_dev_end`：留出集只能在约定的场合打开，拿到
文件的一方要能不看内容就判断里面有没有混进留出集。早先导出的文件没有这两个字段，值为 null，收不收
由读取方定。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "EVENTS_FILE",
    "MANIFEST_FILE",
    "METRICS_FILE",
    "PIVOTS_FILE",
    "SUMMARY_FILE",
    "PanelFileMeta",
    "ProductFile",
    "ReplaySummary",
    "RuleGap",
    "dev_end_problem",
    "panel_meta_name",
]

MANIFEST_FILE: Final = "manifest.json"
SUMMARY_FILE: Final = "summary.json"
EVENTS_FILE: Final = "events.jsonl"
METRICS_FILE: Final = "p2_metrics.jsonl"
PIVOTS_FILE: Final = "pivots.jsonl"
_PRODUCTS: Final = frozenset({EVENTS_FILE, METRICS_FILE, PIVOTS_FILE})

_Ms = Annotated[int, Field(ge=0)]
_Count = Annotated[int, Field(ge=0)]
_Name = Annotated[str, Field(min_length=1)]


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def dev_end_problem(dev_end_ms: int | None, past: bool | None, last_ms: int | None) -> str | None:
    """开发区终点与越界标记是否自洽；没有问题为 None。

    `last_ms` 是内容的最晚时刻，空文件为 None。恰好等于终点不算越界：开发区末格的标签正好用到
    收在那一刻的 K 线。
    """
    if (dev_end_ms is None) != (past is None):
        return "dev_end_ms 与 past_dev_end 要么都有，要么都没有"
    if dev_end_ms is None or past is None:
        return None
    if past != (last_ms is not None and last_ms > dev_end_ms):
        return f"past_dev_end 与内容对不上: 最晚 {last_ms}，开发区终点 {dev_end_ms}"
    return None


def _ensure_marked(dev_end_ms: int | None, past: bool | None, last_ms: int | None) -> None:
    problem = dev_end_problem(dev_end_ms, past, last_ms)
    if problem is not None:
        raise ValueError(problem)


class ProductFile(_File):
    """长回放的一个产物文件：行数与校验和（`lines_checksum`）。"""

    rows: _Count
    checksum: _Name


class RuleGap(_File):
    """一条没有（完整）求值的哨兵规则及原因。没列出来又没有事件的规则，才是「确实没触发」。"""

    rule_id: _Name
    reason: _Name


class ReplaySummary(_File):
    """长回放的 `summary.json`。不含任何墙上时钟：同一份数据回放两次逐字节相同。"""

    format: Literal["p4-exchange-1"]
    symbol: _Name
    data_hash: _Name = Field(description="输入目录清单里的 data_hash")
    from_ms: _Ms = Field(description="第一步的时刻")
    to_ms: _Ms = Field(description="最后一步的时刻")
    step_min: Annotated[int, Field(gt=0)]
    steps: _Count
    rule_versions: dict[str, str] = Field(description="structure / sentinels 两份规则文件的版本")
    skipped_rules: tuple[RuleGap, ...] = Field(description="整段都不可能触发的规则")
    partly_skipped_rules: tuple[RuleGap, ...] = Field(description="只在一部分步里缺数据的规则")
    limits: tuple[str, ...] = Field(description="与线上不同、恒为 null 或没有产出的内容")
    events: dict[str, _Count] = Field(description="规则 → 事件数")
    pivots: dict[str, _Count] = Field(description="级别 → 已确认拐点数")
    metrics: dict[str, _Count] = Field(description="p2.* 序列 → 点数")
    files: dict[str, ProductFile]
    dev_end_ms: _Ms | None = Field(
        None, description="研究登记的开发区终点；早先导出的文件没有，为 null"
    )
    past_dev_end: bool | None = Field(
        None, description="内容是否晚于开发区终点（混进了留出集）；与 dev_end_ms 同时有无"
    )

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.to_ms < self.from_ms:
            raise ValueError("to_ms 不能早于 from_ms")
        if self.files.keys() != _PRODUCTS:
            raise ValueError(f"files 必须恰好是 {sorted(_PRODUCTS)}")
        _ensure_marked(self.dev_end_ms, self.past_dev_end, self.to_ms)
        return self


class PanelFileMeta(_File):
    """面板文件的旁挂说明。面板本身是「每行一个 `PanelLine`」，放不下版本与校验和。"""

    format: Literal["p4-exchange-1"]
    rows: _Count
    checksum: _Name
    first_ms: _Ms | None = Field(description="首行的 ts_ms；空文件为 null")
    last_ms: _Ms | None = Field(description="末行的；空文件为 null")
    created_ms: _Ms
    dev_end_ms: _Ms | None = Field(
        None, description="研究登记的开发区终点；早先导出的文件没有，为 null"
    )
    past_dev_end: bool | None = Field(
        None, description="内容是否晚于开发区终点（混进了留出集）；与 dev_end_ms 同时有无"
    )

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        if {self.rows == 0} != {self.first_ms is None, self.last_ms is None}:
            raise ValueError("rows 为 0 时 first_ms / last_ms 必须为 null，否则必须有值")
        _ensure_marked(self.dev_end_ms, self.past_dev_end, self.last_ms)
        return self


def panel_meta_name(name: str) -> str:
    """面板文件名 → 旁挂说明的文件名。"""
    return f"{name}.meta.json"
