"""事后表现聚合的内部步骤：筛出当时已知的事件与结果、分组、汇总一组样本。

只供 `quant.outcomes` 使用；公开类型都定义在那边，这里仅在类型检查时引用，避免循环导入。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import fmean, median
from typing import TYPE_CHECKING, Final, Literal

from quant.labels import Label, directed
from quant.series import DAY_MS, HOUR_MS, is_official
from quant.stats.effn import cluster_share, non_overlapping
from quant.stats.wilson import wilson_interval

if TYPE_CHECKING:
    from quant.outcomes import Outcome, OutcomeEvent

__all__ = [
    "PERIODS",
    "EventKey",
    "Summary",
    "filled_labels",
    "group_events",
    "known_events",
    "known_grid_returns",
    "known_outcomes",
    "summarize",
]

_Period = Literal["30d", "all"]
EventKey = tuple[str, str, Literal[1, -1, 0], str, Literal["live", "replay"], _Period]
"""聚合键：规则、规则版本、方向、严重度、来源、周期。"""

PERIODS: Final[tuple[_Period, ...]] = ("30d", "all")


def _in_period(ts_ms: int, period: _Period, now_ms: int, recent_days: int) -> bool:
    """时刻是否落在统计周期内；调用方已先剔除晚于 `now_ms` 的。"""
    return period == "all" or ts_ms > now_ms - recent_days * DAY_MS


def known_events(
    events: Sequence[OutcomeEvent], now_ms: int, exclude_cats: Collection[str]
) -> list[OutcomeEvent]:
    """到 `now_ms` 为止、类别要统计的事件，按时刻升序。"""
    known = [e for e in events if e.ts_ms <= now_ms and e.cat not in exclude_cats]
    if len({e.event_id for e in known}) != len(known):
        raise ValueError("events 里有重复的 event_id；live 与 replay 撞 id 时请分两次调用")
    return sorted(known, key=lambda e: (e.ts_ms, e.event_id))


def known_outcomes(outcomes: Sequence[Outcome], now_ms: int) -> dict[tuple[str, int], Outcome]:
    """到 `now_ms` 为止已回填的结果，（事件 id，窗口）→ 结果。"""
    known = [o for o in outcomes if o.filled_ms <= now_ms]
    found = {(o.event_id, o.window_h): o for o in known}
    if len(found) != len(known):
        raise ValueError("outcomes 里有重复的（event_id, window_h）")
    return found


def group_events(
    known: Sequence[OutcomeEvent], now_ms: int, recent_days: int
) -> Mapping[EventKey, Sequence[OutcomeEvent]]:
    """按聚合键分组，组内保持输入顺序；近期的事件同时进「30d」与「all」两组。"""
    groups: defaultdict[EventKey, list[OutcomeEvent]] = defaultdict(list)
    for period in PERIODS:
        for e in known:
            if _in_period(e.ts_ms, period, now_ms, recent_days):
                groups[e.rule_id, e.rule_version, e.dir, e.severity, e.source, period].append(e)
    return dict(groups)


def filled_labels(
    events: Sequence[OutcomeEvent], window_h: int, found: Mapping[tuple[str, int], Outcome]
) -> list[Label]:
    """这些事件里已回填该窗口的，还原成做多视角的标签；顺序同 `events`。"""
    return [
        Label(e.ts_ms, window_h, o.entry_px, o.ret_pct, o.mfe_pct, o.mae_pct, o.used, o.expected)
        for e in events
        if (o := found.get((e.event_id, window_h))) is not None
    ]


def known_grid_returns(
    labels: Sequence[Label], window_h: int, period: _Period, now_ms: int, recent_days: int
) -> list[float]:
    """基准样本：周期内的正式格、且到 `now_ms` 已走完窗口的收益。"""
    return [
        label.ret_pct
        for label in labels
        if _in_period(label.t_ms, period, now_ms, recent_days)
        and label.t_ms + window_h * HOUR_MS <= now_ms
        and is_official(label.t_ms)
    ]


@dataclass(frozen=True, slots=True)
class Summary:
    """统计值；字段含义同 `quant.outcomes.WindowStats`。`Summary()` 全空，表示样本不足。"""

    n_eff: int | None = None
    win_rate_pct: float | None = None
    ci_low_pct: float | None = None
    ci_high_pct: float | None = None
    avg_ret_pct: float | None = None
    med_ret_pct: float | None = None
    avg_mfe_pct: float | None = None
    avg_mae_pct: float | None = None
    avg_abs_ret_pct: float | None = None
    edge_pct: float | None = None
    cluster_share_pct: float | None = None


def summarize(
    labels: Sequence[Label], window_h: int, direction: Literal[1, -1, 0], base_avg: float | None
) -> Summary:
    """汇总一组标签。

    Args:
        labels: 做多视角的标签，按 `t_ms` 升序，至少一条。
        window_h: 窗口小时数，用来判断事件之间是否重叠。
        direction: 事件方向；0 只给振幅、|ret| 与重叠情况，不给胜率和顺向收益。
        base_avg: 同期同窗口无条件基准的平均收益（做多视角，%）；没有为 None。
    """
    times, window_ms = [label.t_ms for label in labels], window_h * HOUR_MS
    n_eff, clustered = len(non_overlapping(times, window_ms)), cluster_share(times, window_ms)
    views = [directed(label, -1 if direction == -1 else 1) for label in labels]
    rets = [view.ret_pct for view in views]
    amplitude = Summary(
        n_eff=n_eff,
        avg_mfe_pct=fmean(view.mfe_pct for view in views),
        avg_mae_pct=fmean(view.mae_pct for view in views),
        avg_abs_ret_pct=fmean(abs(ret) for ret in rets),
        cluster_share_pct=None if clustered is None else 100 * clustered,
    )
    win_rate, avg_ret = sum(ret > 0 for ret in rets) / len(rets), fmean(rets)
    # 胜率用全部样本，区间按互不重叠的样本数放宽：扎堆的事件不能当成独立证据。
    interval = wilson_interval(win_rate * n_eff, n_eff)
    if direction == 0 or interval is None:
        return amplitude
    return replace(
        amplitude,
        win_rate_pct=100 * win_rate,
        ci_low_pct=100 * interval[0],
        ci_high_pct=100 * interval[1],
        avg_ret_pct=avg_ret,
        med_ret_pct=median(rets),
        edge_pct=None if base_avg is None else avg_ret - direction * base_avg,
    )
