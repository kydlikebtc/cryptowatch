"""配置：环境变量名与规格第 8 节一致；密钥缺失启动即报错。"""

from pathlib import Path

import pytest

from squeeze.config import ConfigError, Settings, load_settings

ENV_NAMES = (
    "SQUEEZE_DB_URL",
    "SQUEEZE_INTERVAL_S",
    "SQUEEZE_HTTP_PROXY",
    "SQUEEZE_RULES_PATH",
    "RELAY_INGEST_URL",
    "RELAY_INGEST_SECRET",
    "SQUEEZE_PUBLISH_RETRIES",
    "SQUEEZE_PUBLISH_BACKOFF_S",
    "SQUEEZE_PUBLISH_TIMEOUT_S",
    "SQUEEZE_BACKFILL_GIVE_UP_H",
    "SQUEEZE_BACKFILL_MAX_SIGNALS",
    "SQUEEZE_SCAN_BUDGET_RATIO",
    "SQUEEZE_BACKFILL_BUDGET_RATIO",
    "SQUEEZE_BACKFILL_MAX_CONSECUTIVE_FAILURES",
    "SQUEEZE_RETENTION_DAYS",
    "SQUEEZE_SCAN_BUDGET_MARGIN",
    "SQUEEZE_STATUS_PATH",
    "SQUEEZE_WATCHDOG_STALL_S",
    "SQUEEZE_INPUTS_INTERVAL_S",
    "SQUEEZE_INPUTS_DAYS",
    "SQUEEZE_BENCHFILL_INTERVAL_S",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # 不读开发者本机的 .env


def test_missing_secret_fails_fast() -> None:
    with pytest.raises(ConfigError, match="RELAY_INGEST_SECRET"):
        load_settings()


def test_empty_secret_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "")
    with pytest.raises(ConfigError, match="RELAY_INGEST_SECRET"):
        load_settings()


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "s3cret-for-test")
    s = load_settings()
    assert (s.db_url, s.interval_s, s.http_proxy, s.rules_path) == (
        "sqlite:///data/squeeze.db",
        600,
        None,
        None,
    )
    assert s.relay_ingest_url == "http://127.0.0.1:8081"
    assert s.relay_ingest_secret.get_secret_value() == "s3cret-for-test"
    assert (s.publish_retries, s.publish_backoff_s, s.publish_timeout_s) == (3, 2.0, 10.0)
    assert "s3cret-for-test" not in repr(s)
    assert "s3cret-for-test" not in s.model_dump_json()


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    monkeypatch.setenv("RELAY_INGEST_URL", "http://relay:8081/")
    monkeypatch.setenv("SQUEEZE_DB_URL", "sqlite:///tmp/x.db")
    monkeypatch.setenv("SQUEEZE_INTERVAL_S", "60")
    monkeypatch.setenv("SQUEEZE_HTTP_PROXY", "socks5://127.0.0.1:1080")
    monkeypatch.setenv("SQUEEZE_RULES_PATH", "/etc/squeeze/rules.json")
    monkeypatch.setenv("SQUEEZE_BACKFILL_GIVE_UP_H", "12")
    s = load_settings()
    assert (s.db_url, s.interval_s, s.http_proxy) == (
        "sqlite:///tmp/x.db",
        60,
        "socks5://127.0.0.1:1080",
    )
    assert (s.relay_ingest_url, s.rules_path) == (
        "http://relay:8081/",
        Path("/etc/squeeze/rules.json"),
    )
    assert s.backfill_give_up_h == 12.0


def test_status_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    assert load_settings().status_path == Path("data/squeeze.status.json")
    monkeypatch.setenv("SQUEEZE_STATUS_PATH", "/data/squeeze.status.json")
    assert load_settings().status_path == Path("/data/squeeze.status.json")
    monkeypatch.setenv("SQUEEZE_STATUS_PATH", " ")  # 留空 = 不写
    assert load_settings().status_path is None


def test_blank_proxy_means_no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    monkeypatch.setenv("SQUEEZE_HTTP_PROXY", "  ")
    assert load_settings().http_proxy is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SQUEEZE_INTERVAL_S", "0"),
        ("SQUEEZE_INTERVAL_S", "abc"),
        ("SQUEEZE_PUBLISH_RETRIES", "-1"),
        ("RELAY_INGEST_URL", "ftp://relay"),
    ],
)
def test_invalid_values_rejected(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_settings_are_immutable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    s = load_settings()
    assert isinstance(s, Settings)
    with pytest.raises(Exception, match="frozen"):
        s.interval_s = 5  # type: ignore[misc]


def test_budget_and_retention_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    s = load_settings()
    assert (s.scan_budget_ratio, s.backfill_budget_ratio) == (0.5, 0.2)
    assert (s.backfill_max_consecutive_failures, s.retention_days) == (3, 90.0)
    assert s.scan_budget_margin == 0.2


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SQUEEZE_SCAN_BUDGET_RATIO", "0"),
        ("SQUEEZE_SCAN_BUDGET_RATIO", "1.5"),
        ("SQUEEZE_SCAN_BUDGET_MARGIN", "1"),
        ("SQUEEZE_SCAN_BUDGET_MARGIN", "-0.1"),
        ("SQUEEZE_BACKFILL_BUDGET_RATIO", "-0.1"),
        ("SQUEEZE_BACKFILL_MAX_CONSECUTIVE_FAILURES", "0"),
        ("SQUEEZE_RETENTION_DAYS", "0"),
    ],
)
def test_invalid_budget_values_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "x")
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize("value", ["CHANGE_ME_openssl_rand_hex_32", "change_me", " CHANGE_ME_x "])
def test_placeholder_secret_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """S-4：照抄 .env.example 的占位值等于用公开密钥签名。"""
    monkeypatch.setenv("RELAY_INGEST_SECRET", value)
    with pytest.raises(ConfigError, match="RELAY_INGEST_SECRET"):
        load_settings()
