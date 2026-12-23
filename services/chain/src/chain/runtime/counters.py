"""哨兵要的跨轮计数（规格第 10 节）：纯函数推进，由运行时存进 `calc_states`，重启不丢。"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from chain.sentinel import CHAIN_DATA_KINDS
from contract import HlPositionsBlock

__all__ = ["INITIAL_COUNTERS", "SentinelCounters", "next_counters", "warm_kinds"]


@dataclass(frozen=True, slots=True)
class SentinelCounters:
    """跨轮状态。

    Attributes:
        last_round_ms: 上一轮的时刻；0 表示还没有过。
        magnet_label, magnet_label_rounds: 当前磁力标签与它连续成立的轮数；没有磁力为 None 与 0。
        coverage_low_since_ms, marketdb_bad_since_ms: 见 `ChainSnapshot`。
        kinds_seen: (数据种类, 最近一次具备它的轮次时刻)，按 `CHAIN_DATA_KINDS` 的顺序。
        leaderboard_since_ms: 排行榜最近一次成功的时刻；还没有成功过时是开始等它的那一轮。采集器
            重启后就不记得上次成功，所以要记在这里。
    """

    last_round_ms: int = 0
    magnet_label: str | None = None
    magnet_label_rounds: int = 0
    coverage_low_since_ms: int | None = None
    marketdb_bad_since_ms: int | None = None
    kinds_seen: tuple[tuple[str, int], ...] = ()
    leaderboard_since_ms: int | None = None


INITIAL_COUNTERS = SentinelCounters()


def _since(prev_ms: int | None, active: bool, now_ms: int) -> int | None:
    if not active:
        return None
    return now_ms if prev_ms is None else prev_ms


def next_counters(
    prev: SentinelCounters,
    *,
    now_ms: int,
    hl_enabled: bool,
    hl: HlPositionsBlock | None,
    market_ok: bool | None,
    coverage_min_pct: float,
    kinds: Collection[str],
    resume_ms: int,
    leaderboard_ok_ms: int | None = None,
) -> SentinelCounters:
    """推进一轮。

    与上一轮相隔超过 `resume_ms`（停机太久）时，「持续了多久」已经无从谈起，时长类计数从头算。

    Args:
        hl: 本轮的块。启用了 HL 却没有块、或覆盖率算不出，都按「覆盖率低」计时。
        market_ok: 只读市场库是否正常；没有配置为 None。
        kinds: 本轮具备的数据种类。
        leaderboard_ok_ms: 采集器报的排行榜最近一次成功；本进程里还没有成功过为 None。
    """
    base = prev if now_ms - prev.last_round_ms <= resume_ms else INITIAL_COUNTERS
    magnet = None if hl is None or hl.liq_map is None else hl.liq_map.magnet
    label = None if magnet is None else magnet.label
    rounds = 0
    if label is not None:
        rounds = base.magnet_label_rounds + 1 if label == base.magnet_label else 1
    pct = None if hl is None else hl.coverage.pct
    coverage_low = hl_enabled and (pct is None or pct < coverage_min_pct)
    waiting = hl_enabled and leaderboard_ok_ms is None
    seen = dict(prev.kinds_seen) | dict.fromkeys(kinds, now_ms)
    return SentinelCounters(
        last_round_ms=now_ms,
        magnet_label=label,
        magnet_label_rounds=rounds,
        coverage_low_since_ms=_since(base.coverage_low_since_ms, coverage_low, now_ms),
        marketdb_bad_since_ms=_since(base.marketdb_bad_since_ms, market_ok is False, now_ms),
        kinds_seen=tuple((kind, seen[kind]) for kind in CHAIN_DATA_KINDS if kind in seen),
        leaderboard_since_ms=(
            _since(base.leaderboard_since_ms, waiting, now_ms) if waiting else leaderboard_ok_ms
        ),
    )


def warm_kinds(prev: SentinelCounters, now_ms: int, resume_ms: int) -> frozenset[str]:
    """本轮之前、`resume_ms` 以内已经具备过的数据种类。

    某类数据第一次出现（冷启动首轮、长时间中断后恢复）时，规则会把一批早已存在的状态当成「新发生」。
    依赖这类数据的事件只落库、不外推。
    """
    return frozenset(kind for kind, seen_ms in prev.kinds_seen if now_ms - seen_ms <= resume_ms)
