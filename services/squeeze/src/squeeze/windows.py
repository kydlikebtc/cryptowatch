"""归因窗口的时刻与一轮回填的清单（纯函数）：K 线范围、是否到期、是否过了放弃期限、先填谁。"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Final

from contract import SignalRules
from squeeze.storage import StoredSignal

KLINE_15M_MS: Final = 900_000
HOUR_MS: Final = 3_600_000
MIN_MS: Final = 60_000


def window_bounds(triggered_ms: int, window_h: int) -> tuple[int, int]:
    """窗口内可用 K 线的开盘时刻范围 `[start, end)`。

    start 是触发后第一根完整 K 线的开盘（向上取整到 15 分钟）；
    end 是最后一根「在窗口结束前收盘」的 K 线的收盘时刻（向下取整）。
    """
    start = -(-triggered_ms // KLINE_15M_MS) * KLINE_15M_MS
    end = (triggered_ms + window_h * HOUR_MS) // KLINE_15M_MS * KLINE_15M_MS
    return start, end


def is_due(triggered_ms: int, window_h: int, *, now_ms: int, settle_delay_min: int) -> bool:
    """窗口是否已到可回填的时刻。"""
    return now_ms >= triggered_ms + window_h * HOUR_MS + settle_delay_min * MIN_MS


def _give_up_deadline_ms(
    signal: StoredSignal, window_h: int, rules: SignalRules, give_up_h: float
) -> float:
    """过了这个时刻仍没回填的窗口就放弃。"""
    return (
        signal.triggered_ms
        + window_h * HOUR_MS
        + give_up_h * HOUR_MS
        + rules.settle_delay_min * MIN_MS
    )


def expired_windows(
    signal: StoredSignal, rules: SignalRules, now_ms: int, give_up_h: float
) -> tuple[int, ...]:
    """该信号未回填且已超过放弃期限的窗口，升序：页面据此写「已放弃回填」。

    不查放弃标记：早于回看期的老信号没有标记，但同样不会再有结果；补过归因的窗口有结果，也就不会
    出现在这里（过了期限还没试成的会再试，见 `plan_backfill`，补上了就从这里消失）。
    """
    return tuple(
        w
        for w in sorted(rules.windows_h)
        if signal.outcome(w) is None and now_ms > _give_up_deadline_ms(signal, w, rules, give_up_h)
    )


@dataclass(frozen=True, slots=True)
class Todo:
    """一条信号本轮要回填的窗口；一次取数覆盖其中最长的那个。"""

    signal: StoredSignal
    windows: tuple[int, ...]
    """升序，含 `overdue`。"""
    overdue: tuple[int, ...]
    """其中已过放弃期限、但还没有放弃标记的：取到了仍算不出来就放弃。"""

    @property
    def only_overdue(self) -> bool:
        return len(self.overdue) == len(self.windows)


def _todo(
    signal: StoredSignal,
    given_up: Collection[tuple[int, int]],
    rules: SignalRules,
    now_ms: int,
    give_up_h: float,
) -> Todo:
    due = tuple(
        w
        for w in sorted(rules.windows_h)
        if signal.outcome(w) is None
        and (signal.id, w) not in given_up
        and is_due(signal.triggered_ms, w, now_ms=now_ms, settle_delay_min=rules.settle_delay_min)
    )
    expired = expired_windows(signal, rules, now_ms, give_up_h)
    return Todo(signal, due, tuple(w for w in due if w in expired))


def plan_backfill(
    signals: Sequence[StoredSignal],
    given_up: Collection[tuple[int, int]],
    rules: SignalRules,
    *,
    now_ms: int,
    give_up_h: float,
) -> tuple[Todo, ...]:
    """本轮的回填清单：到期、没有结果、也没有放弃标记的窗口，先后顺序同 `signals`。

    过了期限的也要先试一次：主机睡过两天多，窗口是在没人试过的时候过期的。但只剩过期窗口的信号
    一律排到最后，只用别人剩下的名额与时间。
    """
    todos = (_todo(s, given_up, rules, now_ms, give_up_h) for s in signals)
    return tuple(sorted((t for t in todos if t.windows), key=lambda t: t.only_overdue))
