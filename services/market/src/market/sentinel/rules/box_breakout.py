"""规则 `box_breakout`：4H / 1H 箱体破位确认（P2 规格 4.3）。"""

from __future__ import annotations

from contract import Breakout, Severity
from market.sentinel.rules._breakouts import BrokenBox, box_kv, paired_breakouts
from market.sentinel.rules._shared import dir_slug, fmt_span
from market.sentinel.texts import ACCUMULATING, VOL_TAG_LABELS, dir_word, fmt_mult, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["box_breakout"]

RULE_ID = "box_breakout"


def _volume_line(brk: Breakout) -> str:
    if brk.vol_rel is None or brk.vol_tag is None:
        return f"破位那根 K 线的量能基线{ACCUMULATING}，暂不分档"
    line = (
        f"破位那根 K 线量能为同周期均量基线的 {fmt_mult(brk.vol_rel)}"
        f"（{VOL_TAG_LABELS[brk.vol_tag]}）"
    )
    if brk.vol_tag == "thin":
        return f"{line}，先按假突破对待，观察能否站稳确认位"
    return line


def _severity(brk: Breakout, rule_cfg: RuleCfg) -> Severity:
    if brk.vol_tag == "hot" and rule_cfg.param("hot_severity_alert") >= 1:
        return "alert"
    return rule_cfg.severity


def _candidate(item: BrokenBox, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    brk = item.brk
    volume = ACCUMULATING if brk.vol_rel is None else fmt_mult(brk.vol_rel)
    tag = ACCUMULATING if brk.vol_tag is None else VOL_TAG_LABELS[brk.vol_tag]
    return Candidate(
        rule_id=RULE_ID,
        dir=brk.dir,
        severity=_severity(brk, rule_cfg),
        title=f"{item.frame} 箱体{dir_word(brk.dir)}破位",
        lines=(
            f"收盘价越过确认位 {fmt_usd(brk.brk_px)}，"
            f"被破位的箱体为 {fmt_span(item.low, item.high)}",
            _volume_line(brk),
            f"目标位 TP1 {fmt_usd(brk.tp1)} · TP2 {fmt_usd(brk.tp2)}；关注后续收盘是否回到箱内",
        ),
        kv=(
            *box_kv(item),
            ("量能倍数", volume),
            ("量能分档", tag),
            ("TP1", fmt_usd(brk.tp1)),
            ("TP2", fmt_usd(brk.tp2)),
        ),
        dedup_key=f"{RULE_ID}:{item.timeframe}:{item.start_ms}:{dir_slug(brk.dir)}",
        price=snapshot.price,
    )


def box_breakout(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """4H / 1H 箱体破位确认：`range_block.range_*.breakout` 由无到有（或换了一个箱体）。

    附量能倍数与分档、TP1 / TP2；`vol_tag == "hot"` 且 `hot_severity_alert` 为 1 时严重度升为
    alert，`thin` 时在要点行注明「缩量，先按假突破对待」。方向取破位方向。
    没有上一轮、或任一轮缺 range 块时不出（重启时不把存量破位当新事件）。
    dedup_key：`box_breakout:{4h|1h}:{被破位箱体 start_ms}:{up|down}`。
    """
    return [
        _candidate(item, snapshot, rule_cfg)
        for item, before in paired_breakouts(snapshot, prev_snapshot)
        if before is None
    ]
