"""哨兵事后表现：单条回填与按规则聚合（P4 规格第 7 节）。

全部是同步纯函数：时刻由调用方传入，K 线由调用方从本地库读好传入。
落库的单条结果一律是做多视角；换成事件方向只在聚合这一处做。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import fmean
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from common.logging import get_logger
from quant._outcome_stats import (
    PERIODS,
    EventKey,
    Summary,
    filled_labels,
    group_events,
    known_events,
    known_grid_returns,
    known_outcomes,
    summarize,
)
from quant.labels import Label, forward_label
from quant.rules import ensure, read_rules, validate_model
from quant.series import HOUR_MS, MINUTE_MS, Bar

__all__ = [
    "DEFAULT_OUTCOMES_FILE",
    "BaselineStat",
    "Fill",
    "FillStatus",
    "Outcome",
    "OutcomeEvent",
    "OutcomeRules",
    "OutcomeSource",
    "Period",
    "SampleTag",
    "StatsRow",
    "WindowStats",
    "aggregate",
    "baseline_stats",
    "due_ms",
    "fill",
    "load_outcome_rules",
    "parse_outcome_rules",
    "sample_tag",
]

_log = get_logger(__name__)

DEFAULT_OUTCOMES_FILE: Final = "outcomes_v1.json"

OutcomeSource = Literal["live", "replay"]
"""live 线上真实触发；replay 长回放重放的历史样本（样本内），两者永不合并。"""
Period = Literal["30d", "all"]
SampleTag = Literal["insufficient", "low_confidence", "ok"]
"""展示分级（规格 12.2）：filled < min_n / < ok_n / ≥ ok_n。"""
FillStatus = Literal["filled", "not_due", "retry", "give_up"]
"""回填结果：已回填 / 未到期 / 到期但数据还不全、下轮再试 / 超过放弃期限。"""


class OutcomeRules(BaseModel):
    """`outcomes_v1.json`。"""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    rule_version: str = Field(min_length=1)
    windows_h: tuple[Annotated[int, Field(gt=0)], ...] = Field(min_length=1)
    settle_delay_min: Annotated[int, Field(ge=0)] = Field(description="到期后再等多久才回填")
    min_coverage_pct: Annotated[float, Field(gt=0, le=100)]
    give_up_h: Annotated[float, Field(gt=0)] = Field(description="到期后多久还填不上就放弃")
    exclude_cats: tuple[str, ...] = Field(description="不登记、不统计的事件类别")
    min_n: Annotated[int, Field(gt=0)] = Field(
        description="filled 低于它：insufficient，不给统计值"
    )
    ok_n: Annotated[int, Field(gt=0)] = Field(
        description="filled 不低于它：ok；中间是 low_confidence"
    )
    recent_days: Annotated[int, Field(gt=0)] = Field(description="「近 30 日」周期的天数")
    max_rows: Annotated[int, Field(gt=0)] = Field(description="块里最多下发多少行")


@dataclass(frozen=True, slots=True)
class OutcomeEvent:
    """登记在册的一条事件（`p4_outcome_events` 的一行）。

    Attributes:
        event_id: 哨兵事件 id。
        rule_id / rule_version / cat / severity: 同哨兵事件；不同规则版本不混算。
        dir: 1 偏多、-1 偏空、0 无方向（只统计 |ret| 与振幅，不算胜率）。
        ts_ms: 触发时刻。
        price: 触发价，美元；事件没带价格为 None（回填时用触发后第一根 1m 条的开盘价）。
        source: live / replay。
    """

    event_id: str
    rule_id: str
    rule_version: str
    cat: str
    dir: Literal[1, -1, 0]
    severity: str
    ts_ms: int
    price: float | None
    source: OutcomeSource


@dataclass(frozen=True, slots=True)
class Outcome:
    """一条事件在一个窗口上的事后表现，**做多视角**的百分数（顺向口径在聚合时换算）。

    Attributes:
        event_id / window_h: 主键。
        ret_pct / mfe_pct / mae_pct: 见 `quant.labels.Label`。
        entry_px: 实际用的入场价，美元。
        used / expected: 用到的 15m 条数 / 应有条数。
        filled_ms: 回填时刻。
    """

    event_id: str
    window_h: int
    ret_pct: float
    mfe_pct: float
    mae_pct: float
    entry_px: float
    used: int
    expected: int
    filled_ms: int


@dataclass(frozen=True, slots=True)
class Fill:
    """一次回填尝试的结果。

    Attributes:
        status: 见 `FillStatus`。
        outcome: `filled` 时有值，否则为 None。
        reason: `retry` / `give_up` 时的原因（no_price / no_entry / low_coverage / missing_last），
            其余为 None。
    """

    status: FillStatus
    outcome: Outcome | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class WindowStats:
    """一行统计在一个窗口上的数字；字段与 `sentinel_stats` 块一一对应。

    `filled < min_n` 时除 `window_h` / `filled` / `sample_tag` 外全部为 None。
    百分数字段都是顺向口径（`dir = 0` 时 `win_rate_pct`、`ci_*`、`avg_ret_pct`、`med_ret_pct`、
    `edge_pct` 恒为 None，只有振幅与 |ret|）。`avg_mae_pct` 是最大不利幅度的均值，通常 ≤ 0。
    """

    window_h: int
    filled: int
    n_eff: int | None
    sample_tag: SampleTag
    win_rate_pct: float | None
    ci_low_pct: float | None
    ci_high_pct: float | None
    avg_ret_pct: float | None
    med_ret_pct: float | None
    avg_mfe_pct: float | None
    avg_mae_pct: float | None
    avg_abs_ret_pct: float | None
    edge_pct: float | None
    cluster_share_pct: float | None


@dataclass(frozen=True, slots=True)
class StatsRow:
    """一个聚合键（规则 × 版本 × 方向 × 严重度 × 来源 × 周期）的统计；`n` 含还没到期的事件。"""

    rule_id: str
    rule_version: str
    dir: Literal[1, -1, 0]
    severity: str
    source: OutcomeSource
    period: Period
    n: int
    by_window: tuple[WindowStats, ...]


@dataclass(frozen=True, slots=True)
class BaselineStat:
    """无条件基准：同期全部正式格的同窗口表现。`n = 0` 时三个数字为 None。"""

    period: Period
    window_h: int
    n: int
    up_share_pct: float | None
    avg_ret_pct: float | None
    avg_abs_ret_pct: float | None


def parse_outcome_rules(
    data: Mapping[str, Any], *, name: str = DEFAULT_OUTCOMES_FILE
) -> OutcomeRules:
    """校验规则字典。

    Raises:
        RulesError: 字段不符、窗口未升序去重，或 `min_n ≥ ok_n`。
    """
    rules = validate_model(OutcomeRules, data, name=name)
    problems: list[str] = []
    if list(rules.windows_h) != sorted(set(rules.windows_h)):
        problems.append("windows_h 必须升序且不重复")
    if rules.min_n >= rules.ok_n:
        problems.append("min_n 必须小于 ok_n")
    ensure(problems, name=name)
    return rules


def load_outcome_rules(path: Path | None = None) -> OutcomeRules:
    """读取规则；`path` 为 None 时用包内 `outcomes_v1.json`。

    Raises:
        RulesError: 读不到或内容有误。
    """
    where = DEFAULT_OUTCOMES_FILE if path is None else str(path)
    rules = parse_outcome_rules(read_rules(DEFAULT_OUTCOMES_FILE, path), name=where)
    _log.info("outcome_rules_loaded", path=where, rule_version=rules.rule_version)
    return rules


def sample_tag(filled: int, rules: OutcomeRules) -> SampleTag:
    """展示分级：样本不足 / 低置信 / 正常。哨兵徽标与疑似拐点共用同一套门槛。"""
    if filled < rules.min_n:
        return "insufficient"
    return "low_confidence" if filled < rules.ok_n else "ok"


def due_ms(ts_ms: int, window_h: int, rules: OutcomeRules) -> int:
    """最早可以回填的时刻 = 触发 + 窗口 + `settle_delay_min`。"""
    return ts_ms + window_h * HOUR_MS + rules.settle_delay_min * MINUTE_MS


def _outcome(event: OutcomeEvent, label: Label, now_ms: int) -> Outcome:
    return Outcome(event.event_id, label.window_h, label.ret_pct, label.mfe_pct, label.mae_pct,
                   label.entry_px, label.used, label.expected, filled_ms=now_ms)  # fmt: skip


def fill(
    event: OutcomeEvent,
    window_h: int,
    bars_15m: Sequence[Bar],
    now_ms: int,
    rules: OutcomeRules,
    *,
    first_open_after: float | None,
) -> Fill:
    """尝试回填一条事件的一个窗口。

    - 未到 `due_ms` → `not_due`；
    - 入场价 = `event.price`，为 None 时用 `first_open_after`，仍没有 → 原因 `no_price`；
    - 收益口径与入参校验见 `quant.labels.forward_label`（不用含触发时刻的那根 15m 条）；
    - 算不出且 `now_ms` 晚于 `due_ms + give_up_h` → `give_up`，否则 `retry`。
      数据齐全时不看期限，补登记的旧事件照样能回填。

    Args:
        bars_15m: 覆盖 `[触发, 触发 + 窗口]` 的 15m 条，升序。
        first_open_after: 触发后第一根 1m 条的开盘价；没有为 None。
    """
    due = due_ms(event.ts_ms, window_h, rules)
    if now_ms < due:
        return Fill("not_due", None, None)
    price = first_open_after if event.price is None else event.price
    if price is None:
        reason: str = "no_price"
    else:
        coverage = rules.min_coverage_pct / 100
        label = forward_label(
            bars_15m, event.ts_ms, window_h, min_coverage=coverage, entry_px=price
        )
        if isinstance(label, Label):
            return Fill("filled", _outcome(event, label, now_ms), None)
        reason = label
    if now_ms <= due + rules.give_up_h * HOUR_MS:
        return Fill("retry", None, reason)
    _log.warning("outcome_give_up", event_id=event.event_id, rule_id=event.rule_id,
                 window_h=window_h, ts_ms=event.ts_ms, reason=reason,
                 overdue_h=round((now_ms - due) / HOUR_MS, 1))  # fmt: skip
    return Fill("give_up", None, reason)


def _baseline_cell(
    labels: Sequence[Label], period: Period, window_h: int, now_ms: int, rules: OutcomeRules
) -> BaselineStat:
    rets = known_grid_returns(labels, window_h, period, now_ms, rules.recent_days)
    if not rets:
        return BaselineStat(period, window_h, 0, None, None, None)
    return BaselineStat(
        period=period,
        window_h=window_h,
        n=len(rets),
        up_share_pct=100 * sum(ret > 0 for ret in rets) / len(rets),
        avg_ret_pct=fmean(rets),
        avg_abs_ret_pct=fmean(abs(ret) for ret in rets),
    )


def baseline_stats(
    labels: Mapping[int, Sequence[Label]], now_ms: int, rules: OutcomeRules
) -> tuple[BaselineStat, ...]:
    """无条件基准：全部正式格的同窗口标签 → 上涨占比、平均收益、平均 |ret|。

    Args:
        labels: 窗口小时数 → 该窗口全部正式格的标签（只含已经走完窗口的格；混进来的小时预览格与
            到 `now_ms` 还没走完窗口的格会被剔除）。
        now_ms: 当前时刻；「30d」周期取 `t_ms > now − recent_days` 的格。

    Returns:
        周期 × 窗口的全部组合，顺序 30d 在前、窗口升序；没有样本的组合 `n = 0`、数字为 None。
    """
    return tuple(
        _baseline_cell(labels.get(window_h, ()), period, window_h, now_ms, rules)
        for period in PERIODS
        for window_h in rules.windows_h
    )


def _window_stats(
    events: Sequence[OutcomeEvent],
    window_h: int,
    found: Mapping[tuple[str, int], Outcome],
    base_avg: float | None,
    rules: OutcomeRules,
) -> WindowStats:
    """同一聚合键的事件（按时刻升序、至少一条）在一个窗口上的统计；只用已回填的那些。"""
    labels = filled_labels(events, window_h, found)
    tag = sample_tag(len(labels), rules)
    enough = tag != "insufficient"
    summary = summarize(labels, window_h, events[0].dir, base_avg) if enough else Summary()
    return WindowStats(window_h=window_h, filled=len(labels), sample_tag=tag, **asdict(summary))


def _stats_row(
    key: EventKey,
    events: Sequence[OutcomeEvent],
    found: Mapping[tuple[str, int], Outcome],
    base: Mapping[tuple[Period, int], float | None],
    rules: OutcomeRules,
) -> StatsRow:
    rule_id, rule_version, direction, severity, source, period = key
    by_window = tuple(
        _window_stats(events, window_h, found, base.get((period, window_h)), rules)
        for window_h in rules.windows_h
    )
    return StatsRow(rule_id, rule_version, direction, severity, source, period, len(events),
                    by_window)  # fmt: skip


def aggregate(
    events: Sequence[OutcomeEvent],
    outcomes: Sequence[Outcome],
    baseline: Sequence[BaselineStat],
    now_ms: int,
    rules: OutcomeRules,
) -> tuple[StatsRow, ...]:
    """按聚合键汇总。

    - `n_eff` = 同键**已回填**事件贪心选出的互不重叠个数（`stats.effn.non_overlapping`，
      间隔 ≥ 窗口）；聚集度同样只看已回填的，与胜率、均值用的是同一批样本；
    - 胜率 = 顺向收益 > 0 的占比；Wilson 区间按 `n_eff` 算（`命中率 × n_eff` 与 `n_eff`）；
    - `edge_pct` = 顺向平均收益 − dir × 同周期同窗口基准平均收益；没有对应基准为 None；
    - 「30d」与「all」各出一行，live 与 replay 各出一行，互不合并；
    - `exclude_cats` 的事件、晚于 `now_ms` 的事件与结果不参与，所以事后重算过去某一刻的结果不变。

    `baseline` 必须与事件同期。live 与 replay 覆盖的时段不同，请各配各的基准、**分两次调用**再拼接：
    两者的事件 id 由同一算法得出、可能相同，混在一次调用里也分不清结果属于谁。

    Args:
        events: 登记在册的全部事件（可含多个规则版本；只下发当前版本由任务层筛）。
        outcomes: 已回填的结果；引用了 `events` 之外的 id 时忽略。

    Returns:
        只含 `n ≥ 1` 的行，按 n 降序、同 n 按键升序；不在这里截断到 `max_rows`。

    Raises:
        ValueError: `event_id` 重复，或同一（事件，窗口）有多条结果。
    """
    known = known_events(events, now_ms, rules.exclude_cats)
    found = known_outcomes(outcomes, now_ms)
    base = {(b.period, b.window_h): b.avg_ret_pct for b in baseline}
    groups = group_events(known, now_ms, rules.recent_days)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = tuple(_stats_row(key, members, found, base, rules) for key, members in ordered)
    _log.debug("outcomes_aggregated", now_ms=now_ms, events=len(known), outcomes=len(found),
               rows=len(rows))  # fmt: skip
    return rows
