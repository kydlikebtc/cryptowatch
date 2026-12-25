"""panorama 块 payload（P3 第 8 节 / 9.4、P6 规格 1.4，`panorama-1.1`，60s）：全景图。

六个视图固定都在，前端的缩放 = 切换视图 + 视图内连续缩放。为控制体积，K 线与足迹单元用定长数组：
`col` 是列下标（0 起，列起点 = `start_ms + col × col_ms`），`bin_px` 是价格桶下沿。

- 单元与泳道数值保留 4 位有效数字；K 线与价位是原值。
- 每层每视图至多 1,200 个单元（超出时丢弃绝对值最小的）；单元按 `(col, bin_px[, tier])` 升序。
- 只含**已收盘**的列：视图的右边界 `start_ms + cols × col_ms` 是最近一个已走完的列边界。
  唯一的例外是 1.1 新增的 `live_candle`：当前还没收盘的那一列，单独成一个字段。
- 数量单位都是标的币；净量带符号（买为正），其余为非负。
- 层为 null 表示「这一层在该视图没有数据」（如 `1h` 视图没有四象限，大额成交上线前没有历史）。

`net`、`quad` 是由公开成交与持仓量推断的（全市场推断），`hl` 是被追踪地址的实测，`big` 是大额主动
成交（不是「巨鲸」：拆单识别不出来，做市对冲单会被计入）。

1.1 相对 1.0 的增量是视图的 `live_candle`、`hl_entry` 与 `hl_entry_gap`，默认 null，1.0 的 payload
仍能通过校验。
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, NonNegInt, PosFloat, Symbol

PanoramaViewId = Literal["1h", "4h", "12h", "24h", "72h", "7d"]
PANORAMA_VIEWS: Final[tuple[PanoramaViewId, ...]] = ("1h", "4h", "12h", "24h", "72h", "7d")
HlEntryGap = Literal["source_off", "mark_stale", "few_addresses"]
"""没有加仓统计的原因：HL 停用 / 没有新鲜的 HL 标记价 / 两侧加过仓的户数都不到规则下限。"""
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


class EntrySide(FrozenModel):
    """一侧的加仓统计。只按窗口内的加仓算，**不扣之后的减仓**，文案必须写明。"""

    avg_px: PosFloat = Field(description="按加仓量加权的均价")
    add_btc: PosFloat = Field(description="窗口内的加仓量合计")
    trapped_usd_m: NonNegFloat = Field(
        description=(
            "加仓价位处在亏损一侧（多头高于 ref_px、空头低于 ref_px）的那部分加仓量 × ref_px，"
            "百万美元"
        )
    )
    n: Annotated[int, Field(ge=1, strict=True)] = Field(description="加过仓的户数")


class HlEntryStats(FrozenModel):
    """视图窗口内被追踪地址的加仓统计（实测，只含被追踪地址）。"""

    ref_px: PosFloat = Field(description="判断加仓价位盈亏的参考价，也用来折算 trapped_usd_m")
    long: EntrySide | None = Field(description="没有加仓、或户数少于规则下限为 null")
    short: EntrySide | None = Field(description="同上")
    since_ms: Ms | None = Field(
        default=None,
        description=(
            "统计实际从何时起：窗口内最早一笔被追踪成交所在的分钟；覆盖了整个窗口时等于视图左边界。"
            "中途停机留下的空档不体现；不知道为 null"
        ),
    )
    min_addresses: Annotated[int, Field(ge=1, strict=True)] | None = Field(
        default=None, description="一侧至少要有几户加过仓才给统计；不知道为 null"
    )

    @model_validator(mode="after")
    def _some_side(self) -> Self:
        if self.long is None and self.short is None:
            raise ValueError("long 与 short 至少一侧有值：都没有时整个 hl_entry 应为 null")
        return self

    @model_validator(mode="after")
    def _enough_addresses(self) -> Self:
        floor = self.min_addresses
        if floor is not None and any(s and s.n < floor for s in (self.long, self.short)):
            raise ValueError(f"户数少于 min_addresses（{floor}）的一侧应为 null")
        return self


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
    live_candle: Candle | None = Field(
        default=None,
        description=(
            "当前还没收盘的那一列，open_ms 等于视图右边界；"
            "还没有可用的数据、或旧快照为 null。其余各层不含这一列"
        ),
    )
    hl_entry: HlEntryStats | None = Field(
        default=None, description="窗口内被追踪地址的加仓统计；为 null 的原因见 hl_entry_gap"
    )
    hl_entry_gap: HlEntryGap | None = Field(
        default=None,
        description=(
            "hl_entry 为 null 的原因：source_off HL 停用；mark_stale 没有新鲜的 HL 标记价；"
            "few_addresses 两侧加过仓的户数都不到规则下限。hl_entry 有值时为 null；"
            "两个都是 null 表示旧快照不知道"
        ),
    )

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
        if self.live_candle is not None and self.live_candle[0] != end_ms:
            raise ValueError(f"live_candle 的 open_ms 必须等于视图右边界 {end_ms}")
        lanes = self.lanes
        lengths = {len(lanes.cvd_btc), len(lanes.oi_btc)}
        lengths |= {len(lanes.liq_long_usd_m), len(lanes.liq_short_usd_m)}
        if lengths != {self.cols}:
            raise ValueError("泳道数组的长度必须等于 cols")
        return self

    @model_validator(mode="after")
    def _entry_stats(self) -> Self:
        if self.hl_entry is None:
            return self
        if self.hl_entry_gap is not None:
            raise ValueError("hl_entry 有值时 hl_entry_gap 必须为 null")
        since_ms = self.hl_entry.since_ms
        end_ms = self.start_ms + self.cols * self.col_ms
        if since_ms is not None and not self.start_ms <= since_ms < end_ms:
            raise ValueError("hl_entry.since_ms 必须落在视图窗口内")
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
