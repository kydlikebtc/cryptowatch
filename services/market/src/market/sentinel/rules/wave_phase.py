"""规则 `wave_phase`：波段阶段切换（P2 规格 4.3，基于 4H 箱体）。"""

from __future__ import annotations

from contract import Dir3, WaveInfo
from market.calc._bars import bucket_start
from market.sentinel.rules._shared import dir_label, fmt_elapsed, fmt_span
from market.sentinel.texts import TF_LABELS, dir_word, fmt_hours, fmt_mult, fmt_pct, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["wave_phase"]

RULE_ID = "wave_phase"
_IDLE = "idle"


def _direction(wave: WaveInfo) -> Dir3:
    """事件方向：破位失败取破位的反方向（价格收回箱内），其余取波段自己的方向。"""
    phase = wave.wave
    if phase.phase_code == "failed":
        return 0 if phase.dir == 0 else (-1 if phase.dir == 1 else 1)
    return phase.dir


def _previous_line(before: WaveInfo, now: WaveInfo) -> str:
    label = before.wave.phase_label
    last = now.history[-1] if now.history else None
    if last is None or last.phase_code != before.wave.phase_code:
        return f"上一阶段为「{label}」"
    return (
        f"上一阶段「{label}」持续 {fmt_elapsed(last.duration_h)}，"
        f"其间价格变动 {fmt_pct(last.change_pct)}"
    )


def _box_line(now: WaveInfo) -> str | None:
    """箱体那一行。空阶段带着的是早已被破位的前一个箱体：只说它已结束，不再列确认位。"""
    box = now.range
    if box is None:
        return None
    if now.wave.phase_code is None:
        return (
            f"前一个 {TF_LABELS['4h']} 箱体 {fmt_span(box.lo, box.hi)} 已结束，"
            "新的箱体成立之前没有可依据的箱体"
        )
    return (
        f"依据的 {TF_LABELS['4h']} 箱体 {fmt_span(box.lo, box.hi)}，"
        f"上下破位确认位 {fmt_usd(box.brk_up_px)} / {fmt_usd(box.brk_dn_px)}"
    )


def _lines(before: WaveInfo, now: WaveInfo) -> tuple[str, ...]:
    lines = [_previous_line(before, now)]
    box_line = _box_line(now)
    if box_line is not None:
        lines.append(box_line)
    if now.breakout is not None:
        brk = now.breakout
        lines.append(
            f"距{dir_word(brk.dir)}破位确认 {fmt_elapsed(brk.age_h)}，"
            f"最大延伸 {fmt_mult(brk.ext_w)}箱宽"
        )
    return tuple(lines)


def _kv(before: WaveInfo, now: WaveInfo) -> tuple[tuple[str, str], ...]:
    phase = now.wave
    name = phase.phase_label if phase.phase is None else f"{phase.phase} {phase.phase_label}"
    # 有破位的阶段写「破位方向」：破位失败时事件方向是它的反方向，含糊的「方向」会自相矛盾
    direction = (
        ("方向", dir_label(phase.dir))
        if now.breakout is None
        else ("破位方向", dir_label(now.breakout.dir))
    )
    rows = [("阶段", name), ("上一阶段", before.wave.phase_label), direction]
    median_h = now.phase_duration.median_h
    if median_h is not None:
        rows.append(("本阶段历史中位时长", fmt_hours(round(median_h, 1))))
    return tuple(rows)


def wave_phase(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """波段阶段切换：`range_block.wave.wave.phase_code` 与上一轮不同（含进入 / 离开 null 阶段）。

    方向取波段方向（阶段 1–2 与 null 阶段为 0）；进入「破位失败」时取破位的反方向——明细里
    那一行因此写明是「破位方向」（没有破位的阶段才写「方向」）。
    文案只陈述阶段、箱体与破位的事实，不转述结构规则里的阶段提示；进入 null 阶段时带着的是
    早已被破位的前一个箱体，只写它已结束，不列确认位。
    dedup_key：`wave_phase:{phase_code|idle}:{进入该阶段的时刻}`（时刻取 wave.history 最后一段的
    end_ms；没有历史时取 `snapshot.ts_ms` 所在 4H 桶的开盘时刻）。
    """
    if prev_snapshot is None or snapshot.range_block is None or prev_snapshot.range_block is None:
        return []
    now, before = snapshot.range_block.wave, prev_snapshot.range_block.wave
    if now.wave.phase_code == before.wave.phase_code:
        return []
    entered_ms = now.history[-1].end_ms if now.history else bucket_start(snapshot.ts_ms, "4h")
    return [
        Candidate(
            rule_id=RULE_ID,
            dir=_direction(now),
            severity=rule_cfg.severity,
            title=f"波段进入「{now.wave.phase_label}」",
            lines=_lines(before, now),
            kv=_kv(before, now),
            dedup_key=f"{RULE_ID}:{now.wave.phase_code or _IDLE}:{entered_ms}",
            price=snapshot.price,
        )
    ]
