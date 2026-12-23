"""疑似拐点的真值来源：P2 小级（4H）ZigZag 已确认的拐点，外加一份自己的档案。

P2 的状态只留最近 30 枚，而统计要回看一年，所以每次把新确认的并进 `p4_kv` 里的档案。P2 从零重建后
给出的拐点以它最新的输出为准。档案与 P2 的输出接不上（停机太久，中间的已被挤掉）时，从 P2 现有的
第一枚重新起算：缺了一段真值还硬判，会把真拐点误记成「未命中」。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Final

from common.logging import get_logger
from market.calc.state_codec import load_state, state_key
from market.calc.states import NO_CURSOR, ZigzagState
from market.p4.storage import P4Store
from market.ports import Store
from quant.pivots.truth import ConfirmedPivot
from quant.series import OFFICIAL_STEP_MS

__all__ = ["PIVOTS_KEY", "Truth", "read_truth"]

_log = get_logger(__name__)

PIVOTS_KEY: Final = "suspect.pivots"
_LEVEL: Final = "small"


@dataclass(frozen=True, slots=True)
class Truth:
    """截至某一刻的已确认拐点。

    Attributes:
        from_ms: 从这根 4H 条（开盘时刻）起真值是连续、完整的；更早的条不判定。
        known_ms: P2 已处理到的最后一根 4H 条的收盘时刻；这之后有没有拐点还不知道。
        pivots: 已确认拐点，按 `confirmed_ms` 升序。
    """

    from_ms: int
    known_ms: int
    pivots: tuple[ConfirmedPivot, ...]


def _zigzag(market: Store) -> ZigzagState | None:
    record = market.load_calc_state(state_key(ZigzagState, _LEVEL))
    if record is None:
        return None
    try:
        return load_state(ZigzagState, record.payload)
    except ValueError as exc:  # P2 自己会清空并重建；这里等下一轮
        _log.warning("suspect_zigzag_unreadable", error=str(exc))
        return None


def _archive(store: P4Store) -> tuple[int, tuple[ConfirmedPivot, ...]] | None:
    raw = store.kv_get(PIVOTS_KEY)
    if raw is None:
        return None
    try:
        data: Any = json.loads(raw)
        return int(data["from_ms"]), tuple(ConfirmedPivot(**item) for item in data["pivots"])
    except (ValueError, KeyError, TypeError) as exc:
        _log.warning("suspect_archive_unreadable", error=str(exc))
        return None


def _merged(
    archived: tuple[int, tuple[ConfirmedPivot, ...]] | None, latest: tuple[ConfirmedPivot, ...]
) -> tuple[int, tuple[ConfirmedPivot, ...]]:
    """档案里早于 P2 最新输出的部分 + P2 的最新输出；接不上时丢掉档案。"""
    fresh = (latest[0].extreme_ms, latest)
    if archived is None or not archived[1]:
        return fresh
    from_ms, old = archived
    if old[-1].confirmed_ms < latest[0].confirmed_ms:
        _log.warning("suspect_truth_gap", archived_to_ms=old[-1].confirmed_ms,
                     latest_from_ms=latest[0].confirmed_ms, dropped=len(old))  # fmt: skip
        return fresh
    kept = tuple(p for p in old if p.confirmed_ms < latest[0].confirmed_ms)
    return min(from_ms, latest[0].extreme_ms), (*kept, *latest)


def read_truth(market: Store, store: P4Store, now_ms: int, keep_ms: int) -> Truth | None:
    """读 P2 的状态、并进档案；档案有变化才写库。

    Args:
        keep_ms: 档案保留多久以前确认的拐点。

    Returns:
        真值；P2 还没算出小级拐点为 None。
    """
    state = _zigzag(market)
    if state is None or state.cursor_ms == NO_CURSOR or not state.confirmed:
        return None
    latest = tuple(
        ConfirmedPivot(p.kind, p.price, p.extreme_ms, p.confirmed_ms) for p in state.confirmed
    )
    archived, known_ms = _archive(store), state.cursor_ms + OFFICIAL_STEP_MS
    from_ms, pivots = _merged(archived, latest)
    kept = tuple(p for p in pivots if p.confirmed_ms > known_ms - keep_ms)
    if len(kept) < len(pivots):
        from_ms = max(from_ms, kept[0].extreme_ms if kept else known_ms)
    if archived != (from_ms, kept):
        payload = {"from_ms": from_ms, "pivots": [asdict(p) for p in kept]}
        store.kv_set(PIVOTS_KEY, json.dumps(payload, allow_nan=False), now_ms)
        _log.info("suspect_truth_updated", from_ms=from_ms, known_ms=known_ms, pivots=len(kept),
                  latest_confirmed_ms=pivots[-1].confirmed_ms)  # fmt: skip
    return Truth(from_ms, known_ms, kept)
