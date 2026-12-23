"""序列类型与读取协议（P4 规格 2.2）。地基阶段定稿，**不许改签名**。

通用约定（全包适用）：

- 时间一律 UTC 毫秒；价格美元；`*_base` 是标的币数量（BTC 就是枚数），`*_usd` 是美元（不是百万）；
  `*_pct` 是百分数（1.5 表示 1.5%）。
- 缺数据是 None 或「序列里没有这一项」，**绝不补 0、不前值填充**。
- 窗口按**可得时刻左开右闭** `(start_ms, end_ms]`：K 线的可得时刻是收盘时刻，点的可得时刻是
  `avail_ms`。这样「截至 t 的近 24 小时」就是 `(t − 24h, t]`，恰好含收盘在 t 的那一根。
  注意与行情库仓储的「按开盘时刻左闭右开」不同，两个读取器实现各自换算。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal, Protocol

__all__ = [
    "DAY_MS",
    "HOUR_MS",
    "MINUTE_MS",
    "OFFICIAL_STEP_H",
    "OFFICIAL_STEP_MS",
    "TF_MS",
    "Bar",
    "Point",
    "SeriesReader",
    "Tf",
    "bucket_open",
    "is_hour_grid",
    "is_official",
    "official_grid",
    "official_slot",
]

Tf = Literal["15m", "1h", "4h", "1d", "1w"]
"""K 线周期，全部按 UTC 对齐；1w 自周一 00:00 起。"""

MINUTE_MS: Final = 60_000
HOUR_MS: Final = 60 * MINUTE_MS
DAY_MS: Final = 24 * HOUR_MS
_WEEK_MS: Final = 7 * DAY_MS
# 1970-01-01 是周四：第一个周一是 1970-01-05，即纪元后 4 天。
_WEEK_ANCHOR_MS: Final = 4 * DAY_MS

TF_MS: Final[Mapping[Tf, int]] = MappingProxyType(
    {"15m": 15 * MINUTE_MS, "1h": HOUR_MS, "4h": 4 * HOUR_MS, "1d": DAY_MS, "1w": _WEEK_MS}
)
"""周期 → 毫秒长度。"""

OFFICIAL_STEP_H: Final = 4
OFFICIAL_STEP_MS: Final = OFFICIAL_STEP_H * HOUR_MS
"""正式格的步长：UTC 0 / 4 / 8 / 12 / 16 / 20 点。"""


@dataclass(frozen=True, slots=True)
class Bar:
    """一根**已收盘**的 K 线。

    Attributes:
        open_ms: 开盘时刻（UTC 对齐）。
        close_ms: 收盘时刻 = `open_ms + 周期长度`；也是它的可得时刻。
        open / high / low / close: 美元。
        vol_base: 成交量，标的币数量。
        buy_base / sell_base: 主动买入 / 卖出量，标的币数量。来源不提供（如 Coinbase）或窗口内
            有分钟缺买卖量时两者同为 None；不许只有一个有值。
        coverage: 实际有数据的分钟数 ÷ 周期应有分钟数，0–1。来自交易所历史 K 线接口的条视为 1。
    """

    open_ms: int
    close_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_base: float
    buy_base: float | None
    sell_base: float | None
    coverage: float

    def __post_init__(self) -> None:
        if self.close_ms <= self.open_ms:
            raise ValueError(f"close_ms 必须晚于 open_ms: {self.open_ms} → {self.close_ms}")
        if (self.buy_base is None) != (self.sell_base is None):
            raise ValueError(
                f"buy_base 与 sell_base 必须同时有值或同时缺失: open_ms={self.open_ms}"
            )
        if not 0 <= self.coverage <= 1:
            raise ValueError(f"coverage 必须在 [0, 1]: {self.coverage}")

    @property
    def net_base(self) -> float | None:
        """主动净买入 = `buy_base − sell_base`（该条的 CVD 增量）；缺买卖量为 None。"""
        if self.buy_base is None or self.sell_base is None:
            return None
        return self.buy_base - self.sell_base


@dataclass(frozen=True, slots=True)
class Point:
    """点序列里的一个点（数值或类别，至少一项非空）。

    Attributes:
        ts_ms: 数据所描述的时刻（快照时刻、统计周期末、日度序列的那一天的起点等，见序列清单）。
        avail_ms: 可得时刻——这条数据最早什么时候能被看到；不早于 `ts_ms`。
        value: 数值；单位见 `quant.factors.spec.METRICS`。类别序列为 None。
        text: 类别取值；数值序列为 None。
    """

    ts_ms: int
    avail_ms: int
    value: float | None
    text: str | None

    def __post_init__(self) -> None:
        if self.value is None and self.text is None:
            raise ValueError(f"value 与 text 至少一项非空: ts_ms={self.ts_ms}")
        if self.value is not None and not math.isfinite(self.value):
            raise ValueError(f"value 必须是有限数: ts_ms={self.ts_ms} value={self.value}")
        if self.avail_ms < self.ts_ms:
            raise ValueError(f"avail_ms 不能早于 ts_ms: {self.ts_ms} → {self.avail_ms}")


class SeriesReader(Protocol):
    """因子与条件函数唯一的数据入口。线上由 `market.p4.reader`、离线由 `research.reader` 实现。

    实现方必须遵守：
    - 只返回**已收盘**的条；聚合周期（4h / 1d / 1w）按 UTC 对齐向上聚合，覆盖度写进 `coverage`；
    - 窗口内没有数据返回空元组，不报错、不补齐；序列可以有缺口；
    - 同样的参数永远返回同样的结果（幂等、无副作用），返回值不可变；
    - `start_ms ≥ end_ms` 返回空元组。
    """

    @property
    def symbol(self) -> str:
        """标的 base 币种代号，大写，如 "BTC"。用普通属性或 dataclass 字段实现都行。"""
        ...

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """`close_ms ∈ (start_ms, end_ms]` 的已收盘条，按 `open_ms` 升序。

        Args:
            venue: "binance" / "bybit" / "okx" / "coinbase" / "hyperliquid"。
            market: "perp" 永续、"spot" 现货、"mark" 永续标记价（量恒为 0，只用价格）。
            tf: 周期。
            start_ms / end_ms: 窗口，按收盘时刻左开右闭。
        """
        ...

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """`avail_ms ∈ (start_ms, end_ms]` 的点，按 `(avail_ms, ts_ms)` 升序。

        Args:
            metric: 序列名，必须登记在 `quant.factors.metrics.METRICS`。
            start_ms / end_ms: 窗口，按可得时刻左开右闭。
        """
        ...


def bucket_open(ts_ms: int, tf: Tf) -> int:
    """`ts_ms` 所在桶的开盘时刻（UTC 对齐，周线自周一 00:00 起）。"""
    length = TF_MS[tf]
    anchor = _WEEK_ANCHOR_MS if tf == "1w" else 0
    return (ts_ms - anchor) // length * length + anchor


def is_hour_grid(ts_ms: int) -> bool:
    """是否为面板网格（整点）。"""
    return ts_ms % HOUR_MS == 0


def is_official(ts_ms: int) -> bool:
    """是否为正式格：UTC 0 / 4 / 8 / 12 / 16 / 20 点整。其余整点是「小时预览」，不进任何统计。"""
    return ts_ms % OFFICIAL_STEP_MS == 0


def official_slot(ts_ms: int) -> int:
    """所属的正式钟点（0 / 4 / 8 / 12 / 16 / 20）：正式格就是它自己的钟点，预览格取前一个正式钟点。

    `same_slot` 标准化用它分组：预览格（如 09:00）与 08:00 的正式样本比，否则它永远没有基线。
    """
    return ts_ms % DAY_MS // OFFICIAL_STEP_MS * OFFICIAL_STEP_H


def official_grid(start_ms: int, end_ms: int) -> range:
    """`(start_ms, end_ms]` 内的全部正式格时刻，升序。"""
    first = start_ms // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS + OFFICIAL_STEP_MS
    return range(first, end_ms + 1, OFFICIAL_STEP_MS)
