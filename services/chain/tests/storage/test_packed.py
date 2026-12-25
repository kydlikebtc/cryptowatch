"""压缩存储的大段文本：来回一致、旧的原文照读、坏了要说得清。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from chain.domain import CalcStateRecord
from chain.errors import StorageError
from chain.ports import ChainStore
from chain.storage.repo import ChainRepo

BIG = json.dumps({f"0x{i:040x}": [i, i / 7] for i in range(800)}, ensure_ascii=False)


def _record(payload: str) -> CalcStateRecord:
    return CalcStateRecord("hl.moves", "v1", 5, payload, 6)


@pytest.mark.parametrize("payload", ["", "{}", "a" * 4_095, "a" * 4_096, "中文状态" * 2_000, BIG])
def test_round_trip(store: ChainStore, payload: str) -> None:
    store.save_calc_state(_record(payload))
    assert store.load_calc_state("hl.moves") == _record(payload)


def _raw(path: Path, sql: str, *args: object) -> Any:
    with closing(sqlite3.connect(path)) as raw, raw:
        return raw.execute(sql, args).fetchone()


def test_only_long_text_is_packed(repo: ChainRepo, tmp_path: Path) -> None:
    sql = "SELECT typeof(payload), length(payload) FROM calc_states"
    repo.save_calc_state(_record("a" * 4_095))
    assert _raw(tmp_path / "chain.db", sql) == ("text", 4_095)
    repo.save_calc_state(_record(BIG))
    kind, size = _raw(tmp_path / "chain.db", sql)
    assert kind == "blob"
    assert size < len(BIG) / 2


def test_text_written_before_the_upgrade_is_still_readable(repo: ChainRepo, tmp_path: Path) -> None:
    insert = "INSERT INTO calc_states VALUES ('hl.moves', 'v1', 5, ?, 6)"
    _raw(tmp_path / "chain.db", insert, BIG)
    assert repo.load_calc_state("hl.moves") == _record(BIG)


@pytest.mark.parametrize("cut", [3, 200])
def test_damaged_text_is_reported(repo: ChainRepo, tmp_path: Path, cut: int) -> None:
    repo.save_calc_state(_record(BIG))
    _raw(tmp_path / "chain.db", "UPDATE calc_states SET payload = substr(payload, 1, ?)", cut)
    with pytest.raises(StorageError, match="已损坏"):
        repo.load_calc_state("hl.moves")
