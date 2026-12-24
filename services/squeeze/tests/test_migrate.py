"""雷达库的结构迁移：旧库升级后一行不少、与新库完全同构；中途失败整体回滚；只许加东西。"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from squeeze import __main__ as cli
from squeeze.storage import RunRecord, SignalDraft, SqueezeRepo, StorageError, create_db_engine
from squeeze.storage.migrate import MIGRATIONS, SCHEMA_VERSION

from .old_squeeze_db import (
    NOW,
    OLD_ROWS,
    assert_not_in_use,
    fill_old_database,
    pragma,
    rows_of,
    run_script,
    schema_of,
    url_of,
)


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


def make_version_two(path: Path) -> sqlite3.Connection:
    """把第一版的库就地变成第 2 版的样子（语句取自当时的库，不随代码改）。"""
    raw = sqlite3.connect(path)
    raw.executescript(
        """
        CREATE TABLE stage_spells (
          exchange VARCHAR NOT NULL, inst_id VARCHAR NOT NULL, stage_code VARCHAR NOT NULL,
          entered_ms INTEGER, last_seen_ms INTEGER NOT NULL, PRIMARY KEY (exchange, inst_id)
        );
        ALTER TABLE signals ADD COLUMN prev_stage_code VARCHAR;
        PRAGMA user_version = 2;
        """
    )
    return raw


@pytest.fixture
def old(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "squeeze.db"
    fill_old_database(path)
    yield path
    assert_not_in_use(path)


# ---------------------------------------------------------------- 新库与旧库


def test_new_database_gets_the_current_version(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "squeeze.db"
    create_db_engine(url_of(path)).dispose()
    assert pragma(path, "user_version") == SCHEMA_VERSION == 3
    assert [step.version for step in MIGRATIONS] == list(range(1, SCHEMA_VERSION + 1))


def test_old_database_is_upgraded_and_keeps_every_row(
    old: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    assert pragma(old, "journal_mode") == "delete"
    create_db_engine(url_of(old)).dispose()
    assert pragma(old, "user_version") == SCHEMA_VERSION
    assert pragma(old, "journal_mode") == "wal"
    assert pragma(old, "integrity_check") == "ok"
    assert rows_of(old) == OLD_ROWS
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("SELECT prev_stage_code FROM signals").fetchall() == [(None,)] * 2
        assert raw.execute("SELECT count(*) FROM stage_spells").fetchone() == (0,)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
    (done,) = _events(caplog, "squeeze_db_migrated")
    assert (done["from_version"], done["to_version"]) == (0, SCHEMA_VERSION)
    assert done["applied"] == [step.name for step in MIGRATIONS]
    assert done["tables_created"] == ["round_prices", "score_inputs", "stage_spells"]


def test_upgraded_and_new_databases_are_identical(old: Path, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.db"
    create_db_engine(url_of(old)).dispose()
    create_db_engine(url_of(fresh)).dispose()
    assert schema_of(old) == schema_of(fresh)


def test_version_two_database_only_gains_the_archive(
    old: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """上一版（第 2 版）的库：已有的行不动，旧归因的基准留空而不是 0，结构与新库相同。"""
    make_version_two(old).close()
    before = rows_of(old)
    caplog.set_level(logging.INFO)
    create_db_engine(url_of(old)).dispose()
    (done,) = _events(caplog, "squeeze_db_migrated")
    assert (done["from_version"], done["applied"]) == (2, ["archive_and_benchmarks"])
    assert done["tables_created"] == ["round_prices", "score_inputs"]
    assert rows_of(old) == before == OLD_ROWS
    with closing(sqlite3.connect(old)) as raw:
        columns = "btc_ret_pct, peers_ret_pct, peers_n"
        assert raw.execute(f"SELECT {columns} FROM signal_outcomes").fetchall() == [  # noqa: S608
            (None, None, None)
        ]
    fresh = tmp_path / "fresh.db"
    create_db_engine(url_of(fresh)).dispose()
    assert schema_of(old) == schema_of(fresh)


def test_stage_spells_has_one_row_per_instrument(old: Path) -> None:
    create_db_engine(url_of(old)).dispose()
    with closing(sqlite3.connect(old)) as raw:
        columns = raw.execute("PRAGMA table_info(stage_spells)").fetchall()
        assert [(c[1], c[3], c[5]) for c in columns] == [
            ("exchange", 1, 1),
            ("inst_id", 1, 2),
            ("stage_code", 1, 0),
            ("entered_ms", 0, 0),  # 可空：进入时刻不明时如实存空
            ("last_seen_ms", 1, 0),
        ]


def test_the_repository_reads_and_writes_an_upgraded_database(old: Path) -> None:
    repo = SqueezeRepo(create_db_engine(url_of(old)))
    run_id = repo.save_run(RunRecord(NOW, NOW + 1, "v0.1", 1, 1, 1, 1, ()))
    draft = SignalDraft("okx", "CCC", "CCC-USDT-SWAP", "STEALTH", 50, 2.0, NOW + 1, "{}")
    (new_id,) = repo.insert_signals(run_id, [draft])
    signals = repo.recent_signals(10)
    assert [s.id for s in signals] == [new_id, 4, 1]
    assert signals[-1].outcome(4) is not None
    assert repo.given_up_windows(0) == {(1, 24)}
    repo.close()


# ---------------------------------------------------------------- 已是最新


def test_reopening_writes_nothing(old: Path) -> None:
    create_db_engine(url_of(old)).dispose()
    before = old.read_bytes()
    create_db_engine(url_of(old)).dispose()
    assert old.read_bytes() == before


def test_missing_tables_are_rebuilt(old: Path) -> None:
    create_db_engine(url_of(old)).dispose()
    run_script(old, "DROP TABLE stage_spells")
    create_db_engine(url_of(old)).dispose()
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("SELECT count(*) FROM stage_spells").fetchone() == (0,)


# ---------------------------------------------------------------- 库比代码新


def test_newer_database_is_refused(old: Path, caplog: pytest.LogCaptureFixture) -> None:
    create_db_engine(url_of(old)).dispose()
    run_script(old, f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    before = old.read_bytes()
    with pytest.raises(StorageError, match="拒绝降级"):
        create_db_engine(url_of(old))
    (refused,) = [r for r in caplog.records if r.getMessage() == "squeeze_db_schema_too_new"]
    assert refused.levelno == logging.ERROR
    context = vars(refused)["ctx"]
    assert (context["found"], context["supported"]) == (SCHEMA_VERSION + 1, SCHEMA_VERSION)
    assert old.read_bytes() == before


@pytest.mark.parametrize("command", ["run", "once"])
def test_commands_do_not_start_on_a_newer_database(
    old: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, command: str
) -> None:
    run_script(old, f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    monkeypatch.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    monkeypatch.setenv("RELAY_INGEST_URL", "http://relay.test")
    monkeypatch.setenv("SQUEEZE_DB_URL", url_of(old))
    monkeypatch.setattr(cli, "build_collectors", lambda _clock: ())
    assert cli.main([command]) == cli.EXIT_FAILED
    (failed,) = _events(caplog, "command_failed")
    assert "拒绝降级" in failed["error"]
