"""引擎：WAL、重启后数据还在、打不开时的错误、读写失败的转换。"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text

from market.domain import Bar1m, OiSnap
from market.storage import StorageError
from market.storage import engine as engine_module
from market.storage.engine import create_db_engine
from market.storage.repo import MarketRepo, open_repo

T0 = 1_797_674_400_000


@pytest.fixture
def rollback_db(tmp_path: Path) -> Path:
    """表结构已是当前版本、但还不是 WAL 的库（从备份恢复出来的库就是这样）。"""
    path = tmp_path / "market.db"
    create_db_engine(f"sqlite:///{path}").dispose()
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    return path


def test_file_database_uses_wal_and_survives_reopen(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'nested' / 'market.db'}"
    first = open_repo(url)
    first.upsert_bars_1m([Bar1m("binance", "perp", "BTC", T0, 1, 2, 0.5, 1.5, 10, 6, 4)])
    first.close()
    first.close()  # 可重复调用

    engine = create_db_engine(url)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
    second = MarketRepo(engine)
    assert second.bar_1m_bounds("binance", "perp", "BTC") == (T0, T0)
    assert second.bars_1m("binance", "perp", "BTC", T0, T0 + 1)[0].buy_base == 6
    second.close()


def _side_files(path: Path) -> dict[str, int]:
    return {
        suffix: item.stat().st_size
        for suffix in ("-wal", "-shm")
        if (item := path.with_name(path.name + suffix)).exists()
    }


def test_closing_keeps_the_side_files_and_a_complete_main_file(tmp_path: Path) -> None:
    """链上服务经只读挂载读这个库，要靠这两个文件；主文件单独拷走也得是完整的。"""
    path = tmp_path / "market.db"
    repo = open_repo(f"sqlite:///{path}")
    repo.insert_oi([OiSnap("bybit", "BTC", T0, 1, 1)])
    repo.close()
    assert _side_files(path) == {"-wal": 0, "-shm": 32_768}
    copy = tmp_path / "copy.db"
    copy.write_bytes(path.read_bytes())
    with closing(sqlite3.connect(copy)) as raw:
        assert raw.execute("SELECT count(*) FROM oi_snaps").fetchone() == (1,)


def test_opening_folds_the_wal_a_killed_process_left_behind(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    code = (
        "import os, sys\nfrom market.domain import OiSnap\n"
        "from market.storage.repo import open_repo\n"
        "repo = open_repo('sqlite:///' + sys.argv[1])\n"
        "repo.insert_oi([OiSnap('bybit', 'BTC', 1, 1, 1)])\nos._exit(70)\n"
    )
    killed = subprocess.run([sys.executable, "-c", code, str(path)], check=False)  # noqa: S603
    assert killed.returncode == 70
    assert _side_files(path)["-wal"] > 0
    reader = create_db_engine(f"sqlite:///{path}", require_write=False)
    reader.dispose()
    assert _side_files(path)["-wal"] > 0, "只读不写的命令不碰文件"
    engine = create_db_engine(f"sqlite:///{path}")
    assert _side_files(path)["-wal"] == 0
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM oi_snaps")).scalar_one() == 1
    engine.dispose()


def test_bad_url_or_unwritable_path_raises_storage_error(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="数据库初始化失败"):
        create_db_engine("not a url")
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(StorageError, match="数据库初始化失败"):
        create_db_engine(f"sqlite:///{blocker / 'sub' / 'market.db'}")


def test_driver_errors_become_storage_errors(repo: MarketRepo) -> None:
    with repo._db._engine.begin() as conn:  # 破坏表结构来模拟驱动故障
        conn.execute(text("DROP TABLE oi_snaps"))
        conn.execute(text("DROP TABLE bars_1m"))
    with pytest.raises(StorageError, match="写库失败（insert_oi）"):
        repo.insert_oi([OiSnap("bybit", "BTC", T0, 1, 1)])
    with pytest.raises(StorageError, match="读库失败（count_bars_1m）"):
        repo.count_bars_1m("bybit", "perp", "BTC", 0, T0)
    with pytest.raises(StorageError, match="写库失败（prune_before）"):
        repo.prune_before(T0)


def test_book_keep_must_allow_comparing_two_snapshots() -> None:
    engine = create_db_engine("sqlite://")
    with pytest.raises(ValueError, match="book_keep"):
        MarketRepo(engine, book_keep=1)
    engine.dispose()


# ---------------------------------------------------------------- 切 WAL 时的争用
def test_switching_to_wal_waits_for_a_short_lock(rollback_db: Path) -> None:
    """两个进程同时切同一个库时，SQLite 会不等锁就报忙（这里把等锁时间设为 0 来稳定重现）。"""
    with (
        closing(
            sqlite3.connect(rollback_db, isolation_level=None, check_same_thread=False)
        ) as other,
        closing(sqlite3.connect(rollback_db, timeout=0)) as conn,
    ):
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.2, other.execute, ("ROLLBACK",))
        release.start()
        engine_module._apply_file_pragmas(conn, None)
        release.join()
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_switching_to_wal_gives_up_after_the_limit(
    rollback_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_module, "_BUSY_TIMEOUT_MS", 100)
    with (
        closing(sqlite3.connect(rollback_db, isolation_level=None)) as other,
        closing(sqlite3.connect(rollback_db, timeout=0)) as conn,
    ):
        other.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            engine_module._apply_file_pragmas(conn, None)
        assert 0.1 <= time.monotonic() - started < 5
        other.execute("ROLLBACK")


def test_other_wal_errors_are_not_retried(tmp_path: Path) -> None:
    """不是「忙」的错误（这里是文件根本不是数据库）立刻上抛，不白等。"""
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 200)
    started = time.monotonic()
    with pytest.raises(StorageError, match="数据库初始化失败"):
        create_db_engine(f"sqlite:///{broken}")
    assert time.monotonic() - started < 2


_OPENER = """
import sys, time
from pathlib import Path
from market.storage.engine import create_db_engine
url, gate, ready = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
ready.touch()
while not gate.exists():
    time.sleep(0.0005)
create_db_engine(url).dispose()
"""


def test_processes_opening_a_non_wal_database_at_once(rollback_db: Path) -> None:
    """服务刚起时手工又跑了一条命令：谁也不许因为切 WAL 报「database is locked」。"""
    gate = rollback_db.with_name("gate")
    flags = [rollback_db.with_name(f"p{n}") for n in range(3)]
    procs = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _OPENER, f"sqlite:///{rollback_db}", str(gate), str(flag)],
            stderr=subprocess.PIPE,
            text=True,
        )
        for flag in flags
    ]
    try:
        deadline = time.monotonic() + 30
        while not all(flag.exists() for flag in flags):
            assert time.monotonic() < deadline, "子进程没有起来"
            time.sleep(0.01)
        gate.touch()
        results = [(proc.communicate(timeout=30)[1], proc.returncode) for proc in procs]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    assert [code for _err, code in results] == [0, 0, 0], results
    with closing(sqlite3.connect(rollback_db)) as raw:
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("wal",)
