"""原始快照归档库：存取一致、哈希校验、清理，以及磁盘满 / 被锁 / 目录不可写时的报错。"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from market.storage import StorageError
from market.storage import raw as raw_module
from market.storage.raw import RAW_SCHEMA_VERSION, RawArchive, RawKey, RawSnapshot

CHAIN = RawKey("option_chain", "deribit", "option", "BTC")
BOOK = RawKey("book", "coinbase", "spot", "BTC")
T0 = 1_797_600_000_000
HOUR_MS = 3_600_000


def _snap(ts_ms: int, key: RawKey = CHAIN, **body: object) -> RawSnapshot:
    return RawSnapshot(key, ts_ms, ts_ms + 500, "测试接口", body or {"v": ts_ms})


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "raw" / "market_raw.db"


@pytest.fixture
def archive(path: Path) -> Iterator[RawArchive]:
    store = RawArchive(f"sqlite:///{path}")
    yield store
    store.close()


def test_what_goes_in_comes_out(archive: RawArchive) -> None:
    body = {"价": [0.1 + 0.2, 1e-9, 97_123.45], "空": None, "名": "BTC-25DEC26"}
    snap = RawSnapshot(CHAIN, T0, T0 + 500, "测试接口", body)
    archive.save(snap)
    got = archive.load(CHAIN, T0 + 500)
    assert got is not None
    assert (got.ts_ms, got.saved_ms, got.source) == (T0, T0 + 500, "测试接口")
    assert dict(got.body) == body


def test_load_takes_the_latest_one_saved_by_then(archive: RawArchive) -> None:
    for i in range(3):
        archive.save(_snap(T0 + i * HOUR_MS))
    assert archive.load(CHAIN, T0) is None
    middle = archive.load(CHAIN, T0 + 2 * HOUR_MS)
    assert middle is not None
    assert middle.ts_ms == T0 + HOUR_MS
    assert archive.load(BOOK, T0 + 9 * HOUR_MS) is None
    assert archive.last_saved_ms(CHAIN) == T0 + 2 * HOUR_MS + 500
    assert archive.last_saved_ms(BOOK) is None


def test_saving_the_same_moment_twice_keeps_one(archive: RawArchive, path: Path) -> None:
    archive.save(_snap(T0, v=1))
    archive.save(_snap(T0, v=2))
    got = archive.load(CHAIN, T0 + 500)
    assert got is not None
    assert dict(got.body) == {"v": 2}
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM raw_snapshots").fetchone() == (1,)


def test_the_file_is_reopened_with_its_contents(path: Path) -> None:
    first = RawArchive(f"sqlite:///{path}")
    first.save(_snap(T0))
    first.close()
    again = RawArchive(f"sqlite:///{path}")
    assert again.last_saved_ms(CHAIN) == T0 + 500
    again.close()


def test_prune_uses_the_saving_time(archive: RawArchive) -> None:
    for i in range(3):
        archive.save(_snap(T0 + i * HOUR_MS))
    assert archive.prune_before(T0 + HOUR_MS + 500) == 1  # 刚好在线上的留着
    assert archive.load(CHAIN, T0 + 500) is None
    assert archive.load(CHAIN, T0 + HOUR_MS + 500) is not None


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE raw_snapshots SET sha256 = 'x'",
        "UPDATE raw_snapshots SET body = x'00'",
        "UPDATE raw_snapshots SET codec = 'gzip'",
    ],
)
def test_damaged_contents_are_never_handed_out(
    archive: RawArchive, path: Path, tamper: str
) -> None:
    archive.save(_snap(T0))
    with sqlite3.connect(path) as conn:
        conn.execute(tamper)
    with pytest.raises(StorageError):
        archive.load(CHAIN, T0 + 500)


def test_not_a_number_is_refused(archive: RawArchive) -> None:
    with pytest.raises(ValueError, match="JSON"):
        archive.save(_snap(T0, v=float("nan")))


def test_a_newer_file_is_left_alone(archive: RawArchive, path: Path) -> None:
    path.parent.mkdir()
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {RAW_SCHEMA_VERSION + 1}")
    with pytest.raises(StorageError, match="新"):
        archive.save(_snap(T0))


@pytest.mark.parametrize("url", ["sqlite://", "postgresql://h/db"])
def test_only_a_sqlite_file_will_do(url: str) -> None:
    with pytest.raises(StorageError, match="SQLite 文件"):
        RawArchive(url).save(_snap(T0))


def test_a_full_disk_is_an_error_and_keeps_what_was_there(archive: RawArchive, path: Path) -> None:
    """用页数上限模拟磁盘写满：报错，已有的件不受影响，腾出空间后照常写。"""
    archive.save(_snap(T0))
    assert archive._engine is not None
    with archive._engine.connect() as conn:
        pages = conn.exec_driver_sql("PRAGMA page_count").scalar_one()
        conn.exec_driver_sql(f"PRAGMA max_page_count = {pages}")
        big = {"v": os.urandom(200_000).hex()}
    with pytest.raises(StorageError, match="full"):
        archive.save(RawSnapshot(CHAIN, T0 + 1, T0 + 1, "x", big))
    assert archive.last_saved_ms(CHAIN) == T0 + 500
    archive.close()
    archive.save(RawSnapshot(CHAIN, T0 + 1, T0 + 501, "x", big))
    assert archive.last_saved_ms(CHAIN) == T0 + 501


def test_a_locked_file_gives_up_soon(
    archive: RawArchive, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive.save(_snap(T0))
    archive.close()
    monkeypatch.setattr(raw_module, "_BUSY_TIMEOUT_MS", 50)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(StorageError, match="locked"):
            archive.save(_snap(T0 + 1))
    finally:
        other.close()
    archive.save(_snap(T0 + 1))


@pytest.mark.skipif(os.geteuid() == 0, reason="root 不受权限位约束")
def test_a_folder_that_cannot_be_written(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        for name in ("raw.db", "sub/raw.db"):
            with pytest.raises(StorageError):
                RawArchive(f"sqlite:///{folder / name}").save(_snap(T0))
    finally:
        folder.chmod(0o700)
