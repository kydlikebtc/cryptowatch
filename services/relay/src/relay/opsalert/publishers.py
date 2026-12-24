"""哪个块由哪个服务发布。停一个服务，它的块因周期不同会先后过期，要归到同一件事里。

契约里新增了块就要补在这里，有测试守着；漏了的块自成一组，不影响判断。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = ["PUBLISHERS", "Publisher", "publisher_of"]


@dataclass(frozen=True, slots=True)
class Publisher:
    key: str
    """与 compose 里的服务名一致，照着就能去看日志。"""
    label: str
    blocks: tuple[str, ...]


PUBLISHERS: Final = (
    Publisher("squeeze", "妖币雷达", ("squeeze", "core")),
    Publisher(
        "market",
        "行情服务",
        (
            "market",
            "derivatives",
            "structure",
            "options",
            "ladder",
            "macro",
            "range",
            "pivots",
            "sentinels",
            "score",
            "sentinel_stats",
        ),
    ),
    Publisher(
        "chain",
        "链上服务",
        (
            "hl_positions",
            "cex_positions",
            "liq_est",
            "panorama",
            "chain_ladder",
            "chain_sentinels",
            "chain_sentinel_stats",
        ),
    ),
)
_BY_BLOCK: Final = {name: publisher for publisher in PUBLISHERS for name in publisher.blocks}


def publisher_of(block: str) -> Publisher:
    return _BY_BLOCK.get(block, Publisher(block, block, (block,)))
