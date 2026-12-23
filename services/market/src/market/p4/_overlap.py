"""重叠区间核对（P4 规格 4.8）：行情库的 1 分钟条与研究库导出的 15m / 1h 条各回放一次，逐条比对。

两侧从同一个空状态、同一个时刻起步：重叠区间里第一个完整的 UTC 日。行情库的历史通常从某小时中间
开始，从那里起步的话第一根残缺的 4H 条就已经不同，之后的差异全都能归到它头上，归因就没有意义了。

- 起步之前的历史两侧都不给，唯一的例外是主序列的日 / 周线：行情库里有场所接口补来的历史，
  long 侧就给到同一根为止。
- 日 / 周线只比高低开收：只有拐点用它们，而拐点不看量；场所的周线成交量与 1h 求和本来就略有出入。
- 两侧都走 `Frame` 取数，比的就是计算器真正看到的东西。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final, cast

from common.logging import get_logger
from contract import SentinelEvent
from market.domain import Bar1m, MarketKind, Venue
from market.domain_p2 import Timeframe
from market.p4._exchange_io import ExchangeFileError
from market.p4._longframes import BarKey, Freshness, LongFrames, LongSeries, keep_windows
from market.p4._replay_diff import (
    EXPECTED_CAUSES,
    PRICE_FIELDS,
    Difference,
    InputDiff,
    Side,
    compare_bars,
    compare_sides,
)
from market.p4._replay_rows import FrameSource, RowTaker, steps
from market.p4.longreplay import ReplayRules
from market.ports import Store
from market.runtime.p2.bootstrap import history_params
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.frames import DAY_MS, MINUTE_MS, Frame, series_plan
from market.runtime.p2.history import History, load_history
from market.runtime.p2.runner import Runner, step_times
from quant.exchange import PivotLine
from quant.series import Point

__all__ = ["Overlap", "replay_overlap", "report_lines"]

_log = get_logger(__name__)
_HTF: Final[tuple[Timeframe, ...]] = ("1d", "1w")


@dataclass(frozen=True, slots=True)
class Overlap:
    """一次核对的结果。

    Attributes:
        from_ms / to_ms / steps: 两侧共同的步进区间。
        bars: 序列 → 比过的 K 线根数（两侧较多的那个数）。
        produced: 产物类别 → （minutes 侧条数, long 侧条数）。
        inputs: 全部输入差异。
        differences: 全部产物差异。
    """

    symbol: str
    data_hash: str
    from_ms: int
    to_ms: int
    steps: int
    bars: Mapping[str, int]
    produced: Mapping[str, tuple[int, int]]
    inputs: tuple[InputDiff, ...]
    differences: tuple[Difference, ...]

    @property
    def unexpected(self) -> int:
        """不在规格预期之内（停机分钟、箱内分布）的产物差异条数。"""
        return sum(diff.cause not in EXPECTED_CAUSES for diff in self.differences)


# ---------------------------------------------------------------- 对齐两侧
@dataclass(frozen=True, slots=True)
class _StoreFrom:
    """行情库的只读视图：看不到 `from_ms` 之前的 1m 条，其余原样转发。只给 `load_history` 用。"""

    store: Store
    from_ms: int

    def bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]:
        """`start_ms` 不早于 `from_ms`。"""
        start = max(start_ms, self.from_ms)
        return self.store.bars_1m(venue, market, symbol, start, end_ms) if start < end_ms else ()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.store, name)


def _span(store: Store, series: LongSeries, rules: ReplayRules) -> tuple[int, int]:
    """两侧都有主序列的区间，起点进到下一个 UTC 零点。"""
    primary = rules.structure.primary
    bounds = store.bar_1m_bounds(primary.venue, primary.market, series.symbol)
    if bounds is None:
        raise ExchangeFileError("行情库里没有主序列的 1m K 线，无法核对")
    quarters = series.bars[primary.venue, primary.market, "15m"]
    first = max(bounds[0], quarters[0].open_ms)
    from_ms = -(-first // DAY_MS) * DAY_MS
    to_ms = min(bounds[1] + MINUTE_MS, quarters[-1].close_ms)
    if from_ms >= to_ms:
        raise ExchangeFileError(
            f"行情库与导出没有重叠的完整一天: 行情库 {bounds[0]}..{bounds[1]}，"
            f"导出 {quarters[0].open_ms}..{quarters[-1].close_ms}"
        )
    return from_ms, to_ms


def _trimmed(series: LongSeries, history: History, from_ms: int) -> LongSeries:
    """long 侧也只留行情库看得到的那一段。"""
    primary = history.rules.primary

    def start(key: BarKey) -> int:
        venue, market, timeframe = key
        older = history.htf.get(timeframe)
        if (venue, market) != (primary.venue, primary.market) or older is None:
            return from_ms
        return min(from_ms, older.bars[0].open_ms)

    kept = {
        key: tuple(bar for bar in bars if bar.open_ms >= start(key))
        for key, bars in series.bars.items()
    }
    return replace(series, bars={key: bars for key, bars in kept.items() if bars})


# ---------------------------------------------------------------- 跑与比
def _side(source: FrameSource, times: range, calcs: Calcs, rules: ReplayRules,
          symbol: str) -> Side:  # fmt: skip
    """跑一侧。每一侧用自己的 `Runner`：它带助推因子缓存，不能共用。"""
    runner = Runner(calcs, rules.structure, rules.sentinels, symbol)
    taker = RowTaker(rules.structure)
    events: list[SentinelEvent] = []
    pivots: list[PivotLine] = []
    metrics: dict[tuple[str, int], Point] = {}
    for frame, result in steps(runner, source, times):
        rows = taker.take(frame, result)
        events.extend(result.events)
        pivots.extend(rows.pivots)
        metrics.update({(line.metric, line.point.ts_ms): line.point for line in rows.metrics})
    return Side(tuple(events), tuple(pivots), metrics)


@dataclass(slots=True)
class _Inputs:
    """两侧输入的逐根比较结果。"""

    counts: dict[str, int] = field(default_factory=dict)
    diffs: list[InputDiff] = field(default_factory=list)


def _compare_inputs(minutes: Frame, long: Frame, rules: ReplayRules) -> _Inputs:
    """最后一步看得到的全部 K 线逐根比；更早每一步看到的都是它们的前缀。"""
    found = _Inputs()
    for (venue, market), timeframes in series_plan(rules.structure).items():
        for timeframe in timeframes:
            name = f"{venue}.{market}.{timeframe}"
            mine = minutes.bars(venue, market, timeframe)
            theirs = long.bars(venue, market, timeframe)
            found.counts[name] = max(len(mine), len(theirs))
            found.diffs.extend(
                compare_bars(name, mine, theirs, PRICE_FIELDS)
                if timeframe in _HTF
                else compare_bars(name, mine, theirs)
            )
    return found


def replay_overlap(
    store: Store, series: LongSeries, calcs: Calcs, rules: ReplayRules
) -> Overlap:  # fmt: skip
    """两侧各回放一次重叠区间并逐条比对（同步，较慢；只读行情库）。

    Args:
        store: 行情库。
        series: `load_long_series` 读出的导出序列。
        calcs / rules: 与线上同一份计算器、规则与参数。

    Raises:
        ExchangeFileError: 行情库没有主序列，或两侧没有重叠的完整一天。
        Exception: 计算器或规则抛出的异常原样上抛。
    """
    from_ms, to_ms = _span(store, series, rules)
    view = cast(Store, _StoreFrom(store, from_ms))
    params = history_params(to_ms, rules.tuning)
    history = load_history(view, rules.structure, series.symbol, params)
    trimmed, fresh = _trimmed(series, history, from_ms), Freshness.of(rules.tuning)
    windows = keep_windows(rules.structure, rules.sentinels, rules.tuning)
    times = step_times(from_ms, to_ms, rules.tuning.p2_step_min * MINUTE_MS)
    _log.info("overlap_started", symbol=series.symbol, data_hash=series.data_hash,
              from_ms=times[0], to_ms=times[-1], steps=len(times))  # fmt: skip
    whole = LongFrames(trimmed, rules.structure, fresh, None)
    inputs = _compare_inputs(history.frame(times[-1]), whole.frame(times[-1]), rules)
    minutes = _side(history, times, calcs, rules, series.symbol)
    frames = LongFrames(trimmed, rules.structure, fresh, windows)
    long = _side(frames, times, calcs, rules, series.symbol)
    found = Overlap(
        symbol=series.symbol, data_hash=series.data_hash, from_ms=times[0], to_ms=times[-1],
        steps=len(times), bars=inputs.counts,
        produced={
            "event": (len(minutes.events), len(long.events)),
            "pivot": (len(minutes.pivots), len(long.pivots)),
            "metric": (len(minutes.metrics), len(long.metrics)),
        },
        inputs=tuple(sorted(inputs.diffs, key=lambda diff: (diff.ts_ms, diff.series))),
        differences=compare_sides(minutes, long, inputs.diffs),
    )  # fmt: skip
    _log.info("overlap_done", inputs=_by_kind(found), differences=_by_cause(found),
              unexpected=found.unexpected, produced=dict(found.produced))  # fmt: skip
    return found


# ---------------------------------------------------------------- 报告
def _by_kind(found: Overlap) -> dict[str, int]:
    return dict(sorted(Counter(diff.kind for diff in found.inputs).items()))


def _by_cause(found: Overlap) -> dict[str, int]:
    return dict(sorted(Counter(diff.cause for diff in found.differences).items()))


def _pairs(fields: Mapping[str, tuple[Any, Any]]) -> dict[str, dict[str, Any]]:
    return {name: {"minutes": pair[0], "long": pair[1]} for name, pair in fields.items()}


def _rows(found: Overlap, rules: ReplayRules) -> Iterator[dict[str, Any]]:
    for item in found.inputs:
        yield {"type": "input", "series": item.series, "ts_ms": item.ts_ms, "kind": item.kind,
               "detail": _pairs(item.detail)}  # fmt: skip
    for diff in found.differences:
        yield {
            "type": diff.what, "key": diff.key, "ts_ms": diff.ts_ms, "status": diff.status,
            "cause": diff.cause, "expected": diff.cause in EXPECTED_CAUSES,
            "fields": _pairs(diff.fields),
        }  # fmt: skip
    yield {
        "type": "summary", "symbol": found.symbol, "data_hash": found.data_hash,
        "from_ms": found.from_ms, "to_ms": found.to_ms, "steps": found.steps,
        "rule_versions": {
            "structure": rules.structure.rule_version, "sentinels": rules.sentinels.rule_version,
        },
        "bars": dict(found.bars),
        "produced": {what: {"minutes": n[0], "long": n[1]} for what, n in found.produced.items()},
        "inputs": _by_kind(found), "differences": _by_cause(found), "unexpected": found.unexpected,
    }  # fmt: skip


def report_lines(found: Overlap, rules: ReplayRules) -> Iterator[str]:
    """报告的全部行（JSON Lines）：先输入差异，再产物差异，最后一行是汇总。"""
    for row in _rows(found, rules):
        yield json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
