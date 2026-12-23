"""打开研究库：建表、WAL、父目录、错误转换。"""

from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from quant.series import Point
from research.errors import StorageError
from research.storage.engine import open_store


def test_file_store_creates_parent_directory_tables_and_wal(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "research.db"
    store = open_store(f"sqlite:///{path}")
    try:
        assert len(inspect(store.engine).get_table_names()) == 8
        with store.engine.connect() as conn:
            assert conn.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
            assert conn.execute(text("PRAGMA synchronous")).scalar_one() == 1
    finally:
        store.close()


def test_reopening_keeps_the_data(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'r.db'}"
    first = open_store(url)
    first.series.upsert_points("dvol", "BTC", [Point(1, 1, 50.0, None)])
    first.close()
    second = open_store(url)
    try:
        assert second.series.read_points("dvol", "BTC", 0, 1) == (Point(1, 1, 50.0, None),)
    finally:
        second.close()


@pytest.mark.parametrize("url", ["不是连接串", "postgresql://user:secret@localhost/x"])
def test_unusable_urls_raise_without_leaking_the_url(url: str) -> None:
    with pytest.raises(StorageError) as excinfo:
        open_store(url)
    assert "secret" not in str(excinfo.value)


def test_unwritable_location_raises(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(StorageError):
        open_store(f"sqlite:///{tmp_path / 'file' / 'r.db'}")


def test_a_file_that_is_not_a_database_raises(tmp_path: Path) -> None:
    path = tmp_path / "r.db"
    path.write_text("这不是数据库" * 100, encoding="utf-8")
    with pytest.raises(StorageError):
        open_store(f"sqlite:///{path}")
