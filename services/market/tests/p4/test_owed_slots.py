"""欠账本身：先落库再改内存，还没到的格不算在等。"""

from __future__ import annotations

import pytest

from market.p4.owed_slots import OwedSlots, owed_slots
from market.p4.storage import P4Store

from .helpers import HOUR, T0

FOUR = T0 + 4 * HOUR


def test_a_failed_write_leaves_the_ledger_as_it_was(
    store: P4Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库没写进去就当没记过、没还过：下一轮再来一遍，两边不会各说各的。"""
    owed = OwedSlots(patience=3)
    owed.add(store, T0, T0)

    def fail(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(P4Store, "kv_set", fail)
        with pytest.raises(OSError, match="disk full"):
            owed.add(store, FOUR, FOUR)
        with pytest.raises(OSError, match="disk full"):
            owed.pay(store, T0, FOUR)
    assert owed.slots(FOUR) == owed_slots(store) == (T0,)


def test_a_slot_that_has_not_come_yet_is_not_waiting(store: P4Store) -> None:
    owed = OwedSlots(patience=2)
    for slot_ms in (FOUR, T0):
        owed.add(store, slot_ms, T0)
    for _ in range(3):
        owed.tick(T0)
    assert owed.slots(T0) == (T0,)
    assert (owed.rounds(T0), owed.rounds(FOUR)) == (3, 0)
    assert (owed.overdue(T0, T0), owed.overdue(FOUR, FOUR)) == (True, False)
    assert owed.slots(FOUR) == (T0, FOUR)
