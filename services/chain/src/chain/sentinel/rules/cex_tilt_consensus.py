"""规则 `cex_tilt_consensus`：币安与 OKX 的大户倾向出现共识或分歧（规格第 10 节，口径见 6.4）。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import MISSING, fmt_share
from contract import CexPositionsBlock, CexVenue, Dir3, TiltLabel
from sentinelkit import Candidate, RuleCfg

__all__ = ["cex_tilt_consensus"]

RULE_ID = "cex_tilt_consensus"
_TITLES: Final[Mapping[TiltLabel, str]] = MappingProxyType(
    {"aligned_long": "同向偏多", "aligned_short": "同向偏空", "split": "方向相反"}
)
"""值得报的三种标签；回到中性不报。"""
_DIRS: Final[Mapping[TiltLabel, Dir3]] = MappingProxyType({"aligned_long": 1, "aligned_short": -1})
_NEUTRAL: Final = "没有共识"


def _label(snapshot: ChainSnapshot | None) -> TiltLabel | None:
    if snapshot is None or snapshot.cex is None:
        return None
    return snapshot.cex.tilt.consensus.label


def _z(value: float | None) -> str:
    return MISSING if value is None else f"{value:+.2f}"


def _long_share(block: CexPositionsBlock, venue: CexVenue) -> str:
    """该所大户持仓口径的多头占比。"""
    for row in block.tilt.rows:
        if row.venue == venue and row.kind == "top_position":
            return fmt_share(row.long_share_pct, 1)
    return MISSING


def _candidate(
    label: TiltLabel, before: TiltLabel, block: CexPositionsBlock, rule_cfg: RuleCfg
) -> Candidate:
    reading = block.tilt.consensus
    binance, okx, limit = _z(reading.z_binance), _z(reading.z_okx), f"{reading.z_min:.2f}"
    return Candidate(
        rule_id=RULE_ID,
        dir=_DIRS.get(label, 0),
        severity=rule_cfg.severity,
        title=f"币安与 OKX 大户持仓{_TITLES[label]}",
        lines=(
            f"相对各自历史的 z 值：币安 {binance}，OKX {okx}（判定线 ±{limit}）",
            "这是公开的比例数据，两所「大户」定义不同，且包含做市与期现套利盘",
        ),
        kv=(
            ("共识", _TITLES[label]),
            ("上一状态", _TITLES.get(before, _NEUTRAL)),
            ("币安 z 值", binance),
            ("OKX z 值", okx),
            ("判定线", f"±{limit}"),
            ("币安多头占比", _long_share(block, "binance")),
            ("OKX 多头占比", _long_share(block, "okx")),
            ("口径", "比例，不是逐户持仓"),
        ),
        dedup_key=f"{RULE_ID}:{label}",
        price=block.price,
    )


def cex_tilt_consensus(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """跨所共识标签变为同向偏多 / 同向偏空 / 分歧；回到中性不报。

    上一轮的标签为 null（缺一所的 z 值）或没有上一轮时不知道是不是「变化」，不出。

    dir：同向偏多 1、同向偏空 -1、分歧 0。dedup_key：`cex_tilt_consensus:{标签}`——z 值在判定线附近
    来回抖动，同一标签在去重期内只报一次。
    """
    label, before = _label(snapshot), _label(prev_snapshot)
    if snapshot.cex is None or label is None or before is None:
        return []
    if label == before or label not in _TITLES:
        return []
    return [_candidate(label, before, snapshot.cex, rule_cfg)]
