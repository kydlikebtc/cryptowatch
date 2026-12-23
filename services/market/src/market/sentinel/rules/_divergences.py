"""背离两条规则（`cvd_divergence` / `divergence_confirmed`）共用的取数与写法（纯函数）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from market.domain_p2 import Divergence
from market.sentinel.rules._shared import fmt_qty
from market.sentinel.texts import (
    ACCUMULATING,
    DIVERGENCE_LABELS,
    TF_LABELS,
    VERDICT_LABELS,
    fmt_mult,
    fmt_usd,
)
from market.sentinel.types import Snapshot

__all__ = ["FRAME", "div_kv", "known_divergences", "volume_text"]

FRAME: Final = TF_LABELS["1h"]
"""背离在 1H 上识别（规格 3.5）。"""


def known_divergences(prev_snapshot: Snapshot | None) -> Mapping[str, Divergence] | None:
    """上一轮的背离，按 `Divergence.key`。

    没有上一轮、或上一轮不具备结构数据返回 None——无从比较，调用方不出候选。
    """
    if prev_snapshot is None or "structure" not in prev_snapshot.available:
        return None
    return {div.key: div for div in prev_snapshot.divergences}


def volume_text(div: Divergence) -> str:
    """新极值那根的量能 ÷ 同周期均量；基线不足写「积累中」。"""
    return ACCUMULATING if div.vol_rel is None else fmt_mult(div.vol_rel)


def div_kv(div: Divergence, symbol: str) -> tuple[tuple[str, str], ...]:
    """一次背离的基本明细。"""
    return (
        ("周期", FRAME),
        ("类型", DIVERGENCE_LABELS[div.kind]),
        ("判定", VERDICT_LABELS[div.verdict]),
        ("前一极值", fmt_usd(div.first_px)),
        ("新极值", fmt_usd(div.second_px)),
        ("前一极值处 CVD", fmt_qty(div.first_cvd, symbol)),
        ("新极值处 CVD", fmt_qty(div.second_cvd, symbol)),
        ("新极值量能 ÷ 同周期均量", volume_text(div)),
    )
