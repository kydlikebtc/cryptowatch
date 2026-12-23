"""配置：环境变量读取、密钥必填、列表解析。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from relay.config import AdminSettings, ConfigError, Settings, load_admin_settings, load_settings
from relay.models import EvictionPolicy

PEPPER = "config-test-pepper-0123456789abcdef"
INGEST = "config-test-ingest-0123456789abcdef"

_ALL = [
    "RELAY_DB_URL",
    "RELAY_DATA_DIR",
    "RELAY_CODE_PEPPER",
    "RELAY_CODE_PREFIX",
    "RELAY_INGEST_SECRET",
    "RELAY_INGEST_ALLOW_IPS",
    "RELAY_COOKIE_SECURE",
    "RELAY_EVICTION_POLICY",
    "RELAY_TRUSTED_PROXIES",
    "RELAY_STATIC_DIR",
    "RELAY_PUBLIC_PORT",
    "RELAY_INGEST_PORT",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ALL:
        monkeypatch.delenv(name, raising=False)


def test_missing_secrets_fail_fast_and_name_the_variables() -> None:
    with pytest.raises(ConfigError) as info:
        load_settings()
    message = str(info.value)
    assert "RELAY_CODE_PEPPER" in message
    assert "RELAY_INGEST_SECRET" in message


def test_empty_secret_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", "")
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)
    with pytest.raises(ConfigError, match="RELAY_CODE_PEPPER"):
        load_settings()


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)
    s = load_settings()
    assert s.public_port == 8080
    assert s.ingest_port == 8081
    assert s.ingest_host == "127.0.0.1"
    assert s.cookie_secure is True
    assert s.eviction_policy is EvictionPolicy.LEAST_RECENTLY_ACTIVE
    assert s.ingest_allow_ips == ()
    assert s.trusted_proxies == ()
    assert s.static_dir is None
    assert s.login_ip_limit == 10
    assert s.login_global_limit == 300
    assert s.login_window_s == 600
    assert s.last_seen_throttle_s == 30
    assert s.ingest_window_s == 60
    assert s.ingest_max_body_bytes == 5 * 1024 * 1024
    assert s.sse_ping_s == 20


def test_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)
    monkeypatch.setenv("RELAY_INGEST_ALLOW_IPS", "10.0.0.5, 172.18.0.0/16")
    monkeypatch.setenv("RELAY_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.setenv("RELAY_COOKIE_SECURE", "false")
    monkeypatch.setenv("RELAY_EVICTION_POLICY", "oldest_login")
    monkeypatch.setenv("RELAY_STATIC_DIR", str(tmp_path))
    monkeypatch.setenv("RELAY_PUBLIC_PORT", "9000")
    monkeypatch.setenv("RELAY_CODE_PREFIX", "vip")
    s = load_settings()
    assert s.ingest_allow_ips == ("10.0.0.5", "172.18.0.0/16")
    assert s.trusted_proxies == ("127.0.0.1",)
    assert s.cookie_secure is False
    assert s.eviction_policy is EvictionPolicy.OLDEST_LOGIN
    assert s.static_dir == tmp_path
    assert s.public_port == 9000
    assert s.code_prefix == "VIP"


def test_secrets_never_appear_in_repr() -> None:
    s = Settings(
        code_pepper=SecretStr("super-secret-pepper-0123456789abcdef"),
        ingest_secret=SecretStr("super-secret-ingest-0123456789abcdef"),
    )
    assert "super-secret" not in repr(s)
    assert s.code_pepper.get_secret_value() == "super-secret-pepper-0123456789abcdef"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RELAY_INGEST_ALLOW_IPS", "nonsense"),
        ("RELAY_EVICTION_POLICY", "random"),
        ("RELAY_PUBLIC_PORT", "70000"),
        ("RELAY_CODE_PREFIX", "a b"),
    ],
)
def test_invalid_values_rejected(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_admin_settings_do_not_need_ingest_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    admin = load_admin_settings()
    assert isinstance(admin, AdminSettings)
    assert admin.code_prefix


def test_settings_are_frozen() -> None:
    s = Settings(code_pepper=SecretStr(PEPPER), ingest_secret=SecretStr(INGEST))
    with pytest.raises(Exception, match="frozen"):
        s.public_port = 1  # type: ignore[misc]


# ---------------------------------------------------------------- S-4：占位值与弱密钥


@pytest.mark.parametrize(
    ("pepper", "ingest", "culprit"),
    [
        ("CHANGE_ME_openssl_rand_hex_32", INGEST, "RELAY_CODE_PEPPER"),
        (PEPPER, "CHANGE_ME_openssl_rand_hex_32_another_one", "RELAY_INGEST_SECRET"),
        (PEPPER, "change_me_" + "x" * 40, "RELAY_INGEST_SECRET"),
        ("too-short", INGEST, "RELAY_CODE_PEPPER"),
        (PEPPER, "x" * 31, "RELAY_INGEST_SECRET"),
    ],
)
def test_placeholder_or_weak_secrets_refuse_to_start(
    monkeypatch: pytest.MonkeyPatch, pepper: str, ingest: str, culprit: str
) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", pepper)
    monkeypatch.setenv("RELAY_INGEST_SECRET", ingest)
    with pytest.raises(ConfigError, match=culprit) as info:
        load_settings()
    assert pepper not in str(info.value)
    assert ingest not in str(info.value)


def test_env_example_placeholders_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """ops/.env.example 里的密钥占位值原样拿来启动必须失败。"""
    example = Path(__file__).resolve().parents[3] / "ops" / ".env.example"
    values = dict(
        line.split("=", 1)
        for line in example.read_text(encoding="utf-8").splitlines()
        if line.startswith(("RELAY_CODE_PEPPER=", "RELAY_INGEST_SECRET="))
    )
    assert set(values) == {"RELAY_CODE_PEPPER", "RELAY_INGEST_SECRET"}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "RELAY_CODE_PEPPER" in str(info.value)
    assert "RELAY_INGEST_SECRET" in str(info.value)


def test_admin_cli_also_rejects_placeholder_pepper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", "CHANGE_ME_openssl_rand_hex_32")
    with pytest.raises(ConfigError, match="RELAY_CODE_PEPPER"):
        load_admin_settings()


def test_hardening_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)
    s = load_settings()
    assert (s.sse_max_per_session, s.audit_retention_days) == (4, 30)
    assert (s.audit_rate_limited_max_ips, s.audit_prune_interval_s) == (100, 3600)
    assert s.ingest_replay_cache_size == 1024
