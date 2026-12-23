"""足迹单元的取整、排序、上限与体积分配。

累计阶段用「键 → 各分量之和」的字典，键是 `(列, 价格桶序号[, 档位])`；`rank_cells` 把它变成契约
格式的单元并按大小排好，之后的上限与体积裁剪都只是取前若干个。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Final

from chain.calc.mathx import round_sig
from chain.calc.panorama.grid import Grid
from common.logging import get_logger

__all__ = ["CellKey", "RawCell", "cap_cells", "fit_cap", "rank_cells", "tidy", "top_cells"]

_log = get_logger(__name__)

CellKey = tuple[int, ...]
"""`(列, 价格桶序号[, 档位])`。"""
RawCell = tuple[float, ...]
"""契约里的定长数组：`(列, 桶下沿[, 档位], 各分量…)`，下标类的元素是 int。"""

# 币数量最小到 1e-8：比它还小的只会是浮点加减的残差，不能当成真实的量画出来。
_QTY_DECIMALS: Final = 8


def tidy(value: float, digits: int) -> float:
    """去掉浮点残差后保留 `digits` 位有效数字。"""
    return round_sig(round(value, _QTY_DECIMALS), digits)


def rank_cells(
    acc: Mapping[CellKey, Sequence[float]], grid: Grid, digits: int
) -> tuple[RawCell, ...]:
    """取整并按各分量绝对值之和降序排列，并列按键升序；取整后全为 0 的不输出。"""
    rows: list[tuple[float, RawCell]] = []
    for (col, index, *tier), values in acc.items():
        rounded = tuple(tidy(v, digits) for v in values)
        if any(rounded):
            size = math.fsum(abs(v) for v in values)
            rows.append((-size, (col, grid.bin_px(index), *tier, *rounded)))
    return tuple(cell for _, cell in sorted(rows))


def cap_cells(
    ranked: tuple[RawCell, ...], limit: int, *, view: str, layer: str
) -> tuple[RawCell, ...]:
    """只留最大的 `limit` 个；丢了就记日志。"""
    dropped = len(ranked) - limit
    if dropped > 0:
        _log.info("panorama_cells_capped", view=view, layer=layer, kept=limit, dropped=dropped)
    return ranked[:limit]


def top_cells(ranked: Sequence[RawCell], cap: int) -> tuple[RawCell, ...]:
    """最大的 `cap` 个，按 `(列, 桶[, 档位])` 升序——契约要求的顺序。"""
    return tuple(sorted(ranked[:cap]))


def fit_cap(layers: Sequence[Sequence[RawCell]], budget: int) -> int:
    """每一层都只留最大的 n 个时，单元总字节数不超过 `budget` 的最大 n。

    按名次一层一个地分配字节：单元少的层完全保留，超出的部分由单元多的层分摊。
    """
    used = 0
    depth = max((len(layer) for layer in layers), default=0)
    for rank in range(depth):
        used += sum(_wire_bytes(layer[rank]) for layer in layers if rank < len(layer))
        if used > budget:
            return rank
    return depth


def _wire_bytes(cell: RawCell) -> int:
    """单元在规范 JSON 里占的字节数，含后面的逗号。"""
    return len(json.dumps(cell, separators=(",", ":"))) + 1
