"""时间网格：粒度换算、窗口对齐、按页切窗、去重排序。全部是纯函数。

三所的历史接口在 `limit` 小于窗口点数时都只留**较新**的一端，所以翻页不靠游标，而是把窗口
切成每段恰好不超过一页的小窗口逐段取：与返回顺序无关，也能从任意一段续传。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import Final, Protocol

from chain.domain import DataRes

__all__ = [
    "HOUR_MS",
    "MINUTE_MS",
    "STEP_MS",
    "HasTs",
    "align",
    "ceil_to",
    "data_res",
    "finalize",
    "floor_to",
    "page_windows",
]

MINUTE_MS: Final = 60_000
HOUR_MS: Final = 60 * MINUTE_MS
STEP_MS: Final[Mapping[DataRes, int]] = MappingProxyType({"5m": 5 * MINUTE_MS, "1h": HOUR_MS})
_BY_NAME: Final[Mapping[str, DataRes]] = MappingProxyType({"5m": "5m", "1h": "1h"})


class HasTs(Protocol):
    """带 `ts_ms` 的领域点。"""

    @property
    def ts_ms(self) -> int: ...


def data_res(value: str) -> DataRes:
    """端口用 `str` 传粒度，这里收窄；不认识的粒度是调用方的错，抛 `ValueError`。"""
    res = _BY_NAME.get(value)
    if res is None:
        raise ValueError(f"粒度只支持 {sorted(_BY_NAME)}: {value!r}")
    return res


def floor_to(ts_ms: int, step_ms: int) -> int:
    """不大于 `ts_ms` 的最近整步。"""
    return ts_ms - ts_ms % step_ms


def ceil_to(ts_ms: int, step_ms: int) -> int:
    """不小于 `ts_ms` 的最近整步。"""
    return -(-ts_ms // step_ms) * step_ms


def align(start_ms: int, end_ms: int, step_ms: int) -> tuple[int, int]:
    """`[start_ms, end_ms)` 里整步时刻构成的 `[lo, hi)`，两端都在网格上。

    Raises:
        ValueError: `start_ms > end_ms`。
    """
    if start_ms > end_ms:
        raise ValueError(f"时间窗起点晚于终点: {start_ms} > {end_ms}")
    return ceil_to(start_ms, step_ms), ceil_to(end_ms, step_ms)


def page_windows(lo: int, hi: int, step_ms: int, page: int) -> Iterator[tuple[int, int]]:
    """把网格窗口 `[lo, hi)` 切成每段至多 `page` 个点的左闭右开小窗口，从旧到新。"""
    if page < 1:
        raise ValueError(f"page 必须 ≥ 1: {page}")
    span = page * step_ms
    cursor = lo
    while cursor < hi:
        upper = min(cursor + span, hi)
        yield cursor, upper
        cursor = upper


def finalize[P: HasTs](points: Iterable[P], lo: int, hi: int, step_ms: int) -> list[P]:
    """只留落在网格上且属于 `[lo, hi)` 的点，按时刻去重（后者覆盖）后升序。"""
    by_ts = {p.ts_ms: p for p in points if lo <= p.ts_ms < hi and p.ts_ms % step_ms == 0}
    return [by_ts[ts] for ts in sorted(by_ts)]
