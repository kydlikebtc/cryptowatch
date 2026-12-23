"""规则 `hl_liq_magnet`：清算磁力标签变化并站稳（规格第 10 节，磁力口径见 5.5）。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import MEASURED, fmt_m, fmt_price, fmt_share
from contract import Dir3, HlPositionsBlock, LiqMagnet, MagnetLabel
from sentinelkit import Candidate, RuleCfg

__all__ = ["hl_liq_magnet"]

RULE_ID = "hl_liq_magnet"
_TITLES: Final[Mapping[MagnetLabel, str]] = MappingProxyType(
    {"up": "偏向上方", "down": "偏向下方", "balanced": "上下平衡"}
)
_DIRS: Final[Mapping[MagnetLabel, Dir3]] = MappingProxyType({"up": 1, "down": -1, "balanced": 0})


def _magnet(snapshot: ChainSnapshot) -> LiqMagnet | None:
    if snapshot.hl is None or snapshot.hl.liq_map is None:
        return None
    return snapshot.hl.liq_map.magnet


def _settled(snapshot: ChainSnapshot, rounds: int) -> MagnetLabel | None:
    """这一轮已经站稳（连续成立满 `rounds` 轮）的标签；没有为 None。"""
    magnet = _magnet(snapshot)
    return None if magnet is None or snapshot.magnet_label_rounds < rounds else magnet.label


def _candidate(
    magnet: LiqMagnet, block: HlPositionsBlock, rounds: int, rule_cfg: RuleCfg
) -> Candidate:
    label, reach = _TITLES[magnet.label], fmt_share(magnet.range_pct)
    up, down = fmt_m(magnet.up_w_m), fmt_m(magnet.dn_w_m)
    up_px, dn_px = fmt_price(magnet.up_px), fmt_price(magnet.dn_px)
    return Candidate(
        rule_id=RULE_ID,
        dir=_DIRS[magnet.label],
        severity=rule_cfg.severity,
        title=f"HL 清算磁力{label}",
        lines=(
            f"现价上方 {reach} 以内空头待清算 {up}，下方多头待清算 {down}，"
            f"偏向值 {magnet.bias:+.2f}",
            f"已连续 {rounds} 轮成立；最重的档位：上方 {up_px}，下方 {dn_px}",
        ),
        kv=(
            ("磁力", label),
            ("偏向值", f"{magnet.bias:+.2f}"),
            ("上方空头待清算", up),
            ("下方多头待清算", down),
            ("上方最重档位", up_px),
            ("下方最重档位", dn_px),
            ("覆盖率", fmt_share(block.coverage.pct, 1)),
            ("口径", MEASURED),
        ),
        dedup_key=f"{RULE_ID}:{magnet.label}",
        price=block.price,
    )


def hl_liq_magnet(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """磁力标签（偏上 / 偏下 / 平衡）连续成立满 `rounds` 轮的那一轮出一条。

    连续轮数由运行时累计在 `magnet_label_rounds` 里（重启不丢），磁力为 null 时清零。快照里没有
    「站稳之前是什么标签」，所以文案只说现在偏向哪边，不说由什么变来；磁力中断后以原标签恢复、
    重新站稳时会再出候选，由去重期压住。没有上一轮时不出。

    dir：偏上 1、偏下 -1、平衡 0。dedup_key：`hl_liq_magnet:{标签}`——同一标签在去重期内只报一次，
    标签在门槛附近来回抖动不会刷屏。
    """
    if prev_snapshot is None or prev_snapshot.hl is None:
        return []
    rounds = int(rule_cfg.param("rounds"))
    magnet, settled = _magnet(snapshot), _settled(snapshot, rounds)
    if snapshot.hl is None or magnet is None or settled is None:
        return []
    if _settled(prev_snapshot, rounds) == settled:
        return []
    return [_candidate(magnet, snapshot.hl, snapshot.magnet_label_rounds, rule_cfg)]
