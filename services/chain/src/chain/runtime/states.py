"""计算器状态的读写（表 `calc_states`）：规则版本不符或读不懂的一律丢弃，由调用方从零重建。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, Protocol

from chain.calc.state_codec import dump_state, load_state
from chain.domain import CalcStateRecord, CexVenue
from chain.ports import OpsStore
from chain.runtime.receipts import Receipt
from common.logging import get_logger

__all__ = [
    "KEY_CALIBRATION",
    "KEY_CALIBRATION_ATTEMPT",
    "KEY_COUNTERS",
    "KEY_HL_FLAGS",
    "KEY_HL_GROUPS",
    "KEY_LIQ_EST",
    "KEY_MOVES",
    "KEY_PREV_ROUND",
    "Held",
    "batch_key",
    "inputs_key",
    "load_held",
    "load_or_none",
    "save",
    "save_held",
]

_log = get_logger(__name__)

KEY_MOVES: Final = "hl.moves"
KEY_HL_FLAGS: Final = "hl.flags"
KEY_HL_GROUPS: Final = "hl.groups"
KEY_LIQ_EST: Final = "liq_est"
KEY_CALIBRATION: Final = "liq_est.calibration"
KEY_CALIBRATION_ATTEMPT: Final = "liq_est.progress"
KEY_COUNTERS: Final = "sentinel.counters"
KEY_PREV_ROUND: Final = "sentinel.prev"


def batch_key(venue: CexVenue) -> str:
    """一所批次状态机的键。"""
    return f"cex.batches:{venue}"


def inputs_key(key: str) -> str:
    """某个状态的输入回执的键。"""
    return f"{key}.inputs"


class _Stepped(Protocol):
    """有游标的状态机状态。"""

    @property
    def cursor_ms(self) -> int: ...


@dataclass(frozen=True, slots=True)
class Held[StateT: _Stepped]:
    """一份状态机状态，与它走过的历史当时缺了什么（两者的游标必须一致）。"""

    state: StateT
    receipt: Receipt = field(default_factory=Receipt)


def load_or_none[T](
    store: OpsStore, key: str, state_type: type[T], rule_version: str | None
) -> T | None:
    """读回一个状态；没有、版本不符、或内容与当前代码对不上都返回 None。

    Args:
        rule_version: 期望的规则版本；None 表示不检查（校准结果要保留旧版本，由计算器标成 stale）。

    Raises:
        chain.errors.StorageError: 读库失败（与「没有」不同：不能据此重建）。
    """
    record = store.load_calc_state(key)
    if record is None:
        return None
    if rule_version is not None and record.rule_version != rule_version:
        _log.warning(
            "calc_state_discarded", key=key, reason="rule_version", saved=record.rule_version,
            current=rule_version, cursor_ms=record.cursor_ms,
        )  # fmt: skip
        return None
    try:
        return load_state(state_type, record.payload)
    except ValueError as exc:
        _log.error("calc_state_discarded", key=key, reason="payload", detail=str(exc)[:200])
        return None


def save(
    store: OpsStore, key: str, state: object, *, rule_version: str, cursor_ms: int, now_ms: int
) -> None:
    """写入一个状态。

    Raises:
        ValueError: 状态含不能序列化的字段。
        chain.errors.StorageError: 写库失败。
    """
    store.save_calc_state(
        CalcStateRecord(key, rule_version, cursor_ms, dump_state(state), saved_ms=now_ms)
    )


def load_held[StateT: _Stepped](
    store: OpsStore, key: str, state_type: type[StateT], rule_version: str
) -> Held[StateT] | None:
    """读回状态与它的输入回执；回执缺失或游标对不上时整份丢弃，由调用方重建。

    Raises:
        chain.errors.StorageError: 读库失败。
    """
    state = load_or_none(store, key, state_type, rule_version)
    if state is None:
        return None
    receipt = load_or_none(store, inputs_key(key), Receipt, rule_version)
    if receipt is None or receipt.cursor_ms != state.cursor_ms:
        _log.warning(
            "calc_state_discarded", key=key, reason="receipt", cursor_ms=state.cursor_ms,
            receipt_cursor_ms=None if receipt is None else receipt.cursor_ms,
        )  # fmt: skip
        return None
    return Held(state, receipt)


def save_held[StateT: _Stepped](
    store: OpsStore, key: str, held: Held[StateT], *, rule_version: str, now_ms: int
) -> None:
    """写入状态与回执；两次写入之间崩溃的话，下次启动会因为游标对不上而重建。

    Raises:
        ValueError: 状态含不能序列化的字段。
        chain.errors.StorageError: 写库失败。
    """
    for name, value in ((inputs_key(key), held.receipt), (key, held.state)):
        save(
            store, name, value, rule_version=rule_version, cursor_ms=held.state.cursor_ms,
            now_ms=now_ms,
        )  # fmt: skip
