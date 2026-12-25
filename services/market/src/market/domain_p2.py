"""P2 领域类型：任意周期聚合条、强平桶、背离 / 套单（计算器输出）、以及存储用的记录类型。

P1 的类型在 `market.domain`（那个文件已接近行数上限，P2 的另放这里）。本文件在 P2 地基阶段定稿，
结构引擎、哨兵、采集器、存储、运行时都依赖它，**不许改签名**。

通用约定同 `market.domain`：全部 frozen、序列一律 tuple、时间为 UTC 毫秒、`*_base` 是标的币数量、
`*_usd` 是美元金额、价格美元；可空字段为 None 表示「没有 / 算不出」，不许补 0。
方向 `dir`：1 向上 / 偏多，-1 向下 / 偏空。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

from market.domain import MarketKind, Venue
from sentinelkit.delivery import Delivery, DeliveryStatus
from sentinelkit.reexport import rehome

__all__ = [
    "TIMEFRAMES",
    "TIMEFRAME_MS",
    "BarAgg",
    "CalcStateRecord",
    "Delivery",
    "DeliveryStatus",
    "Divergence",
    "DivergenceKind",
    "DivergenceVerdict",
    "ExpiryStat",
    "LiqBucket",
    "PartialFlow",
    "Timeframe",
    "Trap",
    "TrapSide",
    "TrapStatus",
    "TrapStrength",
]

Timeframe = Literal["15m", "1h", "4h", "1d", "1w"]
"""聚合周期。全部按 UTC 对齐：15m / 1h / 4h 对齐整点倍数，1d 为 UTC 自然日，1w 自周一 00:00 起。"""

_MIN_MS: Final = 60_000
TIMEFRAMES: Final[tuple[Timeframe, ...]] = ("15m", "1h", "4h", "1d", "1w")
TIMEFRAME_MS: Final[Mapping[Timeframe, int]] = MappingProxyType(
    {
        "15m": 15 * _MIN_MS,
        "1h": 60 * _MIN_MS,
        "4h": 240 * _MIN_MS,
        "1d": 1_440 * _MIN_MS,
        "1w": 10_080 * _MIN_MS,
    }
)
"""周期 → 毫秒长度。"""


@dataclass(frozen=True, slots=True)
class PartialFlow:
    """一根聚合条里只有一部分分钟带买卖量时，已知的那一部分。

    只给「容得下缺口」的判断用：缺口里的成交就算全是反方向，净量也只会偏 `gap_vol_base`，
    所以 `|net_base| > gap_vol_base` 时净买的正负是确定的，否则不确定。

    Attributes:
        net_base: 有买卖量的那些分钟，主动净买入合计，标的币数量。
        gap_vol_base: 缺买卖量的那些分钟，成交量合计，标的币数量；连 1m 条都没有的分钟不知道量，
            不在里面（与买卖量齐全的条缺几根 1m 条时一样，只由覆盖度下限管着）。
        minutes: 有买卖量的分钟数。
    """

    net_base: float
    gap_vol_base: float
    minutes: int


@dataclass(frozen=True, slots=True)
class BarAgg:
    """一根**已收盘**的任意周期聚合条（由 1m 条聚合，或由场所的高周期 K 线转换而来）。

    Attributes:
        venue / market / symbol: 来源序列（场所、现货或永续、标的）。
        timeframe: 周期。
        open_ms: 开盘时刻（UTC 对齐，见 `Timeframe`）；覆盖 `[open_ms, open_ms + 周期长度)`。
        open / high / low / close: 美元。缺分钟时 open 取桶内第一根现存 1m 条的开盘价、
            close 取最后一根现存 1m 条的收盘价。
        vol_base: 成交量，标的币数量（桶内现存 1m 条之和）。
        buy_base / sell_base: 主动买入 / 卖出量，标的币数量。桶内**任何一根** 1m 条缺买卖量，
            或该条来自场所的高周期 K 线（不带买卖量），两者都为 None——不许用残缺之和冒充。
            两者同时为 None 或同时有值。
        minutes: 实际参与聚合的 1m 条数；等于周期分钟数表示无缺口。由高周期 K 线转换来的条
            视为无缺口（等于周期分钟数）。
        partial_flow: 只有一部分分钟带买卖量时，已知的那一部分；全部都带、或一分钟都没有时为 None。
            它不影响 `buy_base` / `sell_base` / `net_base`：要求完整的计算照旧当作没有买卖量。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    timeframe: Timeframe
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_base: float
    buy_base: float | None = None
    sell_base: float | None = None
    minutes: int = 0
    partial_flow: PartialFlow | None = None

    @property
    def close_ms(self) -> int:
        """收盘时刻 = `open_ms + 周期长度`（该条在这一刻才算已收盘、才可被使用）。"""
        return self.open_ms + TIMEFRAME_MS[self.timeframe]

    @property
    def net_base(self) -> float | None:
        """主动净买入 = buy_base − sell_base（该条的 CVD 增量）；缺买卖量为 None。"""
        if self.buy_base is None or self.sell_base is None:
            return None
        return self.buy_base - self.sell_base

    @property
    def expected_minutes(self) -> int:
        """该周期应有的 1m 条数。"""
        return TIMEFRAME_MS[self.timeframe] // _MIN_MS

    @property
    def flow_coverage(self) -> float | None:
        """带买卖量的分钟数 ÷ 周期分钟数；只在买卖量缺了一部分（`partial_flow` 有值）时给出。"""
        if self.partial_flow is None:
            return None
        return self.partial_flow.minutes / self.expected_minutes


@dataclass(frozen=True, slots=True)
class LiqBucket:
    """强平流按 1 分钟聚合的多空强平额。

    Attributes:
        venue: 场所（P2 为 "binance" 与 "bybit" 的 U 本位永续）。
        open_ms: 整分钟；覆盖 `[open_ms, open_ms + 60_000)`，按强平成交时间归桶。
        long_usd: **多头被强平**的名义金额，美元（强平单为卖单）。
        short_usd: **空头被强平**的名义金额，美元（强平单为买单）。
        events: 该分钟收到的强平条数。
        complete: 这一分钟内连接始终在线为 True；断线 / 订阅后的第一个不完整分钟为 False。
            `complete=False` 的桶照常落库，但不计入基线均值。
        lower_bound: 该所的流是抽样 / 限频快照（每个时间片只推一条等），数值只是**下限估计**；
            由采集器对照官方文档核实后如实填写，口径文案据此注明。
    """

    venue: Venue
    symbol: str
    open_ms: int
    long_usd: float
    short_usd: float
    events: int
    complete: bool
    lower_bound: bool

    @property
    def total_usd(self) -> float:
        """多空合计强平额，美元。"""
        return self.long_usd + self.short_usd


@dataclass(frozen=True, slots=True)
class ExpiryStat:
    """某交割日在某次期权计算时的痛点与持仓（`maxpain_shift` 规则对比 24 小时前用）。

    Attributes:
        ts_ms: 期权链快照时刻。
        expiry: 交割日，ISO 日期（UTC），同契约 `ExpiryRow.expiry`。
        max_pain: 痛点价，美元；算不出为 None。
        oi_base: 该交割日未平仓量，标的币数量。
    """

    symbol: str
    ts_ms: int
    expiry: str
    max_pain: float | None
    oi_base: float


DivergenceKind = Literal["bearish", "bullish"]
DivergenceVerdict = Literal["tentative", "pending", "confirmed", "expired"]
"""背离判定：
- tentative：出现时第二个极值那根量能 < 规则下限（先按假）；
- pending：出现时量能达标，等待放量确认；
- confirmed：`confirm_bars` 根内出现放量的顺向 K 线；
- expired：到期仍未确认。
tentative / pending 之后只会改判为 confirmed 或 expired，改判后不再变化。"""


@dataclass(frozen=True, slots=True)
class Divergence:
    """一次 CVD 背离（规格 3.5，1H）。

    Attributes:
        key: 稳定标识 `"{kind}:{second_ms}"`（同一背离改判前后不变，哨兵去重键用它）。
        kind / dir: bearish（看跌，dir = -1）：价格创 lookback 内新高而 CVD 未创新高；
            bullish（看涨，dir = 1）相反。
        first_ms / first_px / first_cvd: 被比较的前一个极值所在 K 线的开盘时刻、极值价、
            该 K 线收盘时的累计 CVD（标的币数量，相对计算器自己的起点）。
        second_ms / second_px / second_cvd: 创新高（新低）的那根 K 线，口径同上。
        detected_ms: 出现时刻 = 第二个极值那根 K 线的收盘时刻。
        vol_rel: 第二个极值那根成交量 ÷ 同周期 30 日均量；基线不足为 None。
        verdict / verdict_ms: 当前判定及其生效时刻（改判那根 K 线的收盘时刻）。
        expires_ms: 最迟改判时刻 = detected_ms + confirm_bars × 周期长度。
    """

    key: str
    kind: DivergenceKind
    dir: Literal[1, -1]
    first_ms: int
    first_px: float
    first_cvd: float
    second_ms: int
    second_px: float
    second_cvd: float
    detected_ms: int
    vol_rel: float | None
    verdict: DivergenceVerdict
    verdict_ms: int
    expires_ms: int


TrapSide = Literal["long", "short"]
TrapStatus = Literal["open", "tentative", "trapped", "in_profit", "archived"]
"""套单状态：
- open：进场后价格仍在成本区内（或尚无 4H 收盘离开）；
- tentative：收盘已不利地离开成本区，但离开那根量能 < 规则下限（先标待定）；
- trapped：被套（不利方向离开且量能达标，或 tentative 之后再次不利收盘）；
- in_profit：有利方向离开成本区；
- archived：跟踪期（72 小时）结束归档，`prev_status` 保留归档前的状态。"""
TrapStrength = Literal["strong", "mid", "weak"]


@dataclass(frozen=True, slots=True)
class Trap:
    """一笔集中进场的持仓（规格 3.6，4H）。

    Attributes:
        key: 稳定标识 `"{venue}:{side}:{entry_ms}"`。
        venue: OI 异常放大的场所。
        side: 该 K 线永续主动净买 > 0 判多单 "long"，< 0 判空单 "short"。
        entry_ms: 进场那根 4H K 线的开盘时刻；`detected_ms` 是它的收盘时刻。
        zone_lo / zone_hi: 成本区 = 该 K 线的 [low, high]，美元。
        oi_delta_base: 该 K 线内的 OI 增量，标的币数量。
        oi_p90_base: 触发时该所近 30 天 4H OI 增量的分位阈值（规则 `oi_pctl`，默认 P90）。
        net_base: 该 K 线永续主动净买量，标的币数量（符号决定 side）；`flow_coverage` 有值时只含
            有买卖量的那些分钟。
        strength / strength_ratio: 进场后 `strength_bars` 根内现货 CVD ÷ 均量及其分档；
            根数未满或缺现货买卖量时两者为 None。
        status / status_ms: 当前状态及其生效时刻（对应 4H K 线的收盘时刻）。
        prev_status: 上一个状态；刚出现时为 None。
        expires_ms: 归档时刻 = detected_ms + 跟踪期。
        flow_coverage: 进场那根缺了几分钟买卖量、但缺口改变不了方向时，带买卖量的分钟占比；
            买卖量齐全的为 None。
    """

    key: str
    venue: Venue
    side: TrapSide
    entry_ms: int
    detected_ms: int
    zone_lo: float
    zone_hi: float
    oi_delta_base: float
    oi_p90_base: float
    net_base: float
    strength: TrapStrength | None
    strength_ratio: float | None
    status: TrapStatus
    status_ms: int
    prev_status: TrapStatus | None
    expires_ms: int
    flow_coverage: float | None = None


@dataclass(frozen=True, slots=True)
class CalcStateRecord:
    """落库的计算器状态（重启恢复与回放核对用）。

    Attributes:
        key: 状态键，如 "range:4h"、"breakout:1h"、"wave"、"zigzag:small"、"divergence"、
            "traps:binance"（见 `market.calc.states.STATE_KEYS`）。
        rule_version: 写入时的结构规则版本；与当前规则版本不一致时运行时应丢弃并从零重建。
        cursor_ms: 该状态已处理到的最后一根 K 线的开盘时刻。
        payload: 状态的 JSON 文本（`market.calc.states.dump_state` 的输出）。
        saved_ms: 写入时刻。
    """

    key: str
    rule_version: str
    cursor_ms: int
    payload: str
    saved_ms: int


rehome(__name__, Delivery)  # 投递记录的定义在 sentinelkit（推送层共用），对外名字仍是本模块
