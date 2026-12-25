"""迟到的事件：成交早已过去、现在才查到的，只作记录，不当成刚发生。

规则靠「这一轮的块里新出现了它」认新消息。电脑睡了一觉、断线太久之后，几小时前的强平与开平仓也是这样
冒出来的：推出去会被读成刚发生；按发现时刻登记事后表现，等于拿几小时之后的行情去评它。所以规则求完值，
再在这里核对一次实际成交时刻：

- 比发现时刻早得明显的强平，正文多一行，写明实际时段；
- 最后一笔成交已经过了推送时效（规则文件的 `notify.redeliver_window_s`）的算迟到：照常落库、进页面，
  不外推，也不登记事后表现。

迟到的标记放在去重键末尾：它跟着事件落库，重启之后、从头扫描事件表时都认得出来，不必改契约和库。
这样同一件事会有带、不带标记的两个键，由运行时保证只报其中一个（见 `twin_key`）。

强平的成交时刻只记在本进程的内存里（`chain.runtime.hl_liq`），查不到的一律原样放行，不猜。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import fmt_utc, fmt_utc_span
from common.logging import get_logger
from contract import HlPositionsBlock
from sentinelkit import Candidate

__all__ = ["LATE_RULES", "LATE_SUFFIX", "FillSpan", "is_late", "twin_key", "with_fill_time"]

_log = get_logger(__name__)

LATE_SUFFIX: Final = ":late"
_LIQ_RULE: Final = "hl_whale_liq"
_SMART_RULES: Final = frozenset({"hl_smart_move", "hl_smart_adjust"})
LATE_RULES: Final = _SMART_RULES | {_LIQ_RULE}
"""会带上迟到标记的规则：都有逐笔的成交时刻，去重键都是 `{规则}:{事件 id}`。"""
_NOTE_AFTER_MS: Final = 5 * 60_000
"""首笔成交比发现时刻早过它才写时段。在成交流里看到的，几秒到十几秒内就去查；没看到的等轮询，热层每
2 分钟一遍，都差不到 5 分钟。超过它，要么中间断过，要么这个地址本来就查得慢（温层 10 分钟、尾层
30 分钟一遍）；两种情形下「发现时刻」都不能当成成交时刻读，所以一样写明。"""


@dataclass(frozen=True, slots=True)
class FillSpan:
    """一件事的首笔与末笔成交时刻；只有一笔时两者相同。"""

    first_ms: int
    last_ms: int


def is_late(dedup_key: str) -> bool:
    """这个去重键的事件是不是迟到的。"""
    return dedup_key.endswith(LATE_SUFFIX)


def twin_key(dedup_key: str) -> str:
    """同一件事的另一个键：带标记的去掉，不带的加上。"""
    return dedup_key.removesuffix(LATE_SUFFIX) if is_late(dedup_key) else dedup_key + LATE_SUFFIX


def _times(
    cand: Candidate, block: HlPositionsBlock, spans: Mapping[str, FillSpan]
) -> tuple[FillSpan, int] | None:
    """（实际成交的时段，块里写的时刻）；不归这里管、或查不到成交时刻时为 None。"""
    event_id = cand.dedup_key.removeprefix(f"{cand.rule_id}:")
    if cand.rule_id == _LIQ_RULE:
        found_ms = next((e.ts_ms for e in block.liq_events if e.id == event_id), None)
        span = spans.get(event_id)
        return None if span is None or found_ms is None else (span, found_ms)
    if cand.rule_id in _SMART_RULES:
        traded_ms = next((e.ts_ms for e in block.smart_events if e.id == event_id), None)
        return None if traded_ms is None else (FillSpan(traded_ms, traded_ms), traded_ms)
    return None


def _span_text(span: FillSpan) -> str:
    first, last = fmt_utc(span.first_ms), fmt_utc(span.last_ms)
    if first == last:
        return first
    if first.split(" ", 1)[0] != last.split(" ", 1)[0]:
        return f"{first.removesuffix(' UTC')} – {last}"
    return fmt_utc_span(span.first_ms, span.last_ms)


def with_fill_time(
    cand: Candidate,
    snapshot: ChainSnapshot,
    spans: Mapping[str, FillSpan],
    late_after_ms: int,
) -> Candidate:
    """核对实际成交时刻：该写时段的加一行，迟到的再给去重键带上标记；都不是就原样返回。

    聪明钱的动作本来就写着成交时刻，只在迟到时才加那一行。

    Args:
        spans: 强平事件的 id → 用来确认它的那些成交的首末时刻。
        late_after_ms: 末笔成交早于本轮超过它算迟到。
    """
    times = None if snapshot.hl is None else _times(cand, snapshot.hl, spans)
    if times is None:
        return cand
    span, found_ms = times
    late = snapshot.now_ms - span.last_ms > late_after_ms
    if not late and found_ms - span.first_ms <= _NOTE_AFTER_MS:
        return cand
    _log.info(
        "sentinel_fill_time_noted", dedup_key=cand.dedup_key, now_ms=snapshot.now_ms,
        first_fill_ms=span.first_ms, last_fill_ms=span.last_ms, found_ms=found_ms, late=late,
        late_after_ms=late_after_ms,
    )  # fmt: skip
    what = "实际强平" if cand.rule_id == _LIQ_RULE else "实际成交"
    note = f"{what}在 {_span_text(span)}，到 {fmt_utc(snapshot.now_ms)} 才确认"
    if late:
        note += "；已过去太久，只作记录"
    return replace(
        cand,
        lines=(*cand.lines[:1], note, *cand.lines[1:]),
        dedup_key=cand.dedup_key + (LATE_SUFFIX if late else ""),
    )
