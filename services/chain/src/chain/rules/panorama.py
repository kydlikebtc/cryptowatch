"""规则 `panorama_v1.json`：六个视图、四层足迹、大额成交分档、体积上限（规格第 8 节，自定基线）。"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Self

from pydantic import Field, model_validator

from chain.rules._base import Pos, PosInt, RuleDoc, RuleModel, load_rule_doc, parse_rule_doc
from contract import MAX_LAYER_CELLS, PANORAMA_VIEWS, PanoramaViewId

__all__ = [
    "PANORAMA_FILE",
    "BigRules",
    "HlFootprintRules",
    "PanoramaRules",
    "SeriesRef",
    "ViewRules",
    "load_panorama_rules",
    "parse_panorama_rules",
]

PANORAMA_FILE: Final = "panorama_v1.json"
_DAY_MIN: Final = 1_440


class SeriesRef(RuleModel):
    """只读市场库里的一条 1 分钟序列。"""

    venue: str = Field(min_length=1)
    market: str = Field(pattern=r"^(spot|perp)$")

    @property
    def key(self) -> str:
        """块里的写法，如 "binance.perp"。"""
        return f"{self.venue}.{self.market}"


class ViewRules(RuleModel):
    """一个视图的网格。"""

    id: PanoramaViewId
    col_min: PosInt = Field(description="列宽，分钟；须整除一天，列才能对齐 UTC")
    cols: PosInt
    bin_usd: Pos = Field(ge=200, description="价格桶宽；依据见规格第 8 节，不小于 200")

    @model_validator(mode="after")
    def _aligned(self) -> Self:
        if _DAY_MIN % self.col_min:
            raise ValueError("col_min 必须整除 1440")
        return self


class HlFootprintRules(RuleModel):
    """被追踪大户足迹。"""

    min_pos_usd: Pos = Field(description="成交前或成交后名义额不小于它的地址才计入")
    entry_min_addresses: PosInt = Field(description="加仓均价每侧至少要有的户数，不够不给")


class BigRules(RuleModel):
    """大额主动成交。历史不可回补：改门槛只影响改动之后的数据。"""

    tiers_usd: tuple[Pos, Pos, Pos] = Field(description="三档母单名义额下限，升序")
    store_bin_usd: Pos = Field(description="落库的价格桶宽，须能整除每个视图的 bin_usd")

    @model_validator(mode="after")
    def _ascending(self) -> Self:
        if not self.tiers_usd[0] < self.tiers_usd[1] < self.tiers_usd[2]:
            raise ValueError("tiers_usd 必须严格升序")
        return self


class PanoramaRules(RuleDoc):
    """`panorama_v1.json`。"""

    primary: SeriesRef = Field(description="K 线来源")
    net_series: tuple[SeriesRef, ...] = Field(
        min_length=1, description="主动净量与 CVD 泳道用的序列"
    )
    views: tuple[ViewRules, ...] = Field(description="固定六个，顺序同 PANORAMA_VIEWS")
    quad_min_col_min: PosInt = Field(description="列宽小于它的视图没有四象限层与 OI 泳道")
    hl: HlFootprintRules
    big: BigRules
    max_cells: PosInt = Field(le=MAX_LAYER_CELLS, description="每层每视图的单元上限")
    sig_digits: PosInt = Field(description="单元与泳道数值的有效数字")
    max_bytes: PosInt = Field(description="整块序列化后的体积上限")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if tuple(view.id for view in self.views) != PANORAMA_VIEWS:
            raise ValueError(f"views 必须依次为 {list(PANORAMA_VIEWS)}")
        if any(view.bin_usd % self.big.store_bin_usd for view in self.views):
            raise ValueError("big.store_bin_usd 必须能整除每个视图的 bin_usd")
        return self


def parse_panorama_rules(raw: str | bytes) -> PanoramaRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, PanoramaRules, PANORAMA_FILE)


def load_panorama_rules(path: Path | None = None) -> PanoramaRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(PanoramaRules, PANORAMA_FILE, path)
