"""运行配置：默认值、校验、报错不泄露取值。"""

from __future__ import annotations

import traceback
from pathlib import Path

import pytest

from chain.config import Settings, load_settings
from chain.errors import ConfigError
from common.logging import configure
from netkit import HttpSettings

SECRET = "unit-test-relay-secret"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, info in Settings.model_fields.items():
        monkeypatch.delenv(str(info.validation_alias or name), raising=False)
    monkeypatch.setenv("RELAY_INGEST_SECRET", SECRET)


def test_defaults_follow_the_spec() -> None:
    s = load_settings()
    assert s.db_url == "sqlite:///data/chain.db"
    assert (s.market_db_url, s.symbol, s.http_proxy, s.rules_dir) == (None, "BTC", None, None)
    assert (s.interval_s, s.cex_interval_s, s.retention_days) == (60, 300, 220.0)
    assert s.cex_venues == ("binance", "bybit", "okx")
    assert s.hl_enabled is True
    assert s.status_path == Path("data/chain.status.json")
    overrides = [n for n in Settings.model_fields if n.endswith(("_base_url", "_ws_url"))]
    assert len(overrides) == 8
    assert all(getattr(s, n) is None for n in (*overrides, "hl_leaderboard_url"))
    assert s.health_stale_ms() == 180_000
    assert s.health_stale_ms(300) == 900_000


def test_every_variable_in_the_spec_exists() -> None:
    aliases = {info.validation_alias for info in Settings.model_fields.values()}
    spec = {
        "CHAIN_DB_URL", "CHAIN_MARKET_DB_URL", "CHAIN_SYMBOL", "CHAIN_HTTP_PROXY",
        "CHAIN_INTERVAL_S", "CHAIN_CEX_INTERVAL_S", "CHAIN_CEX_VENUES", "CHAIN_HL_ENABLED",
        "CHAIN_RULES_DIR", "CHAIN_STATUS_PATH", "CHAIN_RETENTION_DAYS", "CHAIN_HTTP_USER_AGENT",
        "CHAIN_HL_BASE_URL", "CHAIN_HL_WS_URL", "CHAIN_HL_LEADERBOARD_URL",
        "CHAIN_BINANCE_FAPI_BASE_URL", "CHAIN_BINANCE_FAPI_WS_URL", "CHAIN_BYBIT_BASE_URL",
        "CHAIN_BYBIT_WS_URL", "CHAIN_OKX_BASE_URL", "CHAIN_OKX_WS_URL",
        "CHAIN_WATCHDOG_STALL_S", "CHAIN_LIQ_CALIBRATE_INTERVAL_S", "CHAIN_CONTEXT_MAX_AGE_S",
        "RELAY_INGEST_URL", "RELAY_INGEST_SECRET",
    }  # fmt: skip
    assert spec <= aliases
    prefixes = ("CHAIN_", "RELAY_INGEST_", "NOTIFY_")
    assert all(str(alias).startswith(prefixes) for alias in aliases)


def test_settings_satisfy_the_http_protocol() -> None:
    settings: HttpSettings = load_settings()
    assert settings.http_max_retries == 3


def test_venues_are_normalised_to_fixed_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAIN_CEX_VENUES", " OKX, binance ,okx")
    assert load_settings().cex_venues == ("binance", "okx")
    monkeypatch.setenv("CHAIN_CEX_VENUES", "")
    assert load_settings().cex_venues == ()


def test_blank_optionals_are_none(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CHAIN_MARKET_DB_URL", "CHAIN_STATUS_PATH", "CHAIN_HL_WS_URL", "CHAIN_RULES_DIR",
                 "NOTIFY_WECOM_WEBHOOK"):  # fmt: skip
        monkeypatch.setenv(name, "  ")
    s = load_settings()
    assert (s.market_db_url, s.status_path, s.hl_ws_url, s.rules_dir) == (None, None, None, None)
    assert s.notify_wecom_webhook is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RELAY_INGEST_SECRET", "change_me_please"),
        ("CHAIN_CEX_VENUES", "binance,kraken"),
        ("CHAIN_INTERVAL_S", "-731"),
        ("CHAIN_SYMBOL", "btc/usdt"),
        ("CHAIN_HL_WS_URL", "https://example.invalid"),
        ("CHAIN_HL_BASE_URL", "ftp://example.invalid"),
        ("NOTIFY_FEISHU_WEBHOOK", "http://example.invalid/hook-secret"),
        ("NOTIFY_FEISHU_SECRET", "CHANGE_ME"),
    ],
)
def test_bad_values_are_reported_by_name_without_the_value(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as caught:
        load_settings()
    assert name in str(caught.value)
    assert value not in str(caught.value)


def test_secret_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELAY_INGEST_SECRET")
    with pytest.raises(ConfigError, match="RELAY_INGEST_SECRET"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [("NOTIFY_TELEGRAM_CHAT_ID", "42"), ("NOTIFY_FEISHU_SECRET", "signing-secret")],
)
def test_half_configured_channels_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match="必须"):
        load_settings()


def test_secrets_are_masked_in_repr() -> None:
    assert SECRET not in repr(load_settings())


@pytest.mark.parametrize(
    "proxy",
    [
        "http://127.0.0.1:7890",
        "https://user:pass@proxy.example.com",
        "socks5://127.0.0.1:1080",
        "socks5h://user:p%40ss@[::1]:1080/",
        "http://token:@127.0.0.1:9",
    ],
)
def test_proxy_formats_every_client_understands(
    monkeypatch: pytest.MonkeyPatch, proxy: str
) -> None:
    monkeypatch.setenv("CHAIN_HTTP_PROXY", proxy)
    assert load_settings().http_proxy == proxy


@pytest.mark.parametrize(
    "proxy",
    [
        "http://SECRET@127.0.0.1:9",  # 只有用户名：REST 能用、WebSocket 不能用
        "SECRET:SECRET@127.0.0.1:9",
        "socks4://SECRET:SECRET@127.0.0.1:9",
        "http://SECRET:SECRET@",
        "http://SECRET:SEC/RET@127.0.0.1:9",
        "http://SECRET:SECRET@127.0.0.1:SECRET",
        "http://SECRET:SECRET@127.0.0.1:9/path?SECRET",
    ],
)
def test_bad_proxy_stops_the_start_without_showing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], proxy: str
) -> None:
    configure("chain")
    monkeypatch.setenv("CHAIN_HTTP_PROXY", proxy)
    with pytest.raises(ConfigError, match="CHAIN_HTTP_PROXY") as info:
        load_settings()
    shown = "".join(traceback.format_exception(info.value)) + capsys.readouterr().err
    assert "config_invalid" in shown
    assert "SECRET" not in shown
