"""derivatives 块 payload（P1 3.2 / P5、P6 规格 1.3，`derivatives-1.2`，60s）：衍生品四卡。

`funding` / `oi` / `spot` 三个列表都是**固定顺序、每个场所恰好一行**；某个场所拿不到数据时
该行仍在，数值字段为 null。`d1` / `d4` / `d24` 一律是「当前值 − N 小时前的值」。

1.1 相对 1.0 的增量（1.0 的 payload 仍能通过校验，新键取空）：
- `OiRow.missing_venues`：合计行改为「当前有值的场所之和」，缺的场所点名；
- `DerivativesBlock.flow_windows`：币安现货与永续近 1 / 4 / 24 小时的主动净买与成交量。
1.2 相对 1.1 的增量：`SpotRow.wall_covered_pct`（挂单墙实际看到的范围），默认 null。
"""

from __future__ import annotations

import itertools
from typing import Annotated, Final, Literal, Self, get_args

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, PosFloat, Tone

FundingVenue = Literal["binance", "bybit", "okx", "hyperliquid"]
OiVenue = Literal["total", "binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid"]
SpotVenue = Literal["binance", "coinbase"]
BasisVenue = Literal["binance", "bybit", "okx"]
BasisAlert = Literal["none", "regular", "super"]
ZoneSide = Literal["buy", "sell"]
WallSide = Literal["bid", "ask"]
WallPersistence = Literal["stable", "new"]

FUNDING_VENUES: Final[tuple[str, ...]] = get_args(FundingVenue)
OI_VENUES: Final[tuple[str, ...]] = get_args(OiVenue)
SPOT_VENUES: Final[tuple[str, ...]] = get_args(SpotVenue)
_TOP_N: Final = 3
_SERIES_MAX_POINTS: Final = 1440
FLOW_WINDOWS_H: Final = (1, 4, 24)
"""`flow_windows` 的三个窗口，小时。"""


def _check_venue_order(name: str, actual: tuple[str, ...], expected: tuple[str, ...]) -> None:
    if actual != expected:
        raise ValueError(f"{name} 必须按固定顺序每个场所一行: 期望 {expected}，实际 {actual}")


class FundingRow(FrozenModel):
    """一个场所的永续资金费率。`state_*` 与 `tone` 三个字段同时有值或同时为 null。"""

    venue: FundingVenue
    rate_8h_pct: float | None = Field(
        description="当前（预测 / 最新）费率折成 8 小时等效，百分数：单期费率 × 8 ÷ interval_h"
    )
    interval_h: PosFloat | None = Field(description="该合约实际结算间隔，小时（HL 为 1）")
    d1: float | None = Field(description="rate_8h_pct 较 1h 前的变化，百分点")
    d4: float | None = Field(description="rate_8h_pct 较 4h 前的变化，百分点")
    d24: float | None = Field(description="rate_8h_pct 较 24h 前的变化，百分点")
    oi_d4_pct: float | None = Field(description="本所 OI（币数量）近 4h 变化幅度")
    px_d4_pct: float | None = Field(description="本所永续价格近 4h 涨跌幅")
    state_code: str | None = Field(
        description="费率状态代码，见行情规则 v1.json 的 funding 段；输入不全为 null"
    )
    state_label: str | None = Field(description="状态中文标签")
    tone: Tone | None

    @model_validator(mode="after")
    def _state_all_or_nothing(self) -> Self:
        given = [v is not None for v in (self.state_code, self.state_label, self.tone)]
        if any(given) and not all(given):
            raise ValueError("state_code / state_label / tone 必须同时有值或同时为 null")
        return self


class OiFlow(FrozenModel):
    """近 24h 的 OI 逐小时归因：每小时的 |ΔOI|（币数量）按「价 × OI」方向累加到四类之一。

    价↑OI↑=开多，价↓OI↓=平多，价↓OI↑=开空，价↑OI↓=平空；
    该小时 CVD 方向与价格方向相反则记入 unknown。五项之和 = 24 个小时的 |ΔOI| 之和。
    """

    open_long: NonNegFloat
    close_long: NonNegFloat
    open_short: NonNegFloat
    close_short: NonNegFloat
    unknown: NonNegFloat


class OiRow(FrozenModel):
    """一个场所（或合计）的永续未平仓量。"""

    venue: OiVenue = Field(
        description='"total" 是当前有值的场所之和，缺的写在 missing_venues；五家全缺时数值为 null'
    )
    oi_btc: NonNegFloat | None = Field(
        description="未平仓量，单边口径，币数量（币本位 / 张数已换算）"
    )
    oi_usd_m: NonNegFloat | None = Field(description="未平仓量，单边口径，百万美元")
    d4_btc: float | None = Field(
        description="oi_btc 较 4h 前的变化；合计行要求计入合计的每个场所 4h 前也有值，否则为 null"
    )
    d24_btc: float | None = Field(description="oi_btc 较 24h 前的变化；合计行的要求同 d4_btc")
    d24_pct: float | None = Field(description="d24_btc ÷ 24h 前的 oi_btc × 100")
    flow_24h: OiFlow | None = Field(
        description="没有 CVD（成交流）的场所、或历史不足 24h 时为 null"
    )
    verdict: str | None = Field(
        description="一句中文结论（如「开多为主」）；flow_24h 为 null 时为 null"
    )
    missing_venues: tuple[OiVenue, ...] = Field(
        default=(),
        description=(
            "合计行没算进去的场所（当前没有值），顺序同 OI_VENUES；其余各行恒为空。"
            "五家全缺时也为空，此时数值字段为 null"
        ),
    )

    @model_validator(mode="after")
    def _missing_consistent(self) -> Self:
        missing = self.missing_venues
        if not missing:
            return self
        if self.venue != "total" or "total" in missing:
            raise ValueError("missing_venues 只能写在 total 行，且不含 total 自己")
        if missing != tuple(v for v in OI_VENUES if v in missing):
            raise ValueError(f"missing_venues 必须按固定顺序、不重复: {missing}")
        if len(missing) == len(OI_VENUES) - 1:
            raise ValueError("全部场所都缺时 missing_venues 应为空，数值字段为 null")
        if self.oi_btc is None:
            raise ValueError("missing_venues 非空时 total 行必须有 oi_btc")
        return self


class FlowWindow(FrozenModel):
    """币安现货与永续在同一个窗口里的主动净买与成交量，币数量。

    两侧用同一个终点，才能相除比较。某一侧的分钟覆盖率低于规则 `spot.min_window_coverage` 时，
    该侧两个字段都为 null。
    """

    hours: int = Field(description="窗口长度，小时：1 / 4 / 24")
    end_ms: Ms | None = Field(description="窗口终点（两侧相同）；两侧都算不出时为 null")
    spot_net_btc: float | None = Field(description="币安现货主动买入量 − 主动卖出量")
    spot_vol_btc: NonNegFloat | None = Field(description="币安现货主动买入量 + 主动卖出量")
    perp_net_btc: float | None = Field(description="币安 U 本位永续主动买入量 − 主动卖出量")
    perp_vol_btc: NonNegFloat | None = Field(description="币安 U 本位永续主动买入量 + 主动卖出量")

    @model_validator(mode="after")
    def _sides_all_or_nothing(self) -> Self:
        spot = (self.spot_net_btc, self.spot_vol_btc)
        perp = (self.perp_net_btc, self.perp_vol_btc)
        if any((net is None) != (vol is None) for net, vol in (spot, perp)):
            raise ValueError("同一侧的 net 与 vol 必须同时有值或同时为 null")
        if self.end_ms is None and any(v is not None for v in (*spot, *perp)):
            raise ValueError("end_ms 为 null 时四个数值必须都为 null")
        return self


class Zone(FrozenModel):
    """现货主动买卖集中区：一个 $500 价格桶 `[lo, hi)` 内的主动净量。"""

    lo: PosFloat = Field(description="桶下沿（含），美元")
    hi: PosFloat = Field(description="桶上沿（不含），美元")
    net_btc: float = Field(description="主动买入量 − 主动卖出量，币数量；符号与 side 一致")
    side: ZoneSide = Field(description="net_btc ≥ 0 为 buy，否则 sell")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.hi <= self.lo:
            raise ValueError(f"hi 必须大于 lo: lo={self.lo}, hi={self.hi}")
        if (self.net_btc >= 0) != (self.side == "buy"):
            raise ValueError(f"net_btc 的符号与 side 不一致: {self.net_btc}, {self.side}")
        return self


class Wall(FrozenModel):
    """现货挂单墙：±3% 内按 $50 聚合后的一档。"""

    side: WallSide = Field(description="bid 为买墙（现价下方），ask 为卖墙（现价上方）")
    price: PosFloat = Field(description="该 $50 档的下沿价，美元")
    btc: NonNegFloat = Field(description="该档挂单量，币数量")
    usd_m: NonNegFloat = Field(description="该档挂单名义金额，百万美元")
    persistence: WallPersistence = Field(
        description="上一轮同侧同价位也在 Top3 为 stable，否则 new"
    )


Zones = Annotated[tuple[Zone, ...], Field(max_length=_TOP_N)]


class SpotRow(FrozenModel):
    """一个场所的现货主动净买卖。Coinbase 的买卖量只能靠成交流累计，基线不足时相关字段为 null。"""

    venue: SpotVenue
    net_24h_btc: float | None = Field(description="近 24h 主动净买入 = buy_24h_btc − sell_24h_btc")
    buy_24h_btc: NonNegFloat | None = Field(description="近 24h 主动买入量")
    sell_24h_btc: NonNegFloat | None = Field(description="近 24h 主动卖出量")
    base_7d_btc: float | None = Field(description="基线：过去 7 个完整 24h 窗口的日均主动净量")
    base_30d_btc: float | None = Field(description="基线：过去 30 个完整 24h 窗口的日均主动净量")
    rate_1h: float | None = Field(description="近 1h 的主动净买入速率，币 / 小时")
    rate_4h: float | None = Field(description="近 4h 的主动净买入速率，币 / 小时")
    rate_24h: float | None = Field(
        description="近 24h 的主动净买入速率，币 / 小时（= net_24h_btc ÷ 24）"
    )
    zones_24h: Zones = Field(description="近 24h 集中区，按 |net_btc| 降序，最多 3 个")
    zones_72h: Zones = Field(
        description="近 72h 集中区，按 |net_btc| 降序，最多 3 个；不足 72h 为空"
    )
    walls: Annotated[tuple[Wall, ...], Field(max_length=2 * _TOP_N)] = Field(
        description="挂单墙：先 ask 后 bid，每侧按 btc 降序最多 3 个"
    )
    wall_covered_pct: PosFloat | None = Field(
        default=None,
        description=(
            "挂单墙实际看到的范围：现价上下各百分之几，两侧取较小的一侧；"
            "没取到订单簿、算出来是 0、或旧快照为 null"
        ),
    )


class BasisVenueRow(FrozenModel):
    """一个场所的当前基差。"""

    venue: BasisVenue
    val_pct: float | None = Field(description="永续标记价 ÷ 本所现货价 − 1，百分数")


class BasisPoint(FrozenModel):
    """基差折线上的一个点。"""

    ts_ms: Ms
    val_pct: float


class BasisInfo(FrozenModel):
    """永续基差。顶层数值取主场所（配置，默认 binance）；30 日统计不足时相应字段为 null。"""

    val_pct: float | None = Field(description="当前基差 = 永续标记价 ÷ 现货价 − 1，百分数")
    z30: float | None = Field(
        description="(val_pct − mean30_pct) ÷ std30_pct；历史不足 30 日为 null"
    )
    mean30_pct: float | None = Field(description="近 30 日基差均值")
    std30_pct: NonNegFloat | None = Field(description="近 30 日基差标准差")
    d1: float | None = Field(description="val_pct 较 1h 前的变化，百分点")
    d4: float | None = Field(description="val_pct 较 4h 前的变化，百分点")
    d24: float | None = Field(description="val_pct 较 24h 前的变化，百分点")
    min24_pct: float | None = Field(description="近 24h 基差最小值")
    max24_pct: float | None = Field(description="近 24h 基差最大值")
    alert: BasisAlert = Field(
        description=(
            "告警级别：标记价基差与永续最新价基差各自按同一组 30 日均值、标准差判档，取较低的一档；"
            "两者方向相反、没有永续最新价、或 val_pct / z30 为 null 时为 none"
        )
    )
    venues: tuple[BasisVenueRow, ...] = Field(
        description="各场所当前基差，顺序 binance, bybit, okx"
    )
    series_24h: Annotated[tuple[BasisPoint, ...], Field(max_length=_SERIES_MAX_POINTS)] = Field(
        description="近 24h 主场所基差序列，按 ts_ms 严格升序；点距由 market 配置决定"
    )

    @model_validator(mode="after")
    def _series_ascending(self) -> Self:
        stamps = [p.ts_ms for p in self.series_24h]
        if any(b <= a for a, b in itertools.pairwise(stamps)):
            raise ValueError("series_24h 必须按 ts_ms 严格升序")
        return self


class DerivativesBlock(FrozenModel):
    """derivatives 块 payload。"""

    funding: tuple[FundingRow, ...] = Field(
        description="固定顺序：binance, bybit, okx, hyperliquid"
    )
    oi: tuple[OiRow, ...] = Field(
        description="固定顺序：total, binance_usdm, bybit, okx, binance_coinm, hyperliquid"
    )
    spot: tuple[SpotRow, ...] = Field(description="固定顺序：binance, coinbase")
    basis: BasisInfo
    rule_version: str = Field(
        min_length=1, description="自定基线规则表版本（费率状态、基差告警阈值等）"
    )
    flow_windows: tuple[FlowWindow, ...] = Field(
        default=(),
        description="币安现货与永续的同口径主动净买，依次为近 1 / 4 / 24 小时；空表示旧快照没有",
    )

    @model_validator(mode="after")
    def _fixed_rows(self) -> Self:
        _check_venue_order("funding", tuple(r.venue for r in self.funding), FUNDING_VENUES)
        _check_venue_order("oi", tuple(r.venue for r in self.oi), OI_VENUES)
        _check_venue_order("spot", tuple(r.venue for r in self.spot), SPOT_VENUES)
        return self

    @model_validator(mode="after")
    def _total_names_the_missing(self) -> Self:
        """合计行点的名与各行对得上。1.0 的合计行缺一家就整行为 null，不点名也合法。"""
        total, *rows = self.oi
        empty = tuple(r.venue for r in rows if r.oi_btc is None)
        listed = [venue for venue in total.missing_venues if venue not in empty]
        if listed:
            raise ValueError(f"missing_venues 列出的场所其实有值: {listed}")
        if total.oi_btc is not None and total.missing_venues != empty:
            raise ValueError(
                f"合计行有值时必须点名全部缺数据的场所: 缺 {empty}，点名 {total.missing_venues}"
            )
        return self

    @model_validator(mode="after")
    def _flow_windows_fixed(self) -> Self:
        hours = tuple(w.hours for w in self.flow_windows)
        if hours and hours != FLOW_WINDOWS_H:
            raise ValueError(f"flow_windows 必须为空或依次为 {FLOW_WINDOWS_H} 小时，实际 {hours}")
        return self
