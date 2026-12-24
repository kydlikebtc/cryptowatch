"""事件研究报告的正文：每组都有事件数、互不重叠的事件数与样本分级。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from quant.labels import Label
from quant.outcomes import load_outcome_rules, sample_tag
from quant.stats.effn import overlap_n_eff
from research.study._event_inputs import EventLabels, TercileCuts
from research.study._rules import StudyRules
from research.study.splits import Split

if TYPE_CHECKING:  # 公开类型定义在 events.py（签名锁要求），这里只作标注，避免循环导入
    from research.study.events import EventStudy

__all__ = ["EventInput", "EventSegment", "SplitBy", "event_body"]

_NOTES: Final = (
    "收益是顺着事件方向的口径，百分数；edge_pct = 平均顺向收益 − dir × 同期全部正式格的平均收益。",
    "n 是有标签的事件数，n_eff 是互不重叠的事件数；胜率的 95% 区间按 n_eff 算，"
    "区间本身没有做多重检验校正，组越多，碰巧排除 50% 的也越多。",
    "edge_t / edge_p 检验的是 edge_pct 是否为 0，edge_q 是同一区段内全部检验一起做 BH 之后的结果；"
    "有没有优势以 edge_fdr_pass 为准，不看单组的区间。",
    "长回放事件属于样本内：规则是看着这段历史定的。",
    "没给面板时按事件自己的首末时刻切留出集，边界与因子研究不同；要用同一个留出集请带 --panel。",
    "三分位切点只由开发区的事件决定，留出集沿用同样的切点。",
    "任何入选项必须在留出集上同号才算数。",
)


@dataclass(frozen=True, slots=True)
class EventInput:
    """事件从哪来：`origin` 为 file / r_events，`source` 为 live / replay。"""

    origin: Literal["file", "r_events"]
    source: str
    events: int


@dataclass(frozen=True, slots=True)
class SplitBy:
    """按哪个因子切三分位，切点是多少。"""

    factor_id: str
    cuts: TercileCuts


@dataclass(frozen=True, slots=True)
class EventSegment:
    """一个区段的研究结果。"""

    segment: Literal["dev", "holdout"]
    events: int
    without_tercile: int
    labels: EventLabels
    grid: Mapping[int, Sequence[Label]]
    studies: tuple[EventStudy, ...]

    @property
    def n_tested(self) -> int:
        """给出胜率或基准差检验的「组 × 窗口」个数，即本区段的假设个数。"""
        return sum(s.win_rate_pct is not None or s.edge_p is not None for s in self.studies)

    @property
    def n_edge_tested(self) -> int:
        """给出基准差检验的「组 × 窗口」个数，即做 BH 的那一族有多大。"""
        return sum(study.edge_p is not None for study in self.studies)


def _baseline(grid: Mapping[int, Sequence[Label]]) -> list[dict[str, Any]]:
    table = []
    for window_h, labels in grid.items():
        n, rets = len(labels), [label.ret_pct for label in labels]
        table.append(
            {"window_h": window_h, "n": n, "n_eff": overlap_n_eff(n, window_h),
             "up_share_pct": 100 * sum(ret > 0 for ret in rets) / n if n else None,
             "avg_ret_pct": sum(rets) / n if n else None}
        )  # fmt: skip
    return table


def _segment_body(result: EventSegment) -> dict[str, Any]:
    rules = load_outcome_rules()
    return {
        "events": result.events,
        "events_without_tercile": result.without_tercile,
        "labels_missing": dict(result.labels.missing),
        "n_hypotheses": result.n_tested,
        "n_edge_tested": result.n_edge_tested,
        "n_edge_passed": sum(study.edge_fdr_pass for study in result.studies),
        "baseline": _baseline(result.grid),
        "studies": [{**asdict(s), "sample_tag": sample_tag(s.n, rules)} for s in result.studies],
    }


def _key(s: EventStudy) -> tuple[object, ...]:
    return (s.rule_id, s.rule_version, s.dir, s.severity, s.window_h, s.tercile)


def _holdout_checks(results: Sequence[EventSegment]) -> list[dict[str, Any]] | None:
    """开发区算得出基准差的组，在留出集上是否同号；没开封为 None。"""
    by_segment = {result.segment: result for result in results}
    if "holdout" not in by_segment:
        return None
    held = {_key(study): study for study in by_segment["holdout"].studies}
    checks = []
    for dev in by_segment["dev"].studies:
        if dev.edge_pct is None:
            continue
        other = held.get(_key(dev))
        edge = None if other is None else other.edge_pct
        checks.append(
            {"rule_id": dev.rule_id, "rule_version": dev.rule_version, "dir": dev.dir,
             "severity": dev.severity, "window_h": dev.window_h, "tercile": dev.tercile,
             "dev_edge_pct": dev.edge_pct, "holdout_edge_pct": edge,
             "holdout_n": 0 if other is None else other.n,
             "holdout_n_eff": 0 if other is None else other.n_eff,
             "same_sign": None if edge is None else edge * dev.edge_pct > 0}
        )  # fmt: skip
    return checks


def event_body(
    source: EventInput,
    panel_id: str | None,
    split: Split,
    dropped: Mapping[str, int],
    split_by: SplitBy | None,
    results: Sequence[EventSegment],
    rules: StudyRules,
    opens: tuple[int, int],
) -> Mapping[str, Any]:
    """报告正文。

    Args:
        dropped: 没参与统计的事件数：`outside` 切分区间之外、`embargo` 隔离带内、`sealed` 封存未看。
        opens: 留出集开封次数：（这份数据，全部数据）。
    """
    return {
        "notes": list(_NOTES),
        "input": asdict(source),
        "panel_id": panel_id,
        "study_rules": rules.model_dump(mode="json"),
        "outcome_rules": load_outcome_rules().rule_version,
        "split": asdict(split),
        "dropped": dict(dropped),
        "split_factor": None if split_by is None else asdict(split_by),
        "holdout": {"unsealed": len(results) > 1, "opens_this_data": opens[0],
                    "opens_all_data": opens[1], "checks": _holdout_checks(results)},
        "segments": {result.segment: _segment_body(result) for result in results},
    }  # fmt: skip
