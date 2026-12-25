"""在归档与链上库的副本上重跑链上哨兵（P6 规格 4.3）：不发布、不推送、不写库。

判定用的是常驻服务的同一个 `SentinelJudge`，只有近期事件放在内存里。开头先装入窗口之前线上已经报过
的事件，去重与冷却才接得上；它们不算回放的产出。没有任何一步读墙上时钟，同一份副本跑两次结果
逐字节相同。

上下文句不回放：行情侧只留最近一轮的，当时那一句已经没有了。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from chain.ports import OpsStore
from chain.runtime.sentinel_feed import Feed, ReplayRound, Tier, TradeWindows
from chain.runtime.sentinel_resume import pack_round, resume_from
from chain.runtime.sentinel_round import RoundMemory, SentinelJudge
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, S_MS
from chain.sentinel import ChainDataKind, available_kinds, default_registry
from common.logging import get_logger
from contract import SentinelEvent
from sentinelkit import EngineCfg

__all__ = ["Lane", "ReplayLog", "RoundMark", "replay_rounds", "seed_events"]

_log = get_logger(__name__)
_TAKER_RULE = "big_taker_trade"


@dataclass(frozen=True, slots=True)
class RoundMark:
    """一轮的概况，对照时用来说明差异从哪来。

    Attributes:
        baseline: 这一轮没有上一轮可比（回放的第一轮，或断档超过能接上的时长）。
        resumed: 断档之后的第一轮，按「重启后接着比」处理。
    """

    ts_ms: int
    tier: Tier
    gap_ms: int | None
    kinds: frozenset[ChainDataKind]
    baseline: bool
    resumed: bool


class ReplayLog:
    """内存里的事件表，接口同库；开头装着窗口之前线上报过的事件。"""

    def __init__(self, seeds: Sequence[SentinelEvent]) -> None:
        self._rows = sorted(seeds, key=lambda e: (e.ts_ms, e.id))
        self._times = [event.ts_ms for event in self._rows]
        self._by_key: dict[str, list[SentinelEvent]] = defaultdict(list)
        for event in self._rows:
            self._by_key[event.dedup_key].append(event)

    def add(self, events: Sequence[SentinelEvent]) -> None:
        """记下一轮的新事件；时刻只会往后走。"""
        for event in events:
            self._rows.append(event)
            self._times.append(event.ts_ms)
            self._by_key[event.dedup_key].append(event)

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        """`[start_ms, end_ms)` 内的事件。"""
        lo, hi = bisect_left(self._times, start_ms), bisect_left(self._times, end_ms)
        return tuple(self._rows[lo:hi])

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        """某个去重键自 `since_ms` 以来的事件。"""
        return tuple(e for e in self._by_key.get(dedup_key, ()) if e.ts_ms >= since_ms)


def seed_events(
    store: OpsStore, start_ms: int, cfgs: Sequence[EngineCfg]
) -> tuple[SentinelEvent, ...]:
    """窗口之前、仍可能影响去重与冷却的线上事件。

    Raises:
        chain.errors.StorageError: 读库失败。
    """
    reach = max(
        max(cfg.engine.recent_window_h * HOUR_MS, *(r.dedup_s * S_MS for r in cfg.rules.values()))
        for cfg in cfgs
    )
    return store.sentinel_events(start_ms - round(reach), start_ms)


@dataclass(slots=True)
class Lane:
    """一份规则文件的一遍回放；几份规则在同一批输入上并排跑。

    Attributes:
        events: 这一遍产出的事件，按时刻升序。
        silent: 其中线上不会外推的（依赖的数据刚出现，或迟到），事件 id。
        proposed: 去重键 → 它成为候选的各轮时刻（升序）；去重、冷却、限量挡下的也在内。
        marks: 每一轮的概况。
    """

    cfg: EngineCfg
    log: ReplayLog
    events: list[SentinelEvent] = field(default_factory=list)
    silent: set[str] = field(default_factory=set)
    proposed: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    marks: list[RoundMark] = field(default_factory=list)
    _memory: RoundMemory = field(default_factory=RoundMemory)
    _judge: SentinelJudge = field(init=False)
    _window_ms: int = field(init=False)

    def __post_init__(self) -> None:
        self._judge = SentinelJudge(self.cfg, default_registry())
        self._window_ms = round(self.cfg.rule(_TAKER_RULE).param("window_min") * MINUTE_MS)

    @property
    def resume_ms(self) -> int:
        """停机多久以内算接得上。"""
        return self._judge.resume_ms

    def step(self, item: ReplayRound, windows: TradeWindows) -> None:
        """走一轮。

        断档的那一轮按服务重启处理：从落库的精简版恢复，走的正是线上重启后的那段代码。

        Raises:
            chain.errors.StorageError: 读大额成交失败。
        """
        now_ms, gap_ms = item.inputs.now_ms, item.gap_ms
        resumed = item.is_break or (gap_ms is not None and gap_ms > self.resume_ms)
        if resumed:
            self._memory = self._restarted(now_ms)
        memory = self._memory
        window = windows.at(now_ms, self._window_ms)
        judged = self._judge.judge(
            item.inputs, window, memory, self.log, lambda _now: None, paused=item.is_break
        )
        snapshot = judged.memory.prev
        self.marks.append(
            RoundMark(
                ts_ms=now_ms,
                tier=item.tier,
                gap_ms=gap_ms,
                kinds=frozenset() if snapshot is None else available_kinds(snapshot),
                baseline=memory.prev is None and memory.resume is None,
                resumed=resumed and memory.resume is not None,
            )
        )
        for cand in judged.candidates:
            self.proposed[cand.dedup_key].append(now_ms)
        self.log.add(judged.events)
        self.events += judged.events
        self.silent |= {
            e.id for e in judged.events if self._judge.silent_reason(e, judged.warm) is not None
        }
        self._memory = judged.memory

    def _restarted(self, now_ms: int) -> RoundMemory:
        memory = self._memory
        if memory.prev is None:
            return RoundMemory(memory.counters)
        saved = pack_round(memory.prev, memory.resume)
        point = resume_from(saved, now_ms=now_ms, resume_ms=self.resume_ms)
        return RoundMemory(memory.counters, resume=point)

    # ------------------------------------------------------------ 对照时查的
    def proposed_near(self, dedup_key: str, ts_ms: int, slack_ms: int) -> bool:
        """`ts_ms` 前后 `slack_ms` 内的某一轮，它是不是候选。"""
        times = self.proposed.get(dedup_key, [])
        at = bisect_left(times, ts_ms - slack_ms)
        return at < len(times) and times[at] <= ts_ms + slack_ms

    def mark_at(self, ts_ms: int) -> RoundMark | None:
        """离 `ts_ms` 最近的一轮；一轮都没有为 None。"""
        at = bisect_right(self.marks, ts_ms, key=lambda mark: mark.ts_ms)
        near = self.marks[max(0, at - 1) : at + 1]
        return min(near, key=lambda mark: abs(mark.ts_ms - ts_ms), default=None)


def replay_rounds(feed: Feed, windows: TradeWindows, lanes: Sequence[Lane]) -> None:
    """把每一轮依次喂给各份规则。

    Raises:
        chain.runtime.archive_reader.ArchiveError, chain.errors.StorageError: 副本读不了。
    """
    for item in feed.rounds():
        for lane in lanes:
            lane.step(item, windows)
    _log.info(
        "sentinel_replay_done", rounds=len(feed.times),
        lanes={lane.cfg.rule_version: len(lane.events) for lane in lanes},
    )  # fmt: skip
