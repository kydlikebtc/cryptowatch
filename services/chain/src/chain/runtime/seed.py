"""`seed-import` 读的地址清单（规格 5.2，默认关）。

每行 `地址[,BTC 仓位]`，UTF-8，`#` 开头为注释。快照只当种子：仓位以实时接口为准，这里只检查它是
不是数字，不使用也不落库。
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Final

from common.logging import get_logger

__all__ = ["SeedError", "load_seed_file", "parse_seed"]

_log = get_logger(__name__)
_ADDRESS: Final = re.compile(r"0x[0-9a-f]{40}")
_MAX_PROBLEMS: Final = 5


class SeedError(Exception):
    """文件读不到、有不合格的行、或一个地址都没有。"""


def _problem(address: str, rest: list[str]) -> str | None:
    """这一行哪里不合格；合格为 None。"""
    if _ADDRESS.fullmatch(address) is None:
        return "地址不合法"
    if len(rest) > 1:
        return "字段太多，每行只能是「地址[,仓位]」"
    try:
        size = float(rest[0]) if rest and rest[0] else 0.0
    except ValueError:
        return "仓位不是数字"
    return None if math.isfinite(size) else "仓位不是有限的数"


def parse_seed(text: str) -> tuple[str, ...]:
    """解析整个文件，返回去重后的小写地址，顺序同文件。

    Raises:
        SeedError: 有不合格的行（列出前几处的行号与原因），或一个地址都没有。
    """
    found: dict[str, None] = {}
    problems: list[str] = []
    for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), start=1):
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        first, *rest = (part.strip() for part in body.split(","))
        address = first.lower()
        problem = _problem(address, rest)
        if problem is None:
            found[address] = None
        else:
            problems.append(f"第 {number} 行{problem}")
    if problems:
        raise SeedError(f"共 {len(problems)} 行不合格：{'；'.join(problems[:_MAX_PROBLEMS])}")
    if not found:
        raise SeedError("文件里没有地址")
    return tuple(found)


def load_seed_file(path: Path) -> tuple[str, ...]:
    """读取并解析。

    Raises:
        SeedError: 读不到、不是 UTF-8、或内容不合格。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SeedError(f"读不到 {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise SeedError(f"{path} 不是 UTF-8 文本") from exc
    addresses = parse_seed(text)
    _log.info("seed_file_loaded", path=str(path), addresses=len(addresses))
    return addresses
