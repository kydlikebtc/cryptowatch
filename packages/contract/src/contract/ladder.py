"""ladder 块 payload（`ladder-1.2`，cadence 60s）：价格梯度图的条目。

规格：P1 3.5、P2 第 5 节、P5 1.2。

后端只给出全部条目与优先级；分桶、每桶条数上限、自适应步长由前端的纯函数完成。

1.1 相对 1.0 的增量（向后兼容**只到 payload 这一层**：1.0 的 payload 仍能通过本模型校验，缺的键
取默认值。信封层不兼容——`parse_envelope` 严格核对 `schema_version`，哈希也按补全默认值后的内容
重算，所以旧版的信封会被拒收：中继与计算节点要同时升级，旧版落盘的 ladder.json 会被丢弃。
导出的 JSON Schema 描述的是现行版本的**输出**口径，新键在其中是必填的）：
- `LadderItem.time_ms` / `LadderItem.dir`：`past` 一侧的条目必填，`upcoming` 一侧可为 null；
- `LadderBlock.view_pct`：前端默认只显示现价 ±view_pct% 内的条目（自定基线 15）；
- 新类别：`upcoming` 侧的 `range`，`past` 侧的 `div_trap` / `pivot` / `breakout`。

1.2 相对 1.1 的增量：`LadderBlock.rule_version`；读旧快照时为 null。chain_ladder 块复用同一个模型
（它的 1.1 就是加了这个字段）。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, PosFloat

LadderColumn = Literal["upcoming", "past"]
LadderStrength = Literal["high", "med"]
LadderSide = Literal["support", "resistance", "neutral"]
LadderDir = Literal[1, -1, 0]

DEFAULT_VIEW_PCT: Final = 15.0
"""1.0 的 payload 没有 `view_pct` 时采用的默认值（与规则文件的自定基线一致）。"""


class LadderCategory(FrozenModel):
    """一个可开关的条目类别。"""

    id: str = Field(
        min_length=1,
        description=(
            'upcoming："structure" | "naked_poc" | "options" | "orderbook" | "range"；'
            'past："div_trap" | "pivot" | "breakout"'
        ),
    )
    name: str = Field(min_length=1, description="中文名")
    side: LadderColumn = Field(
        description="该类别显示在「参考价位」（upcoming）还是「已发生」（past）一侧"
    )


class LadderItem(FrozenModel):
    """梯度图上的一个条目。"""

    price: PosFloat
    cat: str = Field(min_length=1, description="所属类别 id，必须出现在 categories 里")
    label: str = Field(min_length=1, description="短标签，如「周 POC」")
    detail: str = Field(description="一句说明，可为空串")
    strength: LadderStrength
    priority: Annotated[int, Field(ge=0, le=100, strict=True)] = Field(
        description="优先级，越大越优先（自定基线，配置）"
    )
    side: LadderSide = Field(
        description="价位在现价上方为 resistance，下方为 support；无方向含义为 neutral"
    )
    amount_m: float | None = Field(description="该条目对应的名义金额，百万美元；不适用为 null")
    kv: tuple[tuple[str, str], ...] = Field(
        description="悬停明细：[[键, 值], ...]，都是已格式化的字符串"
    )
    time_ms: Ms | None = Field(
        default=None,
        description="已发生条目的发生时刻（拐点确认、破位确认、背离出现、套单进场）；"
        "参考价位为 null",
    )
    dir: LadderDir | None = Field(
        default=None,
        description="已发生条目的方向：1 偏多 / 向上，-1 偏空 / 向下，0 无方向；参考价位为 null",
    )


class LadderBlock(FrozenModel):
    """ladder 块 payload。"""

    price: PosFloat | None = Field(description="生成时的现价；条目的 side 以它为准")
    bucket_usd: PosFloat = Field(
        description="后端合并相邻条目用的最小价位粒度，美元（前端步长不小于它）"
    )
    categories: tuple[LadderCategory, ...]
    upcoming: tuple[LadderItem, ...] = Field(
        description="参考价位：仍有参考意义的价位，可能已经到过或收回过；"
        "按 price 降序，同价按 priority 降序"
    )
    past: tuple[LadderItem, ...] = Field(
        description="已发生结构；按 price 降序，同价按 time_ms 降序。每条必带 time_ms 与 dir"
    )
    view_pct: PosFloat = Field(
        default=DEFAULT_VIEW_PCT,
        description="前端默认只显示现价 ±view_pct% 内的条目（可切换「显示全部」）；自定基线 15",
    )
    rule_version: Annotated[str, Field(min_length=1)] | None = Field(
        default=None,
        description=(
            "产出这些条目的规则版本。market 侧为 `{market 规则}+{结构规则}`，"
            "没有结构类条目时只有前一个；"
            "chain 侧为链上梯度图规则版本。null 表示旧快照没有记录"
        ),
    )

    @model_validator(mode="after")
    def _items_reference_categories(self) -> Self:
        ids = [c.id for c in self.categories]
        if len(ids) != len(set(ids)):
            raise ValueError(f"categories 的 id 重复: {ids}")
        for column in ("upcoming", "past"):
            allowed = {c.id for c in self.categories if c.side == column}
            unknown = sorted({i.cat for i in getattr(self, column)} - allowed)
            if unknown:
                raise ValueError(
                    f"{column} 里有未在 categories 声明（或侧别不符）的类别: {unknown}"
                )
        if any(item.time_ms is None or item.dir is None for item in self.past):
            raise ValueError("past 里的条目必须带 time_ms 与 dir")
        return self
