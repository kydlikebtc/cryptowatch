"""行情侧最近一轮的上下文句：形状与行情服务写入的一致；没有、读不到、坏了都当没有。"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from chain.marketdb import ContextNote, ContextReader, open_market_reader
from chain.marketdb.schema import CONTEXT_KEY
from chain.testing import FakeMarketReader, ManualClock

from .market_files import KV_DDL, bar, make_market_db, url_of

T0 = 1_797_984_000_000
LINE = "4H 箱体内，位于价值区上沿附近"


def reader_of(path: Path) -> ContextReader:
    reader = open_market_reader(url_of(path), ManualClock(T0))
    assert isinstance(reader, ContextReader)
    return reader


def with_value(path: Path, value: str | None) -> ContextReader:
    """有 `p4_kv` 表的行情库；`value` 为 None 时表里没有这个键。"""
    make_market_db(path, version=4, bars=[bar(T0)])
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(KV_DDL)
        raw.execute("INSERT INTO p4_kv VALUES ('calendar.last', 'x', 1)")
        if value is not None:
            raw.execute("INSERT INTO p4_kv VALUES ('sentinel.context', ?, 1)", (value,))
        raw.commit()
    return reader_of(path)


def test_the_agreed_shape_is_read(tmp_path: Path) -> None:
    """与行情侧约定的键与形状：`{"ts_ms": 毫秒整数, "line": 字符串或 null}`。"""
    assert CONTEXT_KEY == "sentinel.context"
    value = json.dumps({"ts_ms": T0, "line": LINE}, ensure_ascii=False)
    assert with_value(tmp_path / "m.db", value).sentinel_context() == ContextNote(T0, LINE)


def test_a_round_without_a_line_is_not_the_same_as_no_round(tmp_path: Path) -> None:
    value = json.dumps({"ts_ms": T0, "line": None})
    assert with_value(tmp_path / "m.db", value).sentinel_context() == ContextNote(T0, None)


def test_a_newer_field_does_not_break_the_reader(tmp_path: Path) -> None:
    value = json.dumps({"ts_ms": T0, "line": LINE, "extra": 1})
    assert with_value(tmp_path / "m.db", value).sentinel_context() == ContextNote(T0, LINE)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "{",
        "null",
        "[]",
        '"4H"',
        "{}",
        '{"line": "x"}',
        '{"ts_ms": 1}',
        '{"ts_ms": "1", "line": "x"}',
        '{"ts_ms": 1.5, "line": "x"}',
        '{"ts_ms": true, "line": "x"}',
        '{"ts_ms": -1, "line": "x"}',
        '{"ts_ms": 1, "line": 3}',
    ],
)
def test_a_broken_value_counts_as_none(
    tmp_path: Path, value: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    reader = with_value(tmp_path / "m.db", value)
    assert [reader.sentinel_context() for _ in range(3)] == [None, None, None]
    assert caplog.messages.count("market_context_malformed") == 1  # 每轮都读，不能每轮刷一条


def test_a_missing_key_counts_as_none(tmp_path: Path) -> None:
    assert with_value(tmp_path / "m.db", None).sentinel_context() is None


def test_an_older_database_without_the_table_counts_as_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """旧版行情库没有这张表：其他读法照常可用，也不能每次都打一条带堆栈的错误。"""
    caplog.set_level(logging.INFO)
    reader = open_market_reader(
        url_of(make_market_db(tmp_path / "m.db", bars=[bar(T0)])), ManualClock(T0)
    )
    assert isinstance(reader, ContextReader)
    assert [reader.sentinel_context() for _ in range(3)] == [None, None, None]
    assert reader.latest_bar_ms("binance", "perp", "BTC") == T0
    assert caplog.messages.count("market_context_unreadable") == 1
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_missing_database_counts_as_none(tmp_path: Path) -> None:
    assert reader_of(tmp_path / "nothing.db").sentinel_context() is None


def test_an_unconfigured_database_counts_as_none() -> None:
    reader = open_market_reader(None, ManualClock(T0))
    assert isinstance(reader, ContextReader)
    assert reader.sentinel_context() is None


def test_a_closed_reader_counts_as_none(tmp_path: Path) -> None:
    reader: Any = with_value(tmp_path / "m.db", json.dumps({"ts_ms": T0, "line": LINE}))
    reader.close()
    assert reader.sentinel_context() is None


def test_a_locked_database_counts_as_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """上下文是附带的一句话：读库出错不许让这一轮的哨兵跟着失败。"""
    reader = with_value(tmp_path / "m.db", json.dumps({"ts_ms": T0, "line": LINE}))

    def locked(*_args: object) -> object:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("chain.marketdb.reader.open_readonly", locked)
    assert reader.sentinel_context() is None


def test_the_fake_reader_follows_the_same_protocol() -> None:
    fake = FakeMarketReader(ManualClock(T0), context=ContextNote(T0, LINE))
    assert isinstance(fake, ContextReader)
    assert fake.sentinel_context() == ContextNote(T0, LINE)
    fake.available = False
    assert fake.sentinel_context() is None
