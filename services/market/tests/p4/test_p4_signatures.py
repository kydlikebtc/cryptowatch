"""P4 接线的签名锁：后面的模块按这些签名填任务，谁也不许单方面改。

失败说明有人改了签名、字段、任务顺序或表结构：改回去；确实必须改时，在交付报告的 deviations 里
写明原因，由集成方统一更新 `p4_signatures.lock.json`（办法见 `p4_lock`）。
"""

from __future__ import annotations

import json

import pytest

from .p4_lock import LOCK_PATH, snapshot

LOCK = json.loads(LOCK_PATH.read_text(encoding="utf-8")) if LOCK_PATH.exists() else {}


def test_the_lock_covers_everything() -> None:
    assert sorted(LOCK) == sorted(snapshot())


@pytest.mark.parametrize("section", sorted(snapshot()))
def test_section_matches_the_lock(section: str) -> None:
    assert snapshot()[section] == LOCK[section]
