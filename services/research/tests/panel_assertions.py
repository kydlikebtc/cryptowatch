"""防未来函数的自动断言（P4 规格 4.6）：确定性、前缀不变、投毒。

写成函数而不是散在用例里，是为了能反过来拿「故意作弊」的因子证明断言真的抓得住。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from quant.factors.panel import PanelRow
from quant.series import HOUR_MS, TF_MS, Bar, Point, SeriesReader, Tf, bucket_open

Build = Callable[[SeriesReader, int], tuple[PanelRow, ...]]
"""（读取器，末格时刻）→ 一段面板；起点由调用方定死。"""


@dataclass(frozen=True)
class Truncated:
    """数据只到 `cut_ms` 的世界：之后的一概不存在，请求多远都一样。"""

    inner: SeriesReader
    cut_ms: int

    @property
    def symbol(self) -> str:
        return self.inner.symbol

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        return self.inner.bars(venue, market, tf, start_ms, min(end_ms, self.cut_ms))

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        return self.inner.points(metric, start_ms, min(end_ms, self.cut_ms))


@dataclass(frozen=True)
class Poisoned:
    """`cut_ms` 之前是真数据，之后全是极端假数据。"""

    inner: SeriesReader
    cut_ms: int

    @property
    def symbol(self) -> str:
        return self.inner.symbol

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        real = self.inner.bars(venue, market, tf, start_ms, min(end_ms, self.cut_ms))
        step = TF_MS[tf]
        first = bucket_open(max(start_ms, self.cut_ms), tf)
        fake = tuple(
            Bar(o, o + step, 1.0, 9e9, 0.01, 9e9, 9e9, 9e9, 0.0, 1.0)
            for o in range(first, end_ms - step + 1, step)
            if o + step > max(start_ms, self.cut_ms)
        )
        return (*real, *fake)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        real = self.inner.points(metric, start_ms, min(end_ms, self.cut_ms))
        first = max(start_ms, self.cut_ms) // HOUR_MS * HOUR_MS + HOUR_MS
        fake = tuple(Point(t, t, 9e9, None) for t in range(first, end_ms + 1, HOUR_MS))
        return (*real, *fake)


def first_difference(left: tuple[PanelRow, ...], right: tuple[PanelRow, ...]) -> str | None:
    """两段面板第一处不同的单元；完全相同为 None。"""
    if [row.ts_ms for row in left] != [row.ts_ms for row in right]:
        return f"格数不同: {len(left)} 与 {len(right)}"
    for one, two in zip(left, right, strict=True):
        for a, b in zip(one.values, two.values, strict=True):
            if a != b:
                return f"{a.factor_id} 在 {a.ts_ms}: {a} 与 {b}"
    return None


def _upto(rows: tuple[PanelRow, ...], cut_ms: int) -> tuple[PanelRow, ...]:
    return tuple(row for row in rows if row.ts_ms <= cut_ms)


def assert_deterministic(build: Build, reader: SeriesReader, end_ms: int) -> None:
    """同一份数据算两次，逐值相同。"""
    diff = first_difference(build(reader, end_ms), build(reader, end_ms))
    assert diff is None, f"两次运行不同: {diff}"


def assert_prefix_invariant(build: Build, reader: SeriesReader, cut_ms: int, end_ms: int) -> None:
    """数据截断到 `cut_ms` 得到的面板，等于全量面板里 `ts_ms ≤ cut_ms` 的部分。"""
    full = _upto(build(reader, end_ms), cut_ms)
    diff = first_difference(full, build(Truncated(reader, cut_ms), cut_ms))
    assert diff is None, f"截断后变了，用到了未来数据: {diff}"


def assert_poison_proof(build: Build, reader: SeriesReader, cut_ms: int) -> None:
    """在 `cut_ms` 之后追加极端假数据，`cut_ms` 及之前的格不变。"""
    diff = first_difference(build(reader, cut_ms), build(Poisoned(reader, cut_ms), cut_ms))
    assert diff is None, f"投毒后变了，用到了未来数据: {diff}"
