"""两次回放的逐条对比（P4 规格 4.8 的一致性核对）：纯函数，不管数据从哪来。

一侧用行情库的 1 分钟条（minutes），一侧用研究库导出的 15m / 1h 条（long）。每条差异都带一个原因：

- `profile`：long 侧没有箱内成交量分布，上下文行少了「现价在价值区……」半句；
- `missing_minutes`：在它之前，minutes 侧有缺分钟（停机）的 K 线，或整根缺失；
- `bar_values`：在它之前，两侧有 K 线分钟数都齐、数值却不同；
- `flow_source`：在它之前，有 K 线只在一侧带主动买卖量（多数场所的历史 K 线没有这两项）；
- `dvol_source` / `oi_source`：两侧的 DVOL / OI 来源本来就不同（行情库上线前的 DVOL 是日度点）；
- `unexplained`：以上都解释不了。

规格预期的只有前两种（`EXPECTED_CAUSES`）。`missing_minutes`、`bar_values`、`flow_source` 只说明
「此前存在这样的输入差异」，不证明因果；几种都有时取排在前面的，报告里连同输入差异一起列出。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from contract import SentinelEvent
from market.domain_p2 import BarAgg
from quant.exchange import PivotLine
from quant.series import Point

__all__ = [
    "EXPECTED_CAUSES",
    "PRICE_FIELDS",
    "Cause",
    "Difference",
    "InputDiff",
    "Side",
    "compare_bars",
    "compare_sides",
]

Cause = Literal[
    "profile", "missing_minutes", "bar_values", "flow_source", "dvol_source", "oi_source",
    "unexplained",
]  # fmt: skip
InputKind = Literal["missing_minutes", "bar_values", "flow_source"]
Status = Literal["only_minutes", "only_long", "moved", "changed"]
EXPECTED_CAUSES: Final[frozenset[Cause]] = frozenset({"profile", "missing_minutes"})

_REL_TOL: Final = 1e-9
_TRAP_RULES: Final = frozenset({"new_trap", "trap_state"})
_METRIC_CAUSES: Final[Mapping[str, Cause]] = {
    "p2.booster.O_dvol_pct": "dvol_source", "p2.trap.net_share": "oi_source",
}  # fmt: skip
PRICE_FIELDS: Final = ("minutes", "open", "high", "low", "close")
_FLOW_FIELDS: Final = ("buy_base", "sell_base")
_ALL_FIELDS: Final = (*PRICE_FIELDS, "vol_base", *_FLOW_FIELDS)

Fields = Mapping[str, tuple[Any, Any]]
"""字段名 → （minutes 侧的值, long 侧的值）。"""


@dataclass(frozen=True, slots=True)
class Side:
    """一侧回放的全部产物；`metrics` 的键是（序列名, 整点）。"""

    events: tuple[SentinelEvent, ...]
    pivots: tuple[PivotLine, ...]
    metrics: Mapping[tuple[str, int], Point]


@dataclass(frozen=True, slots=True)
class InputDiff:
    """两侧输入里不同的一根 K 线；`ts_ms` 是它的收盘时刻（从这一刻起才可能影响结果）。"""

    series: str
    ts_ms: int
    kind: InputKind
    detail: Fields


@dataclass(frozen=True, slots=True)
class Difference:
    """一条产物差异。`ts_ms` 取 minutes 侧的时刻，只在 long 侧有的取 long 侧。"""

    what: Literal["event", "pivot", "metric"]
    key: str
    ts_ms: int
    status: Status
    fields: Fields
    cause: Cause


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return math.isclose(left, right, rel_tol=_REL_TOL, abs_tol=_REL_TOL)
    return bool(left == right)


def _changed(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {k: (left[k], right[k]) for k in left if not _same(left[k], right[k])}


# ---------------------------------------------------------------- 输入
def _kind_of(detail: Fields) -> InputKind:
    if "minutes" in detail:
        return "missing_minutes"
    one_sided = all((mine is None) != (theirs is None) for mine, theirs in detail.values())
    return "flow_source" if one_sided and detail.keys() <= set(_FLOW_FIELDS) else "bar_values"


def compare_bars(
    series: str, minutes: Sequence[BarAgg], long: Sequence[BarAgg],
    fields: Sequence[str] = _ALL_FIELDS,
) -> tuple[InputDiff, ...]:  # fmt: skip
    """同一序列、同一周期、同一区间的两串 K 线逐根比较；成交量容许浮点求和的末位误差。

    `fields` 只列计算器真正会用的字段（日 / 周线用 `PRICE_FIELDS`）。
    """
    left, right = {b.open_ms: b for b in minutes}, {b.open_ms: b for b in long}
    out: list[InputDiff] = []
    for open_ms in sorted(left.keys() | right.keys()):
        mine, theirs = left.get(open_ms), right.get(open_ms)
        if mine is None or theirs is None:
            present = ("有" if mine else "缺", "有" if theirs else "缺")
            close_ms = next(bar.close_ms for bar in (mine, theirs) if bar is not None)
            kind: InputKind = "missing_minutes" if mine is None else "bar_values"
            out.append(InputDiff(series, close_ms, kind, {"bar": present}))
            continue
        detail = _changed(
            {name: getattr(mine, name) for name in fields},
            {name: getattr(theirs, name) for name in fields},
        )
        if detail:
            out.append(InputDiff(series, mine.close_ms, _kind_of(detail), detail))
    return tuple(out)


_BLAME_ORDER: Final[tuple[InputKind, ...]] = ("missing_minutes", "bar_values", "flow_source")


@dataclass(frozen=True, slots=True)
class _Blame:
    """各类输入差异最早出现的时刻。"""

    first_ms: Mapping[InputKind, int]

    @classmethod
    def of(cls, inputs: Sequence[InputDiff]) -> _Blame:
        first: dict[InputKind, int] = {}
        for diff in inputs:
            first[diff.kind] = min(diff.ts_ms, first.get(diff.kind, diff.ts_ms))
        return cls(first)

    def at(self, ts_ms: int) -> Cause:
        """`ts_ms` 的差异可以归到哪类输入差异上。"""
        for kind in _BLAME_ORDER:
            if kind in self.first_ms and self.first_ms[kind] <= ts_ms:
                return kind
        return "unexplained"


# ---------------------------------------------------------------- 事件
def _event_cause(event: SentinelEvent, fields: Fields, blame: _Blame) -> Cause:
    if fields.keys() == {"context"}:
        minutes, long = fields["context"]
        if minutes and long and minutes.startswith(f"{long}，"):
            return "profile"
    return "oi_source" if event.rule_id in _TRAP_RULES else blame.at(event.ts_ms)


def _pair_moved(
    minutes: Sequence[SentinelEvent], long: Sequence[SentinelEvent]
) -> Iterator[tuple[SentinelEvent | None, SentinelEvent | None]]:
    """id 对不上的事件：同一去重键里取时刻最近的一条配成对，配不上的单独给出。"""
    waiting: defaultdict[str, list[SentinelEvent]] = defaultdict(list)
    for event in long:
        waiting[event.dedup_key].append(event)
    for event in minutes:
        same = waiting[event.dedup_key]
        if not same:
            yield event, None
            continue
        nearest = min(same, key=lambda other: abs(other.ts_ms - event.ts_ms))
        same.remove(nearest)
        yield event, nearest
    for rest in waiting.values():
        yield from ((None, event) for event in rest)


def _event_diffs(minutes: Side, long: Side, blame: _Blame) -> Iterator[Difference]:
    left, right = {e.id: e for e in minutes.events}, {e.id: e for e in long.events}
    pairs: list[tuple[SentinelEvent | None, SentinelEvent | None]] = [
        (left[key], right[key]) for key in left if key in right
    ]
    pairs.extend(
        _pair_moved(
            [event for key, event in left.items() if key not in right],
            [event for key, event in right.items() if key not in left],
        )
    )
    for mine, theirs in pairs:
        if mine is None or theirs is None:
            event = mine or theirs
            if event is not None:
                status: Status = "only_minutes" if mine else "only_long"
                cause = _event_cause(event, {}, blame)
                yield Difference("event", event.dedup_key, event.ts_ms, status, {}, cause)
            continue
        fields = _changed(mine.model_dump(exclude={"id"}), theirs.model_dump(exclude={"id"}))
        if fields:
            status = "moved" if "ts_ms" in fields else "changed"
            cause = _event_cause(mine, fields, blame)
            yield Difference("event", mine.dedup_key, mine.ts_ms, status, fields, cause)


# ---------------------------------------------------------------- 拐点与序列
def _pivot_diffs(minutes: Side, long: Side, blame: _Blame) -> Iterator[Difference]:
    def keyed(side: Side) -> dict[tuple[str, str, int], PivotLine]:
        return {(p.level, p.kind, p.extreme_ms): p for p in side.pivots}

    left, right = keyed(minutes), keyed(long)
    for key in sorted(left.keys() | right.keys()):
        mine, theirs = left.get(key), right.get(key)
        ts_ms = next(p.confirmed_ms for p in (mine, theirs) if p is not None)
        name = ":".join(map(str, key))
        if mine is None or theirs is None:
            status: Status = "only_minutes" if mine else "only_long"
            yield Difference("pivot", name, ts_ms, status, {}, blame.at(ts_ms))
            continue
        fields = _changed(asdict(mine), asdict(theirs))
        if fields:
            yield Difference("pivot", name, ts_ms, "changed", fields, blame.at(ts_ms))


def _metric_diffs(minutes: Side, long: Side, blame: _Blame) -> Iterator[Difference]:
    for key in sorted(minutes.metrics.keys() | long.metrics.keys()):
        name, ts_ms = key
        mine, theirs = minutes.metrics.get(key), long.metrics.get(key)
        cause = _METRIC_CAUSES.get(name) or blame.at(ts_ms)
        if mine is None or theirs is None:
            status: Status = "only_minutes" if mine else "only_long"
            yield Difference("metric", name, ts_ms, status, {}, cause)
            continue
        fields = _changed(asdict(mine), asdict(theirs))
        if fields:
            yield Difference("metric", name, ts_ms, "changed", fields, cause)


def compare_sides(minutes: Side, long: Side, inputs: Sequence[InputDiff]) -> tuple[Difference, ...]:
    """两侧产物的全部差异，按（类别, 时刻, 标识）排序：先事件，再拐点，最后 `p2.*` 序列。"""
    blame = _Blame.of(inputs)
    order = {"event": 0, "pivot": 1, "metric": 2}
    found = (
        *_event_diffs(minutes, long, blame),
        *_pivot_diffs(minutes, long, blame),
        *_metric_diffs(minutes, long, blame),
    )
    return tuple(sorted(found, key=lambda d: (order[d.what], d.ts_ms, d.key)))
