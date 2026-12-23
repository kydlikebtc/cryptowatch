"""运行配置：规格第 8 节的变量、默认值、密钥校验、限流覆盖。"""

from __future__ import annotations

from pathlib import Path

import pytest

from market.config import DEFAULT_VENUE_LIMITS, ConfigError, Settings, VenueLimit, load_settings
from netkit import RetryPolicy

SECRET = "market-test-secret"


def test_missing_secret_fails_fast(clean_env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigError, match="RELAY_INGEST_SECRET"):
        load_settings()


@pytest.mark.parametrize("value", ["", "CHANGE_ME", "change_me_please"])
def test_empty_or_placeholder_secret_is_rejected(clean_env: pytest.MonkeyPatch, value: str) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", value)
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    assert "RELAY_INGEST_SECRET" in str(excinfo.value)


def test_spec_defaults(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    s = load_settings()
    assert s.db_url == "sqlite:///data/market.db"
    assert s.symbol == "BTC"
    assert s.http_proxy is None
    assert (s.interval_s, s.options_interval_s, s.macro_interval_s) == (60, 300, 3600)
    assert s.relay_ingest_url == "http://127.0.0.1:8081"
    assert s.relay_ingest_secret.get_secret_value() == SECRET
    assert SECRET not in repr(s)
    assert s.backfill_days == 63
    assert s.book_depth_pct == 3.0
    assert s.price_push_interval_s == 1.0
    assert s.rules_path is None


def test_env_overrides(clean_env: pytest.MonkeyPatch) -> None:
    for name, value in {
        "RELAY_INGEST_SECRET": SECRET,
        "RELAY_INGEST_URL": "http://relay:8081/",
        "MARKET_DB_URL": "sqlite:///tmp/m.db",
        "MARKET_SYMBOL": "ETH",
        "MARKET_HTTP_PROXY": "socks5://127.0.0.1:1080",
        "MARKET_INTERVAL_S": "30",
        "MARKET_OPTIONS_INTERVAL_S": "120",
        "MARKET_MACRO_INTERVAL_S": "900",
        "MARKET_RULES_PATH": "/etc/market/rules.json",
    }.items():
        clean_env.setenv(name, value)
    s = load_settings()
    assert (s.db_url, s.symbol, s.http_proxy) == (
        "sqlite:///tmp/m.db", "ETH", "socks5://127.0.0.1:1080",
    )  # fmt: skip
    assert (s.interval_s, s.options_interval_s, s.macro_interval_s) == (30, 120, 900)
    assert s.relay_ingest_url == "http://relay:8081/"
    assert s.rules_path == Path("/etc/market/rules.json")


def test_blank_proxy_and_rules_path_mean_none(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("MARKET_HTTP_PROXY", "  ")
    clean_env.setenv("MARKET_RULES_PATH", "")
    s = load_settings()
    assert s.http_proxy is None
    assert s.rules_path is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MARKET_INTERVAL_S", "0"),
        ("MARKET_OPTIONS_INTERVAL_S", "-5"),
        ("MARKET_MACRO_INTERVAL_S", "abc"),
        ("MARKET_SYMBOL", "btc"),
        ("RELAY_INGEST_URL", "relay:8081"),
        ("MARKET_BOOK_DEPTH_PCT", "0"),
        ("MARKET_VENUE_LIMITS", '{"bybit": {"rps": 0, "burst": 1, "max_concurrency": 1}}'),
    ],
)
def test_invalid_values_are_rejected_without_leaking_them(
    clean_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv(name, value)
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    assert name in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


def test_settings_are_immutable(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    s = load_settings()
    with pytest.raises(Exception, match="frozen"):
        s.interval_s = 5  # type: ignore[misc]


def test_venue_limits_default_override_and_fallback(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv(
        "MARKET_VENUE_LIMITS", '{"bybit": {"rps": 8, "burst": 16, "max_concurrency": 5}}'
    )
    s = load_settings()
    assert s.limit_for("bybit") == VenueLimit(rps=8, burst=16, max_concurrency=5)
    assert s.limit_for("okx") == DEFAULT_VENUE_LIMITS["okx"]
    unknown = s.limit_for("somewhere-new")
    assert unknown.rps <= min(limit.rps for limit in DEFAULT_VENUE_LIMITS.values()) * 4
    assert unknown.max_concurrency >= 1
    assert {"binance", "binance_coinm", "bybit", "okx", "coinbase", "hyperliquid", "deribit",
            "defillama"} == set(DEFAULT_VENUE_LIMITS)  # fmt: skip


def test_http_fields_satisfy_netkit_and_health_stale(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("MARKET_HTTP_MAX_RETRIES", "5")
    s = Settings()
    policy = RetryPolicy.from_settings(s)
    assert policy.max_retries == 5
    assert policy.symbol_error_statuses == frozenset({400, 404})
    assert policy.retry_after_max_s < s.interval_s
    assert s.health_stale_ms() == 180_000
    assert s.health_stale_ms(300) == 900_000


def test_default_backfill_covers_the_whole_previous_month_on_any_day(
    clean_env: pytest.MonkeyPatch,
) -> None:
    """M-10 / U-10：默认回补天数要够「上一个完整自然月 + 当月至今」，否则上月分布长期为 null。"""
    from datetime import UTC, datetime, timedelta

    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    days = load_settings().backfill_days
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    worst = 0.0
    while moment.year < 2029:  # 含闰年
        end_of_day = moment + timedelta(days=1)
        prev_month_last = moment.replace(day=1) - timedelta(days=1)
        needed = (end_of_day - prev_month_last.replace(day=1)) / timedelta(days=1)
        worst = max(worst, needed)
        moment = end_of_day
    assert worst == 62
    assert days >= worst


def test_status_path_default_and_blank_disables_it(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    assert load_settings().status_path == Path("data/market.status.json")
    clean_env.setenv("MARKET_STATUS_PATH", "  ")
    assert load_settings().status_path is None
    clean_env.setenv("MARKET_STATUS_PATH", "/data/market.status.json")
    assert load_settings().status_path == Path("/data/market.status.json")
