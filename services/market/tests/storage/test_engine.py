"""引擎：WAL、重启后数据还在、打不开时的错误、读写失败的转换。"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from market.domain import Bar1m, OiSnap
from market.storage import StorageError
from market.storage.engine import create_db_engine
from market.storage.repo import MarketRepo, open_repo

T0 = 1_797_674_400_000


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
