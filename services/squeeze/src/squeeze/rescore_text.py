"""重打分结果的文字版。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from squeeze.rescore import RescoreReport, SideSummary, WindowSummary

_MIN_SAMPLES_NOTE: Final = "样本不足 30，不给胜率"


def _day(ms: int | None) -> str:
    return "—" if ms is None else f"{datetime.fromtimestamp(ms / 1000, UTC):%Y-%m-%d %H:%M} UTC"


def _signed(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}"


def _window_text(window: WindowSummary) -> str:
    head = f"    {window.window_h:>3}h  有结果 {window.filled}"
    if window.figures is None:
        return f"{head}（{_MIN_SAMPLES_NOTE}）"
    f, edge = window.figures, window.edge
    return (
        f"{head}  胜率 {f['win_rate_pct']:.1f}%"
        f"（区间 {f['ci_low_pct']:.1f}–{f['ci_high_pct']:.1f}%，独立样本约 {f['n_eff']:.0f}）"
        f"  平均 {f['avg_ret_pct']:+.2f}%"
        f"  比 BTC {_signed(edge.vs_btc_pct)}  比同所 {_signed(edge.vs_peers_pct)}"
        f"（{edge.n} 条有基准）"
    )


def _check_text(side: SideSummary) -> list[str]:
    if not side.checked:
        return []
    if not side.mismatched:
        return [f"核对：{side.label} 重算 {side.checked} 个合约，分数与阶段同线上逐值相同"]
    return [
        f"核对失败：{side.label} 重算 {side.checked} 个合约，{side.mismatched} 个与线上不同。"
        "规则内容改了却没换版本号，或评分代码变了：",
        *(f"  {example}" for example in side.examples),
    ]


def _side_text(side: SideSummary) -> list[str]:
    lines = [f"【{side.label}】"]
    for stage in side.stages:
        if not stage.seen:
            continue
        lines.append(f"  {stage.stage}  出现 {stage.seen} 次，进入 {stage.entries} 次")
        if stage.entries:
            lines.extend(_window_text(w) for w in stage.windows)
    return lines


def render(report: RescoreReport) -> str:
    """整份结果，一行一条。"""
    if not report.rounds:
        return "没有留存的打分输入：常驻服务按 SQUEEZE_INPUTS_INTERVAL_S 留存，积累一段时间后再来。"
    lines = [
        f"留存 {report.rounds} 份，{_day(report.first_ms)} 至 {_day(report.last_ms)}，"
        f"合约 {report.contracts} 个次；读不出来的 {report.broken} 份",
        f"{report.baseline.label} → {report.candidate.label}："
        f"分数变了 {report.score_changed}，阶段变了 {report.stage_changed}",
        *(f"  {change}  {count}" for change, count in report.transitions.items()),
        *_check_text(report.baseline),
        *_check_text(report.candidate),
        *_side_text(report.baseline),
        *_side_text(report.candidate),
        "只含当时入围深扫的合约；进入时刻按留存间隔计，之后的涨跌取留存价格。",
    ]
    return "\n".join(lines)
