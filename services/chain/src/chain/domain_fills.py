"""领域类型 · 做市地址的成交汇总（P6 规格 4.4）。经 `chain.domain` 再导出。

做市地址一天能有上万条成交，逐条留着库会越来越大。这里把较早的明细按「标的 × 小时」折成一行，
画像从「汇总 + 近几天的明细」算。一行里分开记三段盈亏，窗口从任意一个整点切开，算出来的回合都与
用明细算的一致：起点之前就开着的回合只计起点之后的部分，起点之后的一笔不少。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from chain.domain_hl import HlFill

__all__ = ["FOLD_HOUR_MS", "FillHistory", "HeadState", "HlFillHour"]

FOLD_HOUR_MS: Final = 3_600_000
"""汇总的粒度：一小时。

统计窗口的起点只能落在格子边上，所以折过的地址，画像截止到上一个整点：最多晚算一小时的成交。
格子是一天的话，要么晚一天，要么起点差半天——真实成交上有 2% 的取样时刻标签会因此变掉。
"""
HeadState = Literal["open", "closed", "lost"]
"""带进这个小时的回合怎么样了：到小时末仍开着 / 平掉了 / 中间断档、看不到是怎么平的。"""


@dataclass(frozen=True, slots=True)
class HlFillHour:
    """一个地址在一个标的上一小时的永续成交（表 `hl_fill_hours`，主键 地址 + hour_ms + symbol）。

    盈亏都是「已实现盈亏 − 手续费」，口径同画像。

    Attributes:
        hour_ms: UTC 整点，这一小时是 `[hour_ms, hour_ms + 1 小时)`。
        vlm_usd, maker_usd: 成交额与其中挂单的部分。
        end_position_base: 这一小时最后一笔之后的带符号仓位；0 表示没有仓位。
        head: 上一行留下的回合的结局；没有带进来的回合为 None。
        head_pnl_usd: 带进来的回合在这一小时里的盈亏；`lost` 的不计入任何统计。
        head_liq: 带进来的回合在这一小时里有自己被强平的成交。
        rounds_n, wins_n, rounds_pnl_usd: 开头（或第一次看见）与平仓都在这一小时里的回合。
        rounds_liq_n: 上面这些回合，加上在这一小时里断档的，有几个出现过强平。
        tail_pnl_usd, tail_liq: 这一小时里新开、到小时末仍开着的回合；没有为 0 与 False。
    """

    symbol: str
    hour_ms: int
    fills_n: int
    vlm_usd: float
    maker_usd: float
    end_position_base: float
    head: HeadState | None = None
    head_pnl_usd: float = 0.0
    head_liq: bool = False
    rounds_n: int = 0
    wins_n: int = 0
    rounds_pnl_usd: float = 0.0
    rounds_liq_n: int = 0
    tail_pnl_usd: float = 0.0
    tail_liq: bool = False


@dataclass(frozen=True, slots=True)
class FillHistory:
    """一个地址某个时间窗内的成交：汇总在前，明细在后，两段首尾相接、不重叠。

    Attributes:
        folded_to_ms: 早于它的明细已经折成汇总并删除；从没折过为 None。
        hours: 按 `(hour_ms, symbol)` 升序，全部早于 `folded_to_ms`。
        fills: 按 `(ts_ms, tid)` 升序，全部不早于 `folded_to_ms`。
    """

    folded_to_ms: int | None = None
    hours: tuple[HlFillHour, ...] = ()
    fills: tuple[HlFill, ...] = ()
