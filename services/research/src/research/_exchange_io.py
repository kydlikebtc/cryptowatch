"""交换文件的磁盘读写：原子写、逐行解码、行数与校验和核对。编解码本身在 `quant.exchange`。

读写失败与内容不符一律抛 `ResearchError`，报错里带文件名与行号，不带文件内容之外的东西。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Final

from common.logging import get_logger
from quant.exchange import ExchangeError, lines_checksum
from research.errors import ResearchError

__all__ = ["prepare_directory", "read_checked", "read_lines", "read_text", "write_lines",
           "write_text"]  # fmt: skip

_log = get_logger(__name__)
_PART_SUFFIX: Final = ".part"


def prepare_directory(path: Path) -> None:
    """建好输出目录；已存在且非空时拒绝，免得把两次导出混在一起。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        occupied = next(path.iterdir(), None) is not None
    except OSError as exc:
        raise ResearchError(f"输出目录用不了 {path}: {type(exc).__name__}") from exc
    if occupied:
        raise ResearchError(f"输出目录非空，请换一个或先清空: {path}")


def _discard(part: Path) -> None:
    """删掉没写完的临时文件；删不掉也不掩盖原来的错误。"""
    try:
        part.unlink(missing_ok=True)
    except OSError as exc:
        _log.warning("part_file_left", file=part.name, error=type(exc).__name__)


def write_lines(path: Path, lines: Iterable[str]) -> tuple[int, str]:
    """逐行写文件，返回（行数, 校验和）。先写 `.part` 再改名：看到的文件一定是完整的。

    写到一半失败时删掉 `.part`，原有的同名文件不受影响。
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
        raise ResearchError(f"写文件失败 {path}: {type(exc).__name__}") from exc
    except ExchangeError as exc:
        raise ResearchError(f"{path.name} 第 {rows + 1} 行写不出去: {exc}") from exc
    finally:
        _discard(part)
    return rows, checksum


def write_text(path: Path, text: str) -> None:
    """原子地写一个小文本文件（清单、说明）。"""
    write_lines(path, text.removesuffix("\n").split("\n"))


def read_text(path: Path) -> str:
    """读一个小文本文件。"""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ResearchError(f"读不到 {path}: {type(exc).__name__}") from exc


def read_lines(path: Path) -> Iterator[str]:
    """逐行读，去掉换行符。只按 `\\n` 分行（内容里可以有别的 Unicode 分行符）。"""
    try:
        with path.open(encoding="utf-8", newline="\n") as handle:
            for line in handle:
                yield line.removesuffix("\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise ResearchError(f"读不到 {path}: {type(exc).__name__}") from exc


def read_checked[T](
    path: Path, decode: Callable[[str], T], expected: tuple[int, str] | None
) -> list[T]:
    """读完整个文件并逐行解码。

    Args:
        path: 文件。
        decode: 单行解码函数（抛 `ExchangeError`）。
        expected: 说明文件里写的（行数, 校验和）；None 表示没有说明可核对。

    Raises:
        ResearchError: 读不到、行数或校验和不符、或有解析不了的行（带行号）。
    """
    items: list[T] = []

    def decoded() -> Iterator[str]:
        for number, line in enumerate(read_lines(path), start=1):
            try:
                items.append(decode(line))
            except ExchangeError as exc:
                raise ResearchError(f"{path.name} 第 {number} 行: {exc}") from exc
            yield line

    checksum = lines_checksum(decoded())
    if expected is not None and (len(items), checksum) != expected:
        raise ResearchError(
            f"{path.name} 与说明文件对不上（校验失败）: 应有 {expected[0]} 行 {expected[1][:12]}，"
            f"实际 {len(items)} 行 {checksum[:12]}"
        )
    _log.debug("exchange_file_read", file=path.name, rows=len(items), verified=expected is not None)
    return items
