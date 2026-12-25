"""破位三规则（`box_breakout` / `breakout_failed` / `target_hit`）共用：把本轮与上一轮的破位配对。

一次破位的身份 = 周期 + 被破位箱体的 `start_ms` + 方向；同一身份在两轮之间的字段变化
（`failed`、`tp1_hit`、`tp2_hit`）就是要报的事实。上一轮没有这次破位时配对为 None：出现类规则
据此报「新破位」，状态类规则把缺席当作「尚未失败 / 尚未命中」，所以首次出现即已失败 / 已命中
的破位会在同一轮连出几条——它们都是新事实。

跟踪结束那一轮，发布的块里这次破位已经不在（有箱体时 `breakout` 为 null），但结束那根 K 线上
记下的命中 / 失败同样是新事实：`Snapshot.ended_breakouts` 带着这些跟踪的最终视图，这里把它们
当作本轮仍可见的破位一起配对（评审 L-03）。

口径开关 `breakout.track_with_new_box` 打开时，旧破位可以在新箱体旁边继续被跟踪，这时它在
`prior_breakout` 里。对三条规则来说它与 `breakout` 是同一次破位（身份不变），所以从一处挪到另一处
不会被当成新破位，之后的命中 / 失败也照样报。
"""

from __future__ import annotations

from dataclasses import dataclass

from common.logging import get_logger
from contract import Breakout, RangeBlock, RangeInfo, RangeTimeframe
from market.sentinel.rules._shared import dir_label, fmt_span
from market.sentinel.texts import TF_LABELS, fmt_usd
from market.sentinel.types import Snapshot

__all__ = ["BrokenBox", "box_kv", "paired_breakouts"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BrokenBox:
    """一次在跟踪的破位，连同被它破位的箱体。

    Attributes:
        timeframe: 周期。
        start_ms: 被破位箱体第一根 K 线的开盘时刻（去重键用它标识箱体）。
        high / low: 被破位箱体的上下沿。
        brk: 破位及其跟踪状态。
    """

    timeframe: RangeTimeframe
    start_ms: int
    high: float
    low: float
    brk: Breakout

    @property
    def ident(self) -> tuple[RangeTimeframe, int, int]:
        """破位的身份：周期、箱体起点、方向。"""
        return (self.timeframe, self.start_ms, self.brk.dir)

    @property
    def frame(self) -> str:
        """周期的写法（"4H" / "1H"）。"""
        return TF_LABELS[self.timeframe]


def _broken(timeframe: RangeTimeframe, info: RangeInfo, ts_ms: int) -> BrokenBox | None:
    prior = info.prior_breakout
    if prior is not None:  # 契约保证它与 `breakout` 不同时有值
        old = prior.range
        return BrokenBox(timeframe, old.start_ms, old.high, old.low, prior.breakout)
    if info.breakout is None:
        return None
    if info.prev_range is None:
        # 破位一定来自某个箱体；拿不到它就没法给出稳定的去重键，不猜。
        _log.warning("sentinel_breakout_without_box", timeframe=timeframe, ts_ms=ts_ms)
        return None
    box = info.prev_range
    return BrokenBox(timeframe, box.start_ms, box.high, box.low, info.breakout)


def _breakouts(block: RangeBlock, ts_ms: int) -> tuple[BrokenBox, ...]:
    """range 块里在跟踪的破位，按 4H、1H 的顺序。"""
    frames: tuple[tuple[RangeTimeframe, RangeInfo], ...] = (
        ("4h", block.range_4h),
        ("1h", block.range_1h),
    )
    found = (_broken(timeframe, info, ts_ms) for timeframe, info in frames)
    return tuple(item for item in found if item is not None)


def _just_ended(snapshot: Snapshot, tracked: tuple[BrokenBox, ...]) -> tuple[BrokenBox, ...]:
    """本轮刚结束的跟踪（最终视图）；同一身份仍在跟踪时以在跟踪的为准。"""
    live = {item.ident for item in tracked}
    ended = (
        BrokenBox(item.timeframe, item.box_start_ms, item.high, item.low, item.breakout)
        for item in snapshot.ended_breakouts
    )
    return tuple(item for item in ended if item.ident not in live)


def paired_breakouts(
    snapshot: Snapshot, prev_snapshot: Snapshot | None
) -> tuple[tuple[BrokenBox, BrokenBox | None], ...]:
    """本轮各周期在跟踪的破位，各配上上一轮的同一次破位（上一轮没有则为 None）。

    本轮刚结束的跟踪（`snapshot.ended_breakouts`）排在后面一并给出：它们在结束那根 K 线上
    新记下的命中 / 失败要靠这次配对报出来。上一轮的「刚结束」不参与——那些事实上一轮已经比过。
    任一轮没有 range 块（含进程刚启动、没有上一轮）时返回空：无从判断「由无到有」。
    """
    if prev_snapshot is None or snapshot.range_block is None or prev_snapshot.range_block is None:
        return ()
    before = {
        item.ident: item for item in _breakouts(prev_snapshot.range_block, prev_snapshot.ts_ms)
    }
    tracked = _breakouts(snapshot.range_block, snapshot.ts_ms)
    current = (*tracked, *_just_ended(snapshot, tracked))
    return tuple((item, before.get(item.ident)) for item in current)


def box_kv(item: BrokenBox) -> tuple[tuple[str, str], ...]:
    """三条规则明细里相同的开头：周期、方向、被破位的箱体、确认位。"""
    return (
        ("周期", item.frame),
        ("破位方向", dir_label(item.brk.dir)),
        ("箱体", fmt_span(item.low, item.high)),
        ("确认位", fmt_usd(item.brk.brk_px)),
    )
