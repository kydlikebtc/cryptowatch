"""一版因子集用到研究库里的哪些序列，以及每条序列的指纹：用来算数据版本的哈希。

因子函数自己拼序列名（如 `oi_base:<oi_venue>`），没有现成清单可查，所以按参数里出现过的字符串
判断：场所名、完整序列名只要被某个启用的因子提到就算用到。**宁多勿漏**——多算一条，最坏是无关数据
变了也要求重建；漏算一条，会把两份不同的数据当成同一份。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from quant.exchange import SeriesFile, encode_bar, encode_point, lines_checksum
from quant.factors.params import ParamValue
from quant.factors.spec import FactorSet
from quant.series import DAY_MS
from research.storage.series import STORED_TFS, SeriesRepo, StoredTf

__all__ = [
    "BarAddress",
    "PointAddress",
    "fingerprint",
    "mentioned_names",
    "parse_key",
    "used_series",
]

_CHUNK_MS: Final = 366 * DAY_MS
"""算指纹时一次读多长；只影响内存。"""


@dataclass(frozen=True, slots=True)
class BarAddress:
    """`r_bars` 里的一条序列。"""

    venue: str
    market: str
    tf: StoredTf


@dataclass(frozen=True, slots=True)
class PointAddress:
    """`r_points` 里的一条序列。"""

    metric: str


Address = BarAddress | PointAddress


def parse_key(key: str) -> Address:
    """`SeriesCoverage.key`（"bars:<venue>:<market>:<tf>" / "points:<metric>"）→ 地址。

    Raises:
        ValueError: 不是这两种写法。
    """
    kind, _, rest = key.partition(":")
    if kind == "points" and rest:
        return PointAddress(rest)
    parts = rest.split(":")
    tf = next((tf for tf in STORED_TFS if parts[-1] == tf), None)
    if kind != "bars" or len(parts) != 3 or tf is None:
        raise ValueError(f"认不出的序列标识: {key!r}")
    return BarAddress(parts[0], parts[1], tf)


def _names(value: ParamValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, tuple | dict):
        yield from value


def mentioned_names(factors: FactorSet) -> frozenset[str]:
    """启用的因子在参数里提到的全部名字。"""
    enabled = (spec for spec in factors.factors if spec.enabled)
    return frozenset(
        name for spec in enabled for value in spec.params.root.values() for name in _names(value)
    )


def _is_used(address: Address, names: frozenset[str]) -> bool:
    if isinstance(address, BarAddress):
        return address.venue in names
    venue = address.metric.partition(":")[2]
    return address.metric in names or (bool(venue) and venue in names)


def used_series(keys: Iterable[str], factors: FactorSet) -> tuple[Address, ...]:
    """从库里已有的序列中挑出因子集用到的，按 `key` 升序。"""
    names = mentioned_names(factors)
    return tuple(a for a in map(parse_key, sorted(keys)) if _is_used(a, names))


def _lines(repo: SeriesRepo, symbol: str, address: Address, to_ms: int) -> list[tuple[int, str]]:
    """一条序列截至 `to_ms`（按可得时刻，含）的全部行：（时刻，交换格式的一行）。"""
    out: list[tuple[int, str]] = []
    for start, end in pairwise([*range(-1, to_ms, _CHUNK_MS), to_ms]):
        if isinstance(address, PointAddress):
            points = repo.read_points(address.metric, symbol, start, end)
            out.extend((point.ts_ms, encode_point(point)) for point in points)
        else:
            bars = repo.read_bars(address.venue, address.market, symbol, address.tf, start, end)
            out.extend((bar.open_ms, encode_bar(bar)) for bar in bars)
    return out


def fingerprint(repo: SeriesRepo, symbol: str, address: Address, to_ms: int) -> SeriesFile:
    """一条序列截至 `to_ms` 的行数、首末时刻与校验和；`file` 只是占位，不进哈希。"""
    lines = _lines(repo, symbol, address, to_ms)
    is_bar = isinstance(address, BarAddress)
    return SeriesFile(
        kind="bars" if is_bar else "points",
        file="unused.jsonl",
        venue=address.venue if isinstance(address, BarAddress) else None,
        market=address.market if isinstance(address, BarAddress) else None,
        tf=address.tf if isinstance(address, BarAddress) else None,
        metric=address.metric if isinstance(address, PointAddress) else None,
        rows=len(lines),
        first_ms=lines[0][0] if lines else None,
        last_ms=lines[-1][0] if lines else None,
        checksum=lines_checksum(line for _, line in lines),
    )
