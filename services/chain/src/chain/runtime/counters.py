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
        kinds_seen: (数据种类, 最近一次具备它的轮次时刻)，按 `CHAIN_DATA_KINDS` 的顺序；HL 的空块
            （没有价格或覆盖率）不算具备。
        leaderboard_since_ms: 从何时起算「多久没成功」：排行榜最近一次成功的时刻；还没有成功过、或
            之后中断过的，是开始等它、恢复运行的那一轮。采集器重启后就不记得上次成功，所以要记在这里。
    """

    last_round_ms: int = 0
    magnet_label: str | None = None
    magnet_label_rounds: int = 0
    coverage_low_since_ms: int | None = None
    marketdb_bad_since_ms: int | None = None
    kinds_seen: tuple[tuple[str, int], ...] = ()
    leaderboard_since_ms: int | None = None


INITIAL_COUNTERS = SentinelCounters()


def _usable(since_ms: int | None, now_ms: int) -> int | None:
    """上一轮存下的起点；落在本轮之后的不能再用。

    墙上时钟一度快过、又校正回来就会这样：留着它，「持续了多久」一直是负数，要等真实时间追上那一刻
    才报得出来，而且它存在库里，重启也带着。
    """
    return None if since_ms is None or since_ms > now_ms else since_ms


def _seen_before(prev: SentinelCounters, now_ms: int) -> dict[str, int]:
    """之前见过的数据种类 → 时刻；落在本轮之后的当作没见过，理由同 `_usable`。

    留着它，断档之后的第一轮会被当成一直有数据，攒下的旧事件就当成刚发生推了出去。
    """
    return {kind: ms for kind, ms in prev.kinds_seen if _usable(ms, now_ms) is not None}


def _since(prev_ms: int | None, active: bool, now_ms: int) -> int | None:
    if not active:
        return None
    return now_ms if prev_ms is None else prev_ms


def _waiting_since(prev_ms: int | None, ok_ms: int | None, now_ms: int, *, paused: bool) -> int:
    """从何时起算排行榜「多久没成功」。

    中断期间没有人去取，不能算成取不到：从恢复的那一轮起算，一直保持到有更晚的成功为止。
    """
    known = (now_ms if paused else prev_ms, ok_ms)
    return max((ms for ms in known if ms is not None), default=now_ms)


def _seen_now(kinds: Collection[str], hl: HlPositionsBlock | None) -> frozenset[str]:
    """本轮真的到了的数据种类。

    睡眠中短暂唤醒、还连不上网时也会出块，只是价格与覆盖率都是空的。把它当成「一直有数据」，恢复后的
    第一轮就会把攒下的旧事件当成刚发生推出去。只影响外推与否，规则照常拿这个块求值。
    """
    blank = hl is None or hl.price is None or hl.coverage.pct is None
    return frozenset(kind for kind in kinds if kind != "hl" or not blank)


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
    paused: bool,
    leaderboard_ok_ms: int | None = None,
) -> SentinelCounters:
    """推进一轮。

    与上一轮相隔超过 `resume_ms`（停机太久）时，跨轮状态已经接不上，除 `kinds_seen` 外从头算。

    Args:
        hl: 本轮的块。启用了 HL 却没有块、或覆盖率算不出，都按「覆盖率低」计时。
        market_ok: 只读市场库是否正常；没有配置为 None。
        kinds: 本轮具备的数据种类。
        paused: 与上一轮之间自己中断过（电脑睡眠、停机）。那段时间没有人在看，「持续了多久」一律从
            这一轮重新算；磁力标签等其余状态照旧接着。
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
    low_since = None if paused else _usable(base.coverage_low_since_ms, now_ms)
    bad_since = None if paused else _usable(base.marketdb_bad_since_ms, now_ms)
    waiting = _usable(base.leaderboard_since_ms, now_ms)
    seen = _seen_before(prev, now_ms) | dict.fromkeys(_seen_now(kinds, hl), now_ms)
    return SentinelCounters(
        last_round_ms=now_ms,
        magnet_label=label,
        magnet_label_rounds=rounds,
        coverage_low_since_ms=_since(low_since, coverage_low, now_ms),
        marketdb_bad_since_ms=_since(bad_since, market_ok is False, now_ms),
        kinds_seen=tuple((kind, seen[kind]) for kind in CHAIN_DATA_KINDS if kind in seen),
        leaderboard_since_ms=(
            _waiting_since(waiting, leaderboard_ok_ms, now_ms, paused=paused)
            if hl_enabled
            else leaderboard_ok_ms
        ),
    )


def warm_kinds(prev: SentinelCounters, now_ms: int, resume_ms: int) -> frozenset[str]:
    """本轮之前、`resume_ms` 以内已经具备过的数据种类。

    某类数据第一次出现（冷启动首轮、长时间中断后恢复）时，规则会把一批早已存在的状态当成「新发生」。
    依赖这类数据的事件只落库、不外推。
    """
    seen = _seen_before(prev, now_ms)
    return frozenset(kind for kind, seen_ms in seen.items() if now_ms - seen_ms <= resume_ms)
