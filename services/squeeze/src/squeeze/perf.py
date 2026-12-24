"""阶段事后表现（P5 规格第 4 节）：阶段 × 周期 × 归因窗口。纯函数。

- 全部是做多视角，胜率 = 收益 > 0 的占比（等于 0 不算赢）。
- 与同期基准的差（`edges`）：平均收益减去同一批信号各自窗口里基准的平均收益，只用两种基准都取到的
  样本；基准有两种，`edge_pct` 一个数说不清，恒为 None。
- 已回填不足 30 条时只给样本数（契约强制）。
- 有效样本数 `n_eff`：同一个币（**两所合并**）的信号，间隔小于窗口的只算一条，再对各币求和。
  胜率用全部样本算，它的区间按 `n_eff` 放宽——同一段行情被记了多次，不能当成多份独立证据。
  不同币同涨同跌的相关性没有计入，所以区间仍偏乐观。
- 聚集度：与**同币**上一条信号间隔小于窗口的占比，分母是全部已回填样本。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import fmean, median
from types import MappingProxyType
from typing import Final

from contract import (
    SqueezeRules,
    StageCode,
    StageEdge,
    StagePerf,
    WindowStats,
    sample_tag_of,
)
from quant.stats.effn import non_overlapping
from quant.stats.wilson import wilson_interval
from squeeze.storage import NO_BENCHMARK, Benchmark, StoredSignal

_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_DIGITS: Final = 4
"""块里百分数保留的小数位，与哨兵表现块一致。"""
_NO_FIGURES: Final[Mapping[str, float | None]] = MappingProxyType(
    dict.fromkeys(set(WindowStats.model_fields) - {"window_h", "filled", "sample_tag"})
)
"""样本不足：除样本数外全部留空。"""


def _pct(share: float) -> float:
    return round(share * 100, _DIGITS)


@dataclass(frozen=True, slots=True)
class ReturnSample:
    """一条信号在一个窗口上的结果，百分数。"""

    sym: str
    triggered_ms: int
    ret_pct: float
    benchmark: Benchmark = NO_BENCHMARK


def _times_by_sym(samples: Sequence[ReturnSample]) -> tuple[tuple[int, ...], ...]:
    """每个币的触发时刻，升序。"""
    grouped: defaultdict[str, list[int]] = defaultdict(list)
    for sample in samples:
        grouped[sample.sym].append(sample.triggered_ms)
    return tuple(tuple(sorted(times)) for times in grouped.values())


def return_figures(samples: Sequence[ReturnSample], window_h: int) -> dict[str, float]:
    """一组样本（至少一条）只由收益就能算的统计值，键是 `WindowStats` 的字段名。"""
    window_ms = window_h * _HOUR_MS
    times = _times_by_sym(samples)
    n_eff = sum(len(non_overlapping(t, window_ms)) for t in times)
    clustered = sum(b - a < window_ms for t in times for a, b in pairwise(t))
    rets = [s.ret_pct for s in samples]
    win_rate = sum(ret > 0 for ret in rets) / len(rets)
    low, high = wilson_interval(win_rate * n_eff, n_eff) or (0.0, 1.0)  # n_eff ≥ 1，必有区间
    return {
        "n_eff": n_eff,
        "win_rate_pct": _pct(win_rate),
        "ci_low_pct": _pct(low),
        "ci_high_pct": _pct(high),
        "avg_ret_pct": round(fmean(rets), _DIGITS),
        "med_ret_pct": round(median(rets), _DIGITS),
        "avg_abs_ret_pct": round(fmean(abs(ret) for ret in rets), _DIGITS),
        "cluster_share_pct": _pct(clustered / len(samples)),
    }


def stage_edge(samples: Sequence[ReturnSample], window_h: int) -> StageEdge:
    """一组样本相对两种同期基准的差；两种基准都有的不足 30 条时只给条数。"""
    both = [
        (s.ret_pct, s.benchmark.btc_ret_pct, s.benchmark.peers_ret_pct)
        for s in samples
        if s.benchmark.btc_ret_pct is not None and s.benchmark.peers_ret_pct is not None
    ]
    if sample_tag_of(len(both)) == "insufficient":
        return StageEdge(window_h=window_h, n=len(both), vs_btc_pct=None, vs_peers_pct=None)
    return StageEdge(
        window_h=window_h,
        n=len(both),
        vs_btc_pct=round(fmean(ret - btc for ret, btc, _ in both), _DIGITS),
        vs_peers_pct=round(fmean(ret - peers for ret, _, peers in both), _DIGITS),
    )


def _samples(signals: Sequence[StoredSignal], window_h: int) -> list[ReturnSample]:
    return [
        ReturnSample(s.sym, s.triggered_ms, o.ret_pct, o.benchmark)
        for s in signals
        if (o := s.outcome(window_h)) is not None
    ]


def _window(signals: Sequence[StoredSignal], window_h: int) -> WindowStats:
    """一组信号在一个窗口上的统计；样本不足时只给样本数。"""
    done = [o for s in signals if (o := s.outcome(window_h)) is not None]
    tag = sample_tag_of(len(done))
    figures = _NO_FIGURES
    if tag != "insufficient":
        figures = {
            **_NO_FIGURES,
            **return_figures(_samples(signals, window_h), window_h),
            "avg_mfe_pct": round(fmean(o.mfe_pct for o in done), _DIGITS),
            "avg_mae_pct": round(fmean(o.mae_pct for o in done), _DIGITS),
        }
    return WindowStats.model_validate(
        {"window_h": window_h, "filled": len(done), "sample_tag": tag, **figures}
    )


def _row(
    stage: StageCode, period_d: int, signals: Sequence[StoredSignal], rules: SqueezeRules
) -> StagePerf:
    windows = sorted(rules.signals.windows_h)
    return StagePerf(
        stage_code=stage,
        period_d=period_d,
        rule_version=rules.rule_version,
        n=len(signals),
        by_window=tuple(_window(signals, w) for w in windows),
        edges=tuple(stage_edge(_samples(signals, w), w) for w in windows),
    )


def stage_perf(
    signals: Sequence[StoredSignal], rules: SqueezeRules, *, now_ms: int
) -> tuple[StagePerf, ...]:
    """按周期（升序）、再按规则里的阶段顺序，各出一行；没有信号的阶段不出。

    Args:
        signals: **现行规则版本**记下的信号，至少覆盖最长的周期；顺序不限。
        rules: 现行规则。
        now_ms: 周期从这一刻往回数，边界上的算在内。
    """
    rows: list[StagePerf] = []
    for period_d in rules.signals.perf_periods_d:
        since_ms = now_ms - period_d * _DAY_MS
        recent = [s for s in signals if s.triggered_ms >= since_ms]
        for meta in rules.stages:
            mine = [s for s in recent if s.stage_code == meta.code]
            if mine:
                rows.append(_row(meta.code, period_d, mine, rules))
    return tuple(rows)
