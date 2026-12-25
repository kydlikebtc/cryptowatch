"""群体成员的登记：谁在什么时段属于哪个群体（P6 规格 4.2）。

数据库里只有每个地址**现在**的标签与鲸标记，没有历史；而净变化要知道窗口起点那一刻谁在群体里。所以每轮
把「没过期、带标签或是鲸」的仓位登记成时段，存进 `calc_states`，重启后接着用。

同时登记两件决定「算不算得出」的事：
- 哪些时段真的看着（`observed`）：停机、休眠、大面积过期期间没人看着，窗口起点落在里面就算不出；
- 哪些变化的发生时刻说不清（`gaps`）：上一次查询在很久以前，或在一次停机之前。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from chain.calc.hl.coverage import stale_share_pct
from chain.domain import HlTag, PollGap, TrackedPosition
from common.logging import get_logger
from contract import HlGroup

__all__ = [
    "EMPTY_LEDGER",
    "GroupLedger",
    "LedgerLimits",
    "MemberSpan",
    "segment_at",
    "step_ledger",
    "watched_since",
    "window_known",
]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class LedgerLimits:
    """登记用的几个时限，都取自已有的规则，不另立门槛。

    Attributes:
        max_gap_ms: 相邻两轮隔多久以内算一直看着；取热层的新鲜度时限。
        late_ms: 窗口起点时，对一个地址的上一次查询最多可以有多旧；取尾层的新鲜度时限。
        keep_ms: 登记保留多久，不短于最长的窗口。
        max_stale_pct: 过期仓位占比超过它的一轮不算数；取覆盖率降级的门槛。
    """

    max_gap_ms: int
    late_ms: int
    keep_ms: int
    max_stale_pct: float


@dataclass(frozen=True, slots=True)
class MemberSpan:
    """一个地址以同一身份计入群体的一段时间 `[from_ms, to_ms)`。

    Attributes:
        to_ms: 第一次看到它不再以这个身份计入的那一轮；仍在为 None。
        size: 这段时间里最后一次看到的带符号仓位。
    """

    address: str
    tag: HlTag | None
    is_whale: bool
    from_ms: int
    to_ms: int | None
    size: float

    def covers(self, ts_ms: int) -> bool:
        """这一刻是否在这段时间里。"""
        return self.from_ms <= ts_ms and (self.to_ms is None or ts_ms < self.to_ms)

    def belongs(self, group: HlGroup) -> bool:
        """是否属于这个群体；鲸是独立标记，与标签群体有重叠。"""
        return self.is_whale if group == "whale" else self.tag == group


@dataclass(frozen=True, slots=True)
class GroupLedger:
    """登记状态（`calc_states` 的键 "hl.groups"）。

    Attributes:
        cursor_ms: 最近一次登记的那一轮。
        observed: 一直看着的时段（两端都含），升序、互不相接。
        spans: 按 `(address, from_ms)` 升序；同一地址的时段不重叠。
        gaps: 发生时刻可能说不清的变化，按 `(seen_ms, address)` 升序。
    """

    cursor_ms: int = 0
    observed: tuple[tuple[int, int], ...] = ()
    spans: tuple[MemberSpan, ...] = ()
    gaps: tuple[PollGap, ...] = ()


EMPTY_LEDGER: Final = GroupLedger()


def segment_at(ledger: GroupLedger, ts_ms: int) -> tuple[int, int] | None:
    """这一刻所在的、一直看着的时段；没人看着为 None。"""
    return next((s for s in ledger.observed if s[0] <= ts_ms <= s[1]), None)


def window_known(ledger: GroupLedger, since_ms: int, now_ms: int) -> bool:
    """窗口 `(since_ms, now_ms]` 能不能算：本轮已登记，且起点那一刻看着。

    中间停过机没有关系：两头的成员与仓位都看得见，变化是净额，不需要知道中间每一步。
    """
    return ledger.cursor_ms == now_ms and segment_at(ledger, since_ms) is not None


def watched_since(ledger: GroupLedger, now_ms: int) -> int | None:
    """从哪一刻起一直看着、中间没断过；本轮没有登记成功为 None。

    给逐笔累加的量（近 1 小时的加仓、减仓）用。它们比 `window_known` 要求更高：断档期间的变化都是
    恢复后第一次查询才发现的，发生时刻记成了那时，会把停机或休眠几个小时里的量全算进窗口。
    """
    if ledger.cursor_ms != now_ms or not ledger.observed:
        return None
    return ledger.observed[-1][0]


def _extended(
    observed: tuple[tuple[int, int], ...], now_ms: int, limits: LedgerLimits
) -> tuple[tuple[int, int], ...]:
    kept = tuple(s for s in observed if s[1] >= now_ms - limits.keep_ms)
    if kept and now_ms - kept[-1][1] <= limits.max_gap_ms:
        return (*kept[:-1], (kept[-1][0], now_ms))
    return (*kept, (now_ms, now_ms))


def _next_spans(
    spans: Iterable[MemberSpan], members: Mapping[str, TrackedPosition], now_ms: int, cutoff_ms: int
) -> tuple[MemberSpan, ...]:
    """身份没变的续上并更新仓位，变了或不再计入的就此结束，新的从本轮开始。"""
    out: list[MemberSpan] = []
    continued: set[str] = set()
    for span in spans:
        if span.to_ms is not None:
            if span.to_ms > cutoff_ms:
                out.append(span)
            continue
        row = members.get(span.address)
        if row is not None and (row.tag, row.is_whale) == (span.tag, span.is_whale):
            continued.add(span.address)
            out.append(replace(span, size=row.position.size_base))
        else:
            out.append(replace(span, to_ms=now_ms))
    out += [
        MemberSpan(address, row.tag, row.is_whale, now_ms, None, row.position.size_base)
        for address, row in members.items()
        if address not in continued
    ]
    return tuple(sorted(out, key=lambda s: (s.address, s.from_ms)))


def _unclear(
    gaps: Iterable[PollGap],
    observed: Sequence[tuple[int, int]],
    cutoff_ms: int,
    limits: LedgerLimits,
) -> tuple[PollGap, ...]:
    """只留可能说不清的：相隔太久，或两次查询之间断过。每天几万次平常的变化不进状态。"""
    kept = {
        gap
        for gap in gaps
        if gap.seen_ms > cutoff_ms
        and (
            gap.seen_ms - gap.known_ms > limits.late_ms
            or any(gap.known_ms < start < gap.seen_ms for start, _end in observed)
        )
    }
    return tuple(sorted(kept, key=lambda g: (g.seen_ms, g.address)))


def step_ledger(
    ledger: GroupLedger,
    fresh: Sequence[TrackedPosition],
    stale: Sequence[TrackedPosition],
    gaps: Sequence[PollGap],
    *,
    now_ms: int,
    limits: LedgerLimits,
) -> GroupLedger:
    """登记一轮，返回新的状态。

    - 一个仓位都没有、或过期占比超过上限的一轮不登记（重启后大家都还没轮询到，不是一起离场），
      只收下 `gaps`；
    - 时刻倒退（对时把钟往回拨）时丢掉全部登记从头来：之前记的时段与现在的时刻对不上；
    - 同一轮重复执行，结果不变。

    Args:
        fresh, stale: `split_fresh` 的两部分；只登记新鲜的，与各群体当前持仓的口径一致。
        gaps: 上一轮以来「数量变了」的查询。
    """
    if now_ms < ledger.cursor_ms:
        _log.warning("hl_group_ledger_reset", reason="clock_backwards", now_ms=now_ms,
                     cursor_ms=ledger.cursor_ms, spans=len(ledger.spans))  # fmt: skip
        ledger = EMPTY_LEDGER
    cutoff_ms = now_ms - limits.keep_ms
    stale_pct = stale_share_pct(fresh, stale)
    if stale_pct is None or stale_pct > limits.max_stale_pct:
        _log.warning("hl_group_round_untrusted", now_ms=now_ms, stale_pct=stale_pct,
                     limit_pct=limits.max_stale_pct,
                     fresh_n=len(fresh), stale_n=len(stale))  # fmt: skip
        seen = _unclear((*ledger.gaps, *gaps), ledger.observed, cutoff_ms, limits)
        return replace(ledger, gaps=seen)
    observed = _extended(ledger.observed, now_ms, limits)
    if len(observed) > 1 and observed[-1] == (now_ms, now_ms) and ledger.cursor_ms != now_ms:
        _log.info("hl_group_watch_resumed", now_ms=now_ms, blind_ms=now_ms - observed[-2][1])
    members = {row.position.address: row for row in fresh if row.tag is not None or row.is_whale}
    return GroupLedger(
        cursor_ms=now_ms,
        observed=observed,
        spans=_next_spans(ledger.spans, members, now_ms, cutoff_ms),
        gaps=_unclear((*ledger.gaps, *gaps), observed, cutoff_ms, limits),
    )
