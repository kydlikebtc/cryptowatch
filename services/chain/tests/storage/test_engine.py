"""引擎与事务：WAL、错误转换、失败回滚、读写并发、跨进程写锁。"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest

from chain import domain as d
from chain.errors import StorageError
from chain.storage import open_store
from chain.storage.repo import ChainRepo
from chain.testing import NOW_MS, make_address_row, make_oi_points

T0 = NOW_MS


def test_file_database_uses_wal_and_close_is_repeatable(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    store = open_store(f"sqlite:///{path}")
    store.set_meta("k", "v")
    with closing(sqlite3.connect(path)) as raw, raw:
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    store.close()
    store.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
def test_a_closed_database_can_be_read_from_a_read_only_folder(tmp_path: Path) -> None:
    """行情服务经只读挂载读 chain.db：链上服务停着时也得打得开，而且读到停下前的全部数据。"""
    folder = tmp_path / "data"
    path = folder / "chain.db"
    store = open_store(f"sqlite:///{path}")
    store.set_meta("k", "停下前写的")
    store.close()
    for item in folder.iterdir():
        item.chmod(0o444)
    folder.chmod(0o555)
    try:
        uri = f"file:{path}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as raw:
            raw.execute("PRAGMA query_only = ON").close()
            rows = raw.execute("SELECT value FROM kv_meta WHERE key = 'k'").fetchall()
            assert rows == [("停下前写的",)]
    finally:
        folder.chmod(0o755)


def test_opening_folds_the_wal_a_killed_process_left_behind(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    open_store(f"sqlite:///{path}").close()
    wal = path.with_name("chain.db-wal")
    code = (
        "import os, sys\nfrom chain.storage import open_store\n"
        "store = open_store('sqlite:///' + sys.argv[1])\n"
        "store.set_meta('k', 'v')\nos._exit(70)\n"
    )
    killed = subprocess.run([sys.executable, "-c", code, str(path)], check=False)  # noqa: S603
    assert killed.returncode == 70
    assert wal.stat().st_size > 0
    store = open_store(f"sqlite:///{path}")
    assert wal.stat().st_size == 0
    assert store.get_meta("k") == "v"
    store.close()


@pytest.mark.parametrize("url", ["not a url", "postgresql://db/chain", "sqlite:///{file}/x/c.db"])
def test_unusable_urls_raise_storage_error(url: str, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(StorageError):
        open_store(url.replace("{file}", str(blocker)))


def test_unwritable_directory_raises_storage_error(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o555)
    try:
        with pytest.raises(StorageError, match="打不开"):
            open_store(f"sqlite:///{folder / 'chain.db'}")
    finally:
        folder.chmod(0o755)


def test_a_corrupt_file_raises_storage_error(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    path.write_bytes(b"definitely not sqlite" * 100)
    with pytest.raises(StorageError):
        open_store(f"sqlite:///{path}")


def test_failed_batch_leaves_nothing_behind(repo: ChainRepo) -> None:
    good, bad = make_oi_points("okx", T0, [1.0, 2.0])
    nan = dataclasses.replace(bad, oi_base=float("nan"))  # SQLite 把 NaN 存成 NULL，违反非空
    with pytest.raises(StorageError, match="upsert_oi"):
        repo.upsert_oi([good, nan])
    assert repo.oi_points("okx", "BTC", "5m", 0, 2**62) == (), "一次调用是一个事务"


def test_read_errors_become_storage_errors(repo: ChainRepo, tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "chain.db")) as raw, raw:
        raw.execute("DROP TABLE hl_addresses")
    with pytest.raises(StorageError, match="addresses"):
        repo.addresses()


def test_corrupt_event_payload_is_a_storage_error(repo: ChainRepo, tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "chain.db")) as raw, raw:
        raw.execute(
            "INSERT INTO sentinel_events (dedup_key, ts_ms, id, rule_id, cat, severity, payload) "
            "VALUES ('k', 1, 'x', 'r', 'market', 'info', '{')"
        )
    with pytest.raises(StorageError, match="哨兵事件"):
        repo.latest_sentinel_events(1)


def test_corrupt_budget_json_is_a_storage_error(repo: ChainRepo, tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "chain.db")) as raw, raw:
        raw.execute("INSERT INTO hl_budget_minutes VALUES (1, 1, 1, '[', 0, 0)")
    with pytest.raises(StorageError, match="权重占用"):
        repo.budget_minutes(0, 9)


def test_readers_are_not_blocked_by_a_long_write(repo: ChainRepo, tmp_path: Path) -> None:
    """别的进程攥着写锁时，本进程照样能读到上一个已提交的状态。"""
    repo.upsert_addresses([make_address_row(1)])
    other = sqlite3.connect(tmp_path / "chain.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    other.execute("DELETE FROM hl_addresses")
    try:
        assert len(repo.addresses()) == 1
    finally:
        other.execute("ROLLBACK")
        other.close()


def test_writers_wait_for_another_process(repo: ChainRepo, tmp_path: Path) -> None:
    other = sqlite3.connect(tmp_path / "chain.db", isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(0.3, lambda: other.execute("COMMIT"))
    timer.start()
    try:
        repo.set_meta("k", "v")  # 忙等待而不是立刻报 database is locked
        assert repo.get_meta("k") == "v"
    finally:
        timer.join()
        other.close()


def test_concurrent_threads_can_read_and_write(repo: ChainRepo) -> None:
    errors: list[Exception] = []

    def work(worker: int) -> None:
        try:
            for step in range(20):
                ts = T0 + worker * 1000 + step
                repo.insert_agg_sample(d.HlAggSample(ts, "BTC", 1.0, 1.0, 1, None, None, None))
                repo.agg_samples("BTC", T0, T0 + 10_000)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(repo.agg_samples("BTC", T0, T0 + 10_000)) == 120
