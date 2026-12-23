"""交换文件的磁盘读写（格式与编解码在 `quant.exchange`）：读导出目录、写产物、核对行数与校验和。

读写失败与内容不符一律抛 `ExchangeFileError`，报错里带文件名与行号。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Final

from common.logging import get_logger
from market.calc._bars import bucket_start
from quant.exchange import (
    MANIFEST_FILE,
    ExchangeError,
    Manifest,
    SeriesFile,
    decode_bar,
    decode_point,
    lines_checksum,
    parse_manifest,
)
from quant.series import Bar, Point, Tf

__all__ = [
    "ExchangeFileError",
    "Export",
    "SeriesAddress",
    "load_export",
    "prepare_directory",
    "read_checked",
    "write_lines",
    "write_text",
]

_log = get_logger(__name__)
_PART_SUFFIX: Final = ".part"

SeriesAddress = tuple[str, str, Tf]
"""（场所，市场，周期）。"""


class ExchangeFileError(Exception):
    """交换文件读不了、写不出，或内容与说明文件对不上。"""


@dataclass(frozen=True, slots=True)
class Export:
    """读进来的导出目录（只含调用方要的那些序列）。

    Attributes:
        manifest: 清单（已核对 `data_hash`）。
        bars: （场所，市场，周期）→ K 线，按 `open_ms` 严格升序。
        points: 序列名 → 点，按（可得时刻，时刻）升序。
    """

    manifest: Manifest
    bars: Mapping[SeriesAddress, tuple[Bar, ...]]
    points: Mapping[str, tuple[Point, ...]]


def prepare_directory(path: Path) -> None:
    """建好输出目录；已存在且非空时拒绝，免得把两次的产物混在一起。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        occupied = next(path.iterdir(), None) is not None
    except OSError as exc:
        raise ExchangeFileError(f"输出目录用不了 {path}: {type(exc).__name__}") from exc
    if occupied:
        raise ExchangeFileError(f"输出目录非空，请换一个或先清空: {path}")


def _discard(part: Path) -> None:
    """删掉没写完的临时文件；删不掉也不掩盖原来的错误。"""
    try:
        part.unlink(missing_ok=True)
    except OSError as exc:
        _log.warning("part_file_left", file=part.name, error=type(exc).__name__)


def write_lines(path: Path, lines: Iterable[str]) -> tuple[int, str]:
    """逐行写文件，返回（行数, 校验和）。先写 `.part` 再改名：看到的文件一定是完整的。

    写到一半失败时删掉 `.part`；产生这些行时抛的异常原样上抛。
    """
    part = path.with_name(path.name + _PART_SUFFIX)
    rows = 0

    def written() -> Iterator[str]:
        nonlocal rows
        with part.open("w", encoding="utf-8", newline="\n") as handle:
            for line in lines:
                handle.write(f"{line}\n")
                rows += 1
                yield line

    try:
        checksum = lines_checksum(written())
        os.replace(part, path)
    except OSError as exc:
        raise ExchangeFileError(f"写文件失败 {path}: {type(exc).__name__}") from exc
    finally:
        _discard(part)
    return rows, checksum


def write_text(path: Path, text: str) -> None:
    """原子地写一个小文本文件（汇总、说明）。"""
    write_lines(path, text.removesuffix("\n").split("\n"))


def _read_lines(path: Path) -> Iterator[str]:
    """逐行读，去掉换行符。只按 `\\n` 分行（内容里可以有别的 Unicode 分行符）。"""
    try:
        with path.open(encoding="utf-8", newline="\n") as handle:
            for line in handle:
                yield line.removesuffix("\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise ExchangeFileError(f"读不到 {path}: {type(exc).__name__}") from exc


def read_checked[T](
    path: Path, decode: Callable[[str], T], rows: int, checksum: str
) -> tuple[T, ...]:
    """读完整个文件并逐行解码，核对行数与校验和。

    Raises:
        ExchangeFileError: 读不到、对不上，或有解析不了的行（带行号）。
    """
    items: list[T] = []

    def decoded() -> Iterator[str]:
        for number, line in enumerate(_read_lines(path), start=1):
            try:
                items.append(decode(line))
            except ExchangeError as exc:
                raise ExchangeFileError(f"{path.name} 第 {number} 行: {exc}") from exc
            yield line

    actual = lines_checksum(decoded())
    if (len(items), actual) != (rows, checksum):
        raise ExchangeFileError(
            f"{path.name} 与清单对不上（校验失败）: 应有 {rows} 行 {checksum[:12]}，"
            f"实际 {len(items)} 行 {actual[:12]}"
        )
    return tuple(items)


def _check_bars(bars: Sequence[Bar], tf: Tf, name: str) -> None:
    """K 线必须对齐、严格升序、价格合理：计算器会直接信任它们。"""
    previous = -1
    for bar in bars:
        if bar.open_ms <= previous or bucket_start(bar.open_ms, tf) != bar.open_ms:
            raise ExchangeFileError(f"{name}: open_ms 没有对齐或没有严格升序: {bar.open_ms}")
        previous = bar.open_ms
        body = (bar.open, bar.close)
        if not 0 < bar.low <= min(body) or bar.high < max(body) or bar.vol_base < 0:
            raise ExchangeFileError(f"{name}: 高低开收或成交量不合理: open_ms={bar.open_ms}")


def _load_bars(directory: Path, entry: SeriesFile, tf: Tf) -> tuple[Bar, ...]:
    bars = read_checked(
        directory / entry.file, lambda line: decode_bar(line, tf), entry.rows, entry.checksum
    )
    _check_bars(bars, tf, entry.file)
    return bars


def _load_points(directory: Path, entry: SeriesFile) -> tuple[Point, ...]:
    points = read_checked(directory / entry.file, decode_point, entry.rows, entry.checksum)
    order = [(point.avail_ms, point.ts_ms) for point in points]
    if any(a >= b for a, b in pairwise(order)):
        raise ExchangeFileError(f"{entry.file}: 点没有按可得时刻严格升序")
    return points


def load_export(directory: Path, wanted: Callable[[SeriesFile], bool]) -> Export:
    """读 `research export bars` 的导出目录，只读 `wanted` 要的序列。

    每个读到的文件都核对行数与校验和；没要的文件不打开。

    Raises:
        ExchangeFileError: 没有清单（导出没写完）、清单或文件内容不符。
    """
    path = directory / MANIFEST_FILE
    try:
        manifest = parse_manifest("\n".join(_read_lines(path)))
    except ExchangeError as exc:
        raise ExchangeFileError(f"{path}: {exc}") from exc
    bars: dict[SeriesAddress, tuple[Bar, ...]] = {}
    points: dict[str, tuple[Point, ...]] = {}
    for entry in filter(wanted, manifest.series):
        if entry.venue is not None and entry.market is not None and entry.tf is not None:
            bars[entry.venue, entry.market, entry.tf] = _load_bars(directory, entry, entry.tf)
        elif entry.metric is not None:
            points[entry.metric] = _load_points(directory, entry)
    _log.info(
        "export_loaded", directory=str(directory), symbol=manifest.symbol,
        from_ms=manifest.from_ms, to_ms=manifest.to_ms, data_hash=manifest.data_hash,
        bars={".".join(key): len(rows) for key, rows in sorted(bars.items())},
        points={name: len(rows) for name, rows in sorted(points.items())},
        not_read=len(manifest.series) - len(bars) - len(points),
    )  # fmt: skip
    return Export(manifest, bars, points)
