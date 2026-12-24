"""P6 规格第 1.10 节的 `MARKET_*` 新变量：默认值、覆盖、留空、非法取值、日志里不写库地址。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from market.config import ConfigError, load_settings

SECRET = "p6-config-test"


@pytest.fixture
def env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    return clean_env


def test_defaults_match_the_spec(env: pytest.MonkeyPatch) -> None:
    s = load_settings()
    assert s.backfill_days == 98
    assert s.raw_archive_db_url == "sqlite:///data/market_raw.db"
    assert (s.raw_archive_interval_s, s.raw_archive_days) == (3600, 400)
    assert s.coinbase_backfill_days == 30
    assert s.chain_db_url is None
    assert s.watchdog_stall_s == 900


def test_overrides(env: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MARKET_BACKFILL_DAYS": "120",
        "MARKET_RAW_ARCHIVE_DB_URL": "sqlite:////data/market_raw.db",
        "MARKET_RAW_ARCHIVE_INTERVAL_S": "600",
        "MARKET_RAW_ARCHIVE_DAYS": "30",
        "MARKET_COINBASE_BACKFILL_DAYS": "7",
        "MARKET_CHAIN_DB_URL": "sqlite:////chain/chain.db",
        "MARKET_WATCHDOG_STALL_S": "1800",
    }.items():
        env.setenv(name, value)
    s = load_settings()
    assert s.backfill_days == 120
    assert s.raw_archive_db_url == "sqlite:////data/market_raw.db"
    assert (s.raw_archive_interval_s, s.raw_archive_days) == (600, 30)
    assert s.coinbase_backfill_days == 7
    assert s.chain_db_url == "sqlite:////chain/chain.db"
    assert s.watchdog_stall_s == 1800


def test_zero_turns_the_optional_jobs_off(env: pytest.MonkeyPatch) -> None:
    env.setenv("MARKET_COINBASE_BACKFILL_DAYS", "0")
    env.setenv("MARKET_WATCHDOG_STALL_S", "0")
    s = load_settings()
    assert (s.coinbase_backfill_days, s.watchdog_stall_s) == (0, 0)


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_database_urls_mean_not_used(env: pytest.MonkeyPatch, blank: str) -> None:
    env.setenv("MARKET_RAW_ARCHIVE_DB_URL", blank)
    env.setenv("MARKET_CHAIN_DB_URL", blank)
    s = load_settings()
    assert (s.raw_archive_db_url, s.chain_db_url) == (None, None)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MARKET_BACKFILL_DAYS", "0"),
        ("MARKET_BACKFILL_DAYS", ""),
        ("MARKET_RAW_ARCHIVE_INTERVAL_S", "0"),
        ("MARKET_RAW_ARCHIVE_INTERVAL_S", ""),
        ("MARKET_RAW_ARCHIVE_DAYS", "0"),
        ("MARKET_RAW_ARCHIVE_DAYS", "inf"),
        ("MARKET_RAW_ARCHIVE_DAYS", ""),
        ("MARKET_COINBASE_BACKFILL_DAYS", "-1"),
        ("MARKET_COINBASE_BACKFILL_DAYS", ""),
        ("MARKET_WATCHDOG_STALL_S", "-1"),
        ("MARKET_WATCHDOG_STALL_S", "15m"),
        ("MARKET_WATCHDOG_STALL_S", ""),
    ],
)
def test_invalid_numbers_name_the_variable(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    """数值留空按写错处理：既不当成 0（关闭），也不悄悄用默认值。"""
    env.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize("name", ["MARKET_RAW_ARCHIVE_DB_URL", "MARKET_CHAIN_DB_URL"])
@pytest.mark.parametrize(
    "value",
    [
        "data/other.db",  # 漏写 sqlite:///
        "sqlite://",
        "sqlite:///:memory:",
        "postgresql://desk:hunter2@db/raw",
    ],
)
def test_side_databases_must_be_sqlite_files(
    env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    env.setenv(name, value)
    with pytest.raises(ConfigError, match=name) as caught:
        load_settings()
    assert "hunter2" not in str(caught.value)


@pytest.mark.parametrize("name", ["MARKET_RAW_ARCHIVE_DB_URL", "MARKET_CHAIN_DB_URL"])
def test_side_databases_must_not_be_the_market_database(
    env: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    env.setenv("MARKET_DB_URL", "sqlite:///data/market.db")
    env.setenv(name, f"sqlite:///{tmp_path}/data/market.db")  # 同一个文件的绝对写法
    with pytest.raises(ConfigError, match=f"{name}.*MARKET_DB_URL"):
        load_settings()


def test_raw_archive_must_not_write_into_the_chain_database(env: pytest.MonkeyPatch) -> None:
    env.setenv("MARKET_RAW_ARCHIVE_DB_URL", "sqlite:////chain/chain.db")
    env.setenv("MARKET_CHAIN_DB_URL", "sqlite:////chain/chain.db")
    with pytest.raises(ConfigError, match=r"MARKET_CHAIN_DB_URL.*MARKET_RAW_ARCHIVE_DB_URL"):
        load_settings()


def test_default_backfill_covers_twelve_full_weeks_on_any_day(env: pytest.MonkeyPatch) -> None:
    """周线裸 POC 回看 12 个完整周：周日最远，要 12 周加当周已过的 7 天；另留一周给停机补数。"""
    days = load_settings().backfill_days
    worst = 0.0
    for offset in range(7):
        end_of_day = datetime(2026, 12, 21, tzinfo=UTC) + timedelta(days=offset + 1)
        monday = datetime(2026, 12, 21, tzinfo=UTC)
        needed = (end_of_day - (monday - timedelta(weeks=12))) / timedelta(days=1)
        worst = max(worst, needed)
    assert worst == 91
    assert days >= worst + 7


def test_config_loaded_reports_the_switches_without_database_urls(
    env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    env.setenv("MARKET_CHAIN_DB_URL", "sqlite:////secret-mount/chain.db")
    env.setenv("MARKET_RAW_ARCHIVE_DB_URL", "")
    caplog.set_level(logging.INFO)
    load_settings()
    ctx = next(r.ctx for r in caplog.records if r.getMessage() == "config_loaded")  # type: ignore[attr-defined]
    assert ctx["backfill_days"] == 98
    assert ctx["coinbase_backfill_days"] == 30
    assert (ctx["raw_archive"], ctx["chain_db"]) == (False, True)
    assert ctx["watchdog_stall_s"] == 900
    assert "secret-mount" not in repr(ctx)
