"""结构口径对照的结果与写法：一段历史一节，节内每档一行；文字版给人看，JSON 版留底。

同一份输入的输出逐字节相同：不写生成时刻，不写本机路径。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from contract import PHASE_CODES, RangeTimeframe
from market.calc.states import BreakoutTrack
from market.runtime._structure_replay import RULES_KEPT, Facts
from market.runtime._structure_stats import WINDOW_H, Advice, Gap, Perf
from market.runtime._structure_variants import SWITCHES, SwitchId, Variant

__all__ = ["Row", "Section", "Versions", "payload", "render", "switch_rows"]

SectionKind = Literal["dev", "recent"]
_TIMEFRAMES: Final[tuple[RangeTimeframe, ...]] = ("4h", "1h")
_PHASE_NAMES: Final = dict(
    zip(PHASE_CODES, ("箱体形成", "箱体成熟", "破位确认", "流畅延伸", "目标达成", "破位失败"),
        strict=True)
)  # fmt: skip
_RULE_NAMES: Final = {
    "box_breakout": "箱体破位", "breakout_failed": "破位失败", "target_hit": "到达目标",
    "wave_phase": "波段阶段", "cvd_divergence": "背离出现", "divergence_confirmed": "背离判定",
}  # fmt: skip
_MS: Final = 1000


@dataclass(frozen=True, slots=True)
class Row:
    """一档口径在一段历史上的结果；`gaps` 是与现状之差，现状自己那一行为空。"""

    variant: Variant
    facts: Facts
    perfs: Mapping[str, Perf]
    gaps: Mapping[str, Gap]


@dataclass(frozen=True, slots=True)
class Section:
    """一段历史。

    Attributes:
        kind: dev 开发区 / recent 本机近期数据。
        from_ms / to_ms: 回放区间；表现只算「触发 + 24 小时」不晚于 `to_ms` 的事件。
        data_hash: 导出的指纹；本机库没有，为 None。
        drift_pct / drift_n: 同期每 4 小时起算一次、做多 24 小时的平均涨跌与格数；没有为 None / 0。
        rows: 每档一行，第一行是现状。
        advice: 各开关的推荐值；近期数据不参与判断，恒为空。
    """

    kind: SectionKind
    from_ms: int
    to_ms: int
    data_hash: str | None
    drift_pct: float | None
    drift_n: int
    rows: tuple[Row, ...]
    advice: tuple[Advice, ...] = ()


@dataclass(frozen=True, slots=True)
class Versions:
    """对照所依据的规则版本与样本门槛。"""

    structure: str
    sentinels: str
    outcomes: str
    min_n: int


# ---------------------------------------------------------------- 计数
def _track_counts(tracks: Sequence[BreakoutTrack]) -> dict[str, int]:
    return {
        "tp1": sum(t.tp1_hit_ms is not None for t in tracks),
        "tp2": sum(t.tp2_hit_ms is not None for t in tracks),
        "failed": sum(t.failed_ms is not None for t in tracks),
        "tp1_on_break_bar": sum(t.tp1_on_break_bar for t in tracks),
    }


def _breakouts(facts: Facts, timeframe: RangeTimeframe) -> int:
    return sum(track.timeframe == timeframe for track in facts.tracks)


def _verdicts(facts: Facts) -> Counter[str]:
    return Counter(div.verdict for div in facts.divergences)


# ---------------------------------------------------------------- 文字版
def _day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / _MS, UTC).strftime("%Y-%m-%d %H:%M")


def _table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return [*lines, ""]


def _share(count: int, total: int) -> str:
    return f"{count}（{100 * count / total:.0f}%）" if total else str(count)


def _structure_table(rows: Sequence[Row]) -> list[str]:
    def cells(row: Row) -> list[str]:
        facts, tracks = row.facts, _track_counts(row.facts.tracks)
        total, verdicts = len(facts.tracks), _verdicts(facts)
        return [
            row.variant.label,
            " / ".join(str(facts.boxes.get(tf, 0)) for tf in _TIMEFRAMES),
            " / ".join(str(_breakouts(facts, tf)) for tf in _TIMEFRAMES),
            *(_share(tracks[key], total) for key in ("tp1", "tp2", "failed", "tp1_on_break_bar")),
            f"{len(facts.divergences)}（{verdicts['confirmed']}）",
        ]

    head = ("口径", "箱体 4H / 1H", "破位 4H / 1H", "到达 TP1", "到达 TP2", "收回箱内",
            "破位那根就越过 TP1", "背离（其中确认）")  # fmt: skip
    return _table(head, map(cells, rows))


def _phase_table(rows: Sequence[Row]) -> list[str]:
    return _table(
        ("口径", *(_PHASE_NAMES[code] for code in PHASE_CODES)),
        ([r.variant.label, *(str(r.facts.phases.get(c, 0)) for c in PHASE_CODES)] for r in rows),
    )


def _event_table(rows: Sequence[Row]) -> list[str]:
    def cells(row: Row) -> list[str]:
        counts = Counter(event.rule_id for event in row.facts.events)
        return [row.variant.label, *(str(counts[r]) for r in RULES_KEPT), str(counts.total())]

    return _table(("口径", *(_RULE_NAMES[r] for r in RULES_KEPT), "合计"), map(cells, rows))


def _number(value: float | None, spec: str = "+z.2f") -> str:
    return "—" if value is None else format(value, spec)


def _perf_cells(label: str, perf: Perf) -> list[str]:
    small = perf.avg_pct is None
    return [
        label, _RULE_NAMES[perf.rule_id], str(perf.events),
        f"{perf.n}（不重叠 {perf.n_eff}）", "样本不足" if small else _number(perf.avg_pct),
        _number(perf.win_pct, ".0f"),
    ]  # fmt: skip


def _gap_cells(gap: Gap | None) -> list[str]:
    if gap is None:
        return ["—"] * 5
    return [
        f"+{gap.added} / −{gap.removed}",
        f"{_number(gap.added_avg_pct)} / {_number(gap.removed_avg_pct)}",
        _number(gap.diff_pct), _number(gap.t, "+z.2f"), _number(gap.q, ".2f"),
    ]  # fmt: skip


def _perf_table(rows: Sequence[Row]) -> list[str]:
    """现状列全部规则；其余各档只列样本与现状不同的规则。"""
    lines: list[list[str]] = []
    for row in rows:
        for rule_id in RULES_KEPT:
            gap = row.gaps.get(rule_id)
            if gap is not None and gap.is_same:
                continue
            lines.append([*_perf_cells(row.variant.label, row.perfs[rule_id]), *_gap_cells(gap)])
    head = ("口径", "事件", "事件数", "样本", "平均 %", "为正 %", "多出 / 少掉",
            "多出 / 少掉的平均 %", "与现状之差", "t", "校正后 p")  # fmt: skip
    return _table(head, lines)


def _advice_table(advice: Sequence[Advice]) -> list[str]:
    def cells(item: Advice) -> list[str]:
        switch = SWITCHES[item.switch]
        verdict = f"保持 {item.value}" if item.keep else f"改为 {item.value}"
        return [f"{switch.section}.{switch.id}", switch.title, verdict, item.reason]

    return _table(("开关", "改什么", "推荐值", "理由"), map(cells, advice))


_TITLES: Final[Mapping[SectionKind, str]] = {"dev": "开发区", "recent": "本机近期数据（只作近况）"}


def _section(section: Section, min_n: int) -> list[str]:
    steps = section.rows[0].facts.steps
    lines = [
        f"## {_TITLES[section.kind]}：{_day(section.from_ms)} → {_day(section.to_ms)} UTC", "",
        f"每小时一步，共 {steps} 步。"
        + (f"导出指纹 {section.data_hash[:12]}。" if section.data_hash else "")
        + (
            "" if section.drift_pct is None
            else f"同期每 4 小时起算一次，做多 {WINDOW_H} 小时平均 {section.drift_pct:+.2f}%"
            f"（{section.drift_n} 格）。"
        ), "",
    ]  # fmt: skip
    if section.kind == "recent":
        lines += [f"这一段很短，样本少于 {min_n} 的不给统计值；不检验，也不参与推荐值的判断。", ""]
    for title, body in (
        ("箱体、破位与背离", _structure_table(section.rows)),
        ("波段各阶段出现次数（4H）", _phase_table(section.rows)),
        ("哨兵事件数", _event_table(section.rows)),
        (f"事件 {WINDOW_H} 小时后的表现（顺着事件方向）", _perf_table(section.rows)),
    ):
        lines += [f"### {title}", "", *body]
    if section.advice:
        lines += ["### 推荐值", "", *_advice_table(section.advice)]
    return lines


def render(sections: Sequence[Section], versions: Versions) -> str:
    """文字版（Markdown）。"""
    lines = [
        "# 结构口径对照", "",
        f"结构规则 {versions.structure}，哨兵规则 {versions.sentinels}，表现口径 "
        f"{versions.outcomes}：触发价入场、{WINDOW_H} 小时后的涨跌，顺着事件方向为正，"
        f"不含手续费与滑点；样本少于 {versions.min_n} 不给统计值。", "",
        "每档只动一处开关，其余保持现状；「与现状之差」按周归并后检验，参与判断的格子一起做多重检验校正。",
        "",
    ]  # fmt: skip
    for section in sections:
        lines += _section(section, versions.min_n)
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- JSON 版
def _row_payload(row: Row) -> dict[str, Any]:
    facts = row.facts
    events = Counter(event.rule_id for event in facts.events)
    return {
        "switch": row.variant.switch,
        "value": row.variant.value,
        "rule_version": row.variant.rules.rule_version,
        "boxes": {tf: facts.boxes.get(tf, 0) for tf in _TIMEFRAMES},
        "breakouts": {
            tf: {"n": _breakouts(facts, tf),
                 **_track_counts([t for t in facts.tracks if t.timeframe == tf])}
            for tf in _TIMEFRAMES
        },
        "phases": {code: facts.phases.get(code, 0) for code in PHASE_CODES},
        "divergences": dict(sorted(_verdicts(facts).items())),
        "events": {rule_id: events[rule_id] for rule_id in RULES_KEPT},
        "perf": {rule_id: asdict(perf) for rule_id, perf in row.perfs.items()},
        "vs_current": {rule_id: asdict(gap) for rule_id, gap in row.gaps.items()},
    }  # fmt: skip


def payload(sections: Sequence[Section], versions: Versions) -> dict[str, Any]:
    """JSON 版：全部数字，含文字版里略去的格子。"""
    return {
        "versions": asdict(versions),
        "window_h": WINDOW_H,
        "sections": [
            {
                "kind": s.kind, "from_ms": s.from_ms, "to_ms": s.to_ms, "data_hash": s.data_hash,
                "steps": s.rows[0].facts.steps, "drift_pct": s.drift_pct, "drift_n": s.drift_n,
                "rows": [_row_payload(row) for row in s.rows],
                "advice": [asdict(item) for item in s.advice],
            }
            for s in sections
        ],
    }  # fmt: skip


def switch_rows(section: Section, switch: SwitchId) -> tuple[Row, ...]:
    """某处开关的各档，按档位顺序。"""
    return tuple(row for row in section.rows if row.variant.switch == switch)
