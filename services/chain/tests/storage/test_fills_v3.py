"""第 3 版迁移：内容一行不少、不满足条件就拒绝、断在哪一步都能接上、旧程序打不开。"""

from __future__ import annotations

import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from chain.domain import FillHistory, HlFill
from chain.errors import StorageError
from chain.storage import compact, fills_v3, open_store, open_store_for_reading
from chain.storage.engine import open_db
from chain.storage.migrate import MIGRATIONS, migrate
from chain.testing import NOW_MS, make_fill, synthetic_address

from .legacy import columns, make_v2, tables, url, version

CHILD = Path(__file__).with_name("upgrade_child.py")
RACER = Path(__file__).with_name("open_race.py")
MIB = 1024 * 1024


def _fills() -> list[HlFill]:
    """三个地址，行数悬殊；`tid` 与时刻的先后无关；两个地址互为对手方时 `tid` 相同。"""
    fills = [
        make_fill(
            index, 10_000 - i * 37, "buy" if i % 2 else "sell", 1 + i / 10, -i / 10,
            ts_ms=NOW_MS + (i * 7_919) % 100_000, symbol=("BTC", "ETH", "@107")[i % 3],
            closed_pnl_usd=i - 5.5, fee_usd=None if i % 11 == 0 else i / 100, crossed=i % 3 == 0,
        )
        for index, count in ((1, 40), (2, 1), (3, 23))
        for i in range(count)
    ]  # fmt: skip
    liquidated = make_fill(3, 2**60 + 7, "sell", 2.0, 2.0, liq_user=synthetic_address(3),
                           liq_method="market")  # fmt: skip
    return [*fills, liquidated]


FILLS = _fills()


@pytest.fixture
def old(tmp_path: Path) -> Path:
    path = tmp_path / "chain.db"
    make_v2(path, FILLS)
    return path


def _assert_complete(path: Path, fills: Sequence[HlFill] = tuple(FILLS)) -> None:
    store = open_store(url(path))
    try:
        for index in (1, 2, 3):
            address = synthetic_address(index)
            want = sorted(
                (f for f in fills if f.address == address), key=lambda f: (f.ts_ms, f.tid)
            )
            assert store.fill_history(address, 0, 2**62) == FillHistory(None, (), tuple(want))
        assert store.get_meta("storage.reclaim_due") is None
    finally:
        store.close()
    assert version(path) == fills_v3.VERSION
    assert "hl_fills_v2" not in tables(path)
    assert not columns(path, "hl_fills") & {"address", "hash"}
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert raw.execute("SELECT count(*) FROM hl_fills").fetchone() == (len(fills),)


# ---------------------------------------------------------------- 内容


@pytest.mark.parametrize("batch_rows", [1, 7, 20_000])
def test_every_row_survives(old: Path, monkeypatch: pytest.MonkeyPatch, batch_rows: int) -> None:
    monkeypatch.setattr(fills_v3, "_BATCH_ROWS", batch_rows)
    db = open_db(url(old))
    assert migrate(db) == 2
    assert migrate(db) == fills_v3.VERSION
    db.dispose()
    _assert_complete(old)


def test_other_tables_are_untouched(old: Path) -> None:
    def dump() -> dict[str, list[Any]]:
        with closing(sqlite3.connect(old)) as raw:
            names = tables(old) - {"hl_fills", "hl_fill_addresses", "hl_fill_hours"}
            return {name: raw.execute(f"SELECT * FROM {name}").fetchall() for name in names}  # noqa: S608

    with closing(sqlite3.connect(old)) as raw, raw:
        raw.execute("INSERT INTO calc_states VALUES ('k', 'v1', 5, ?, 6)", ("旧格式" * 5_000,))
        raw.execute("INSERT INTO kv_meta VALUES ('etag', 'x')")
        raw.execute("INSERT INTO chain_metric_points VALUES ('hl.net', 'BTC', 1, 2.5, 'v1')")
    before = dump()
    open_store(url(old)).close()
    assert dump() == before


def test_a_database_without_fills_is_upgraded_without_any_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "chain.db"
    make_v2(path, [])
    monkeypatch.setattr(compact, "free_disk_bytes", lambda _path: 0)
    with closing(sqlite3.connect(path)) as other:
        other.execute("SELECT * FROM kv_meta").fetchall()  # 有人开着也不要紧：没有数据要搬
        open_store(url(path)).close()
    _assert_complete(path, [])


# ---------------------------------------------------------------- 不满足条件


def _need_bytes(path: Path) -> int:
    db = open_db(url(path))
    used, _ = db.read("space", compact.used_bytes)
    db.dispose()
    return (used - len(FILLS) * fills_v3._SAVED_PER_ROW) * 2 + 256 * MIB


def _disk(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free))


def test_too_little_disk_is_refused_with_the_shortfall(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    need = _need_bytes(old)
    before = old.read_bytes()
    _disk(monkeypatch, need - 5 * MIB)
    with pytest.raises(StorageError, match=r"还差 5 MiB.*库没有改动"):
        open_store(url(old))
    assert (version(old), old.read_bytes()) == (2, before)
    _disk(monkeypatch, need)  # 刚好够
    _assert_complete(old)


def test_disk_is_only_checked_before_starting(old: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已经升过级的库，磁盘再紧也要能打开。"""
    open_store(url(old)).close()
    _disk(monkeypatch, 0)
    _assert_complete(old)


def test_another_connection_blocks_the_upgrade(old: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """旧版服务还开着库（哪怕空闲）：改了表它就会写失败，所以要求先停掉。"""
    monkeypatch.setattr(fills_v3, "_ALONE_TIMEOUT_S", 0.3)
    with closing(sqlite3.connect(old)) as service:
        service.execute("SELECT count(*) FROM hl_fills").fetchone()
        with pytest.raises(StorageError, match=r"先停掉它.*库没有改动"):
            open_store(url(old))
        service.execute("DELETE FROM kv_meta")  # 旧服务不受影响
        service.commit()
        assert version(old) == 2
    _assert_complete(old)


def test_the_upgrade_waits_for_a_short_lived_connection(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """别的服务只读地看一眼就关：等它关掉就继续。"""
    reader = sqlite3.connect(old)
    reader.execute("SELECT count(*) FROM hl_fills").fetchone()
    monkeypatch.setattr(time, "sleep", lambda _s: reader.close())
    _assert_complete(old)


def test_a_broken_file_is_not_mistaken_for_a_busy_one(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: Path) -> Any:
        raise sqlite3.DatabaseError("disk image is malformed")

    monkeypatch.setattr(compact, "exclusive", broken)
    with pytest.raises(StorageError, match="无法独占打开"):
        open_store(url(old))
    assert version(old) == 2


# ---------------------------------------------------------------- 被杀掉


def _upgrade_until_killed(path: Path, point: str) -> None:
    command = [sys.executable, str(CHILD), str(path), point]
    killed = subprocess.run(command, check=False, timeout=60)  # noqa: S603 - 参数都是本文件的常量
    assert killed.returncode == -signal.SIGKILL, f"没有死在 {point}"


@pytest.mark.parametrize(
    ("point", "left_version"),
    [
        ("start_uncommitted", 2), ("nothing_moved", 3), ("batch_uncommitted", 3),
        ("between_batches", 3), ("before_vacuum", 3), ("vacuum_halfway", 3), ("vacuum_done", 3),
    ],
)  # fmt: skip
def test_a_killed_upgrade_continues_where_it_stopped(
    old: Path, monkeypatch: pytest.MonkeyPatch, point: str, left_version: int
) -> None:
    _upgrade_until_killed(old, point)
    assert version(old) == left_version
    if left_version == fills_v3.VERSION:
        db = open_db(url(old))
        with pytest.raises(StorageError, match="拒绝降级"):  # 第 2 版的程序
            migrate(db, MIGRATIONS[:2])
        db.dispose()
    with closing(sqlite3.connect(old)) as raw:
        rows = sum(
            raw.execute(f"SELECT count(*) FROM {name}").fetchone()[0]  # noqa: S608
            for name in tables(old) & {"hl_fills", "hl_fills_v2"}
        )
    assert rows == len(FILLS), "任何时刻两张表加起来都是全部的行"
    monkeypatch.setattr(compact, "_WORTH_BYTES", 0)
    _assert_complete(old)


def test_a_reader_finishes_the_move_but_leaves_the_file_size_alone(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只查不写的命令也要看到完整的数据；收回空间留给服务。"""
    monkeypatch.setattr(compact, "_WORTH_BYTES", 0)
    _upgrade_until_killed(old, "between_batches")
    size = old.stat().st_size
    store = open_store_for_reading(url(old))
    assert sum(len(store.fills(synthetic_address(i), 0, 2**62)) for i in (1, 2, 3)) == len(FILLS)
    assert store.get_meta("storage.reclaim_due") == "1"
    store.close()
    assert old.stat().st_size >= size
    _assert_complete(old)


# ---------------------------------------------------------------- 几个进程同时升级


def test_racing_processes_upgrade_once(old: Path) -> None:
    racers = [
        subprocess.Popen(  # noqa: S603 - 参数都是本文件的常量
            [sys.executable, RACER, str(index)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        for index in range(4)
    ]  # fmt: skip

    def tell(action: Callable[[subprocess.Popen[str]], object]) -> list[object]:
        return [action(racer) for racer in racers]

    def go(racer: subprocess.Popen[str]) -> None:
        assert racer.stdin is not None
        racer.stdin.write(f"{old}\n")
        racer.stdin.flush()

    def line(racer: subprocess.Popen[str]) -> str:
        assert racer.stdout is not None
        return racer.stdout.readline().strip()

    try:
        assert tell(line) == ["ready"] * 4
        tell(go)
        assert tell(line) == ["ok"] * 4
    finally:
        for racer in racers:
            racer.communicate(timeout=30)
    _assert_complete(old)
