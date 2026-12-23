"""panorama 块 payload（P3 规格第 8 节 / 9.4，`panorama-1.0`，cadence 60s）：主战区全景图数据。

六个视图固定都在，前端的缩放 = 切换视图 + 视图内连续缩放。为控制体积，K 线与足迹单元用定长数组：
`col` 是列下标（0 起，列起点 = `start_ms + col × col_ms`），`bin_px` 是价格桶下沿。

- 单元与泳道数值保留 4 位有效数字；K 线与价位是原值。
- 每层每视图至多 1,200 个单元（超出时丢弃绝对值最小的）；单元按 `(col, bin_px[, tier])` 升序。
- 只含**已收盘**的列：视图的右边界 `start_ms + cols × col_ms` 是最近一个已走完的列边界。
- 数量单位都是标的币；净量带符号（买为正），其余为非负。
- 层为 null 表示「这一层在该视图没有数据」（如 `1h` 视图没有四象限，大额成交上线前没有历史）。

`net`、`quad` 是由公开成交与持仓量推断的（全市场推断），`hl` 是被追踪地址的实测，`big` 是大额主动
成交（不是「巨鲸」：拆单识别不出来，做市对冲单会被计入）。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat, Symbol

PanoramaViewId = Literal["1h", "4h", "12h", "24h", "72h", "7d"]
PANORAMA_VIEWS: Final[tuple[PanoramaViewId, ...]] = ("1h", "4h", "12h", "24h", "72h", "7d")
MAX_LAYER_CELLS: Final = 1_200

BigTier = Annotated[int, Field(ge=1, le=3, strict=True)]
Candle = tuple[Ms, PosFloat, PosFloat, PosFloat, PosFloat, NonNegFloat]
"""`[open_ms, open, high, low, close, vol_btc]`。"""
NetCell = tuple[NonNegInt, NonNegFloat, float]
"""`[col, bin_px, net_btc]`。"""
QuadCell = tuple[NonNegInt, NonNegFloat, NonNegFloat, NonNegFloat, NonNegFloat, NonNegFloat]
"""`[col, bin_px, open_long, close_long, open_short, close_short]`，|ΔOI| 币数量，单边。"""
HlCell = tuple[NonNegInt, NonNegFloat, NonNegFloat, NonNegFloat, NonNegFloat, NonNegFloat]
"""`[col, bin_px, l_add, l_sub, s_add, s_sub]`：多头加 / 减、空头加 / 减，币数量。"""
BigCell = tuple[NonNegInt, NonNegFloat, BigTier, NonNegFloat, NonNegFloat]
"""`[col, bin_px, tier, buy_btc, sell_btc]`；tier 1–3 对应 `tiers_usd` 的三档。"""


class NetLayer(FrozenModel):
    """主动净量（全市场推断）。"""

    venues_used: tuple[str, ...] = Field(description='参与的序列，如 "binance.perp"')
    cells: tuple[NetCell, ...] = Field(max_length=MAX_LAYER_CELLS)


class QuadLayer(FrozenModel):
    """四象限足迹（全市场推断）：价 × OI × 主动量归为开多 / 平多 / 开空 / 平空。"""

    unknown_pct: Annotated[float, Field(ge=0, le=100)] | None = Field(
        description="方向不明、没有入图的 |ΔOI| 占比；全窗口没有 ΔOI 为 null"
    )
    cells: tuple[QuadCell, ...] = Field(max_length=MAX_LAYER_CELLS)


class HlLayer(FrozenModel):
    """被追踪大户足迹（实测）：只覆盖被追踪地址。"""

    min_pos_usd: PosFloat = Field(description="成交前或成交后名义额不小于它的地址才计入")
    cells: tuple[HlCell, ...] = Field(max_length=MAX_LAYER_CELLS)


class BigLayer(FrozenModel):
    """大额主动成交（母单口径，三所合计）。"""

    tiers_usd: tuple[PosFloat, PosFloat, PosFloat] = Field(description="三档的名义额下限，升序")
    since_ms: Ms = Field(description="采集上线时刻；更早没有数据（历史不可回补）")
    cells: tuple[BigCell, ...] = Field(max_length=MAX_LAYER_CELLS)


class PanoramaLanes(FrozenModel):
    """时间泳道：每个数组的长度都等于 `cols`，缺的列为 null。"""

    cvd_btc: tuple[float | None, ...] = Field(
        description="每列的主动净量（**不是**累计值），与 net 层同一组序列"
    )
    oi_btc: tuple[NonNegFloat | None, ...] = Field(
        description="列末的三所 OI 合计，单边；1h 视图全部为 null"
    )
    liq_long_usd_m: tuple[NonNegFloat | None, ...] = Field(description="该列多头被强平额")
    liq_short_usd_m: tuple[NonNegFloat | None, ...] = Field(description="该列空头被强平额")
    liq_lower_bound: bool | None = Field(
        description="强平额是否含抽样流（只是下限）；没有强平数据为 null"
    )


class PanoramaView(FrozenModel):
    """一个视图。"""

    id: PanoramaViewId
    col_ms: Annotated[int, Field(gt=0, strict=True)] = Field(description="列宽，毫秒")
    cols: Annotated[int, Field(gt=0, strict=True)] = Field(description="列数")
    start_ms: Ms = Field(description="第 0 列的起点，按 col_ms 对齐 UTC")
    bin_usd: PosFloat = Field(description="价格桶宽")
    candles: tuple[Candle, ...] = Field(
        description="主场所 K 线，按 open_ms 升序；库里缺的列直接缺失，不补"
    )
    net: NetLayer | None
    quad: QuadLayer | None
    hl: HlLayer | None
    big: BigLayer | None
    lanes: PanoramaLanes

    @model_validator(mode="after")
    def _grid(self) -> Self:
        if self.start_ms % self.col_ms:
            raise ValueError("start_ms 必须按 col_ms 对齐")
        times = [c[0] for c in self.candles]
        end_ms = self.start_ms + self.cols * self.col_ms
        if times != sorted(set(times)) or any(
            t < self.start_ms or t >= end_ms or t % self.col_ms for t in times
        ):
            raise ValueError("candles 必须按 open_ms 严格升序、对齐列宽且落在视图范围内")
        lanes = self.lanes
        lengths = {len(lanes.cvd_btc), len(lanes.oi_btc)}
        lengths |= {len(lanes.liq_long_usd_m), len(lanes.liq_short_usd_m)}
        if lengths != {self.cols}:
            raise ValueError("泳道数组的长度必须等于 cols")
        return self

    @model_validator(mode="after")
    def _cells(self) -> Self:
        keyed: dict[str, list[tuple[float, ...]]] = {}
        if self.net is not None:
            keyed["net"] = [c[:2] for c in self.net.cells]
        if self.quad is not None:
            keyed["quad"] = [c[:2] for c in self.quad.cells]
        if self.hl is not None:
            keyed["hl"] = [c[:2] for c in self.hl.cells]
        if self.big is not None:
            keyed["big"] = [c[:3] for c in self.big.cells]
        for name, keys in keyed.items():
            if keys != sorted(set(keys)):
                raise ValueError(f"{name}.cells 必须按 (col, bin_px[, tier]) 严格升序")
            if keys and keys[-1][0] >= self.cols:
                raise ValueError(f"{name}.cells 的列下标超出 cols")
        return self


class PanoramaBlock(FrozenModel):
    """panorama 块 payload。"""

    symbol: Symbol
    as_of_ms: Ms = Field(description="本轮计算的时刻")
    rule_version: str = Field(min_length=1)
    primary_venue: str = Field(min_length=1, description='K 线来源，如 "binance.perp"')
    views: tuple[PanoramaView, ...] = Field(description="固定六个，顺序同 PANORAMA_VIEWS")

    @model_validator(mode="after")
    def _six_views(self) -> Self:
        if tuple(v.id for v in self.views) != PANORAMA_VIEWS:
            raise ValueError(f"views 必须依次为 {list(PANORAMA_VIEWS)}")
        return self
