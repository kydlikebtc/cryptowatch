"""疑似拐点任务的进度：处理到哪根 4H 条、重估到哪一周、各模型当前的阈值。存 `p4_kv`。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from pydantic import BaseModel, ConfigDict, ValidationError

from common.logging import get_logger
from market.p4.storage import P4Store
from market.p4.suspect_truth import Truth
from quant.pivots.models import ModelId, ModelRule, PivotRules, ThresholdPick
from quant.pivots.truth import PivotKind
from quant.series import bucket_open

__all__ = ["KINDS", "STATE_KEY", "Pick", "SuspectState", "load_state", "save_state"]

_log = get_logger(__name__)

STATE_KEY: Final = "suspect.state"
KINDS: Final[tuple[PivotKind, ...]] = ("high", "low")


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Pick(_Model):
    """某个方向上某个模型的阈值；`fixed_ms` 之后收盘的行才算样本外。"""

    kind: PivotKind
    model_id: ModelId
    threshold: int
    fixed_ms: int

    def as_quant(self) -> ThresholdPick:
        """换成 `quant.pivots.models` 的类型。"""
        return ThresholdPick(self.model_id, self.threshold, self.fixed_ms)


class SuspectState(_Model):
    """任务进度。

    Attributes:
        rule_version: 样本行所用的规则版本；变了就另起一段，不同版本的行不混在一起统计。
        rows_from_ms: 只统计这根条（开盘时刻）及以后的样本行。
        cursor_ms: 已处理的最后一根 4H 条的收盘时刻。
        gate_known: 那根条的门槛 X1 是否判得出来（K 线有缺口时判不了）。
        week_ms: 最近一次重估的周；从未重估为 None。
        picks: 各方向、各模型的阈值，固定 2 × 4 份。
    """

    rule_version: str
    rows_from_ms: int
    cursor_ms: int
    gate_known: bool = True
    week_ms: int | None = None
    picks: tuple[Pick, ...]

    def pick(self, kind: PivotKind, model: ModelRule) -> Pick:
        """某个方向、某个模型的阈值；没有记录时是默认阈值，且一律算样本内。"""
        found = (p for p in self.picks if p.kind == kind and p.model_id == model.id)
        return next(found, _default(kind, model, self.cursor_ms))


def _default(kind: PivotKind, model: ModelRule, fixed_ms: int) -> Pick:
    return Pick(kind=kind, model_id=model.id, threshold=model.threshold, fixed_ms=fixed_ms)


def _picks(rules: PivotRules, fixed_ms: int) -> tuple[Pick, ...]:
    return tuple(_default(kind, model, fixed_ms) for kind in KINDS for model in rules.models)


def _imported_week(store: P4Store, until_ms: int) -> int | None:
    """库里已有的重估结果（研究库导入的初始组合库）停在哪一周。"""
    week_ms = store.latest_combo_week(until_ms)
    if week_ms is None or bucket_open(week_ms, "1w") == week_ms:
        return week_ms
    _log.warning("suspect_combo_week_misaligned", week_ms=week_ms)
    return None


def _first(store: P4Store, rules: PivotRules, truth: Truth) -> SuspectState:
    """首次启动：从真值的起点补算。此前的历史都看得到，所以阈值从现在起才算样本外。"""
    state = SuspectState(
        rule_version=rules.rule_version,
        rows_from_ms=0,
        cursor_ms=truth.from_ms,
        week_ms=_imported_week(store, truth.known_ms),
        picks=_picks(rules, truth.known_ms),
    )
    _log.info("suspect_started", cursor_ms=state.cursor_ms, known_ms=truth.known_ms,
              imported_week_ms=state.week_ms, rule_version=state.rule_version)  # fmt: skip
    return state


def load_state(store: P4Store, rules: PivotRules, truth: Truth) -> SuspectState:
    """恢复进度；没有或读不懂就从头开始，规则版本变了就从现在另起一段。"""
    raw = store.kv_get(STATE_KEY)
    if raw is None:
        return _first(store, rules, truth)
    try:
        state = SuspectState.model_validate_json(raw)
    except ValidationError as exc:
        _log.warning("suspect_state_unreadable", error=str(exc)[:200])
        return _first(store, rules, truth)
    if state.rule_version == rules.rule_version:
        _log.info("suspect_state_loaded", cursor_ms=state.cursor_ms, week_ms=state.week_ms,
                  rule_version=state.rule_version)  # fmt: skip
        return state
    _log.warning("suspect_rules_changed", was=state.rule_version, now=rules.rule_version,
                 rows_from_ms=state.cursor_ms)  # fmt: skip
    return SuspectState(
        rule_version=rules.rule_version,
        rows_from_ms=state.cursor_ms,
        cursor_ms=state.cursor_ms,
        picks=_picks(rules, state.cursor_ms),
    )


def save_state(store: P4Store, state: SuspectState, now_ms: int) -> None:
    """落库。先写样本行与重估结果、最后写它：中途崩溃时重做一遍，结果相同。"""
    store.kv_set(STATE_KEY, state.model_dump_json(), now_ms)


def replaced(picks: Sequence[Pick], new: Sequence[Pick]) -> tuple[Pick, ...]:
    """换上新选的阈值。**阈值没变的保留原来的选定时刻**：样本外的行从最初选定时算起，
    否则每周都清零，永远攒不够 30 行。"""
    before = {(p.kind, p.model_id): p for p in picks}

    def keep(pick: Pick) -> Pick:
        old = before.get((pick.kind, pick.model_id))
        return old if old is not None and old.threshold == pick.threshold else pick

    return tuple(keep(pick) for pick in new)
