"""每周一 00:00 UTC 的重估：各模型重选阈值、组合库重算（规格 6.3 / 6.4）。

停机错过的周按顺序逐周补：每一周只用那一刻已决的行，与当时就跑的结果相同。首次启动只估最近的
一个周一，不往前倒着补：历史上的那些周都是「现在回头看」的，不拿它们的防抖结果冒充线上记录。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from common.logging import get_logger
from market.p4.storage import P4Store
from market.p4.suspect_book import Book
from market.p4.suspect_state import KINDS, Pick, SuspectState, replaced
from quant.pivots.combos import combos_of, reestimate
from quant.pivots.conditions import ConditionId
from quant.pivots.models import ComboRules, select_threshold
from quant.series import DAY_MS, TF_MS, bucket_open

__all__ = ["WEEK_MS", "catch_up", "combo_rules_at"]

_log = get_logger(__name__)

WEEK_MS: Final = TF_MS["1w"]


def _first_seen(book: Book, condition: ConditionId) -> int | None:
    """某个条件第一次有数据的那根条。"""
    seen = (
        row.bar_ms
        for row in book.rows
        if any(c.id == condition and c.hit is not None for c in row.conditions)
    )
    return min(seen, default=None)


def combo_rules_at(book: Book, week_ms: int) -> tuple[ComboRules, int]:
    """那一周参与组合的条件：延迟加入的条件**各自**看累积天数，没满的先去掉。

    Returns:
        （只留下已满条件的规则, 传给 `combos_of` 的天数）。
    """
    rules = book.rules.combos
    seen = {cid: _first_seen(book, cid) for cid in rules.delayed_conditions}
    ready: Mapping[ConditionId, int] = {
        cid: need
        for cid, need in rules.delayed_conditions.items()
        if (first := seen[cid]) is not None and week_ms - first >= need * DAY_MS
    }
    kept = rules.model_copy(update={"delayed_conditions": dict(ready)})
    return kept, max(ready.values(), default=0)


def _estimate(store: P4Store, book: Book, state: SuspectState, week_ms: int) -> SuspectState:
    """估一周：组合库落库，阈值写进进度。"""
    rules, days = combo_rules_at(book, week_ms)
    combos = combos_of(rules, days)
    before = () if state.week_ms is None else store.combo_stats(state.week_ms)
    rates = {kind: book.rates(kind, week_ms).rows for kind in KINDS}
    stats = reestimate(book.rows, before, week_ms, rates, combos, rules)
    picks: list[Pick] = []
    for kind in KINDS:
        for model in book.rules.models:
            pick = select_threshold(model, book.rows, kind, week_ms, book.rules)
            picks.append(Pick(kind=kind, model_id=pick.model_id, threshold=pick.threshold,
                              fixed_ms=pick.fixed_ms))  # fmt: skip
    store.upsert_combo_stats(stats)
    chosen = replaced(state.picks, picks)
    _log.info(
        "suspect_week_estimated",
        week_ms=week_ms,
        combos=len(stats),
        active=sum(1 for s in stats if s.active),
        qualified=sum(1 for s in stats if s.qualified),
        thresholds={f"{p.kind}:{p.model_id}": p.threshold for p in chosen},
    )
    return state.model_copy(update={"week_ms": week_ms, "picks": chosen})


def catch_up(store: P4Store, book: Book, state: SuspectState, *, caught_up: bool) -> SuspectState:
    """把到期的周都估完，返回新进度。

    Args:
        caught_up: 历史 4H 条是否已补算完。首次重估要等它，否则用的是半截样本。
    """
    last_ms = bucket_open(book.as_of_ms, "1w")
    if state.week_ms is not None:
        weeks = range(state.week_ms + WEEK_MS, last_ms + 1, WEEK_MS)
    else:
        ready = caught_up and last_ms > max(book.truth.from_ms, state.rows_from_ms)
        weeks = range(last_ms, last_ms + 1) if ready else range(0)
    for week_ms in weeks:
        state = _estimate(store, book, state, week_ms)
    return state
