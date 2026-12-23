"""P4 新增的 `RELAY_*` 配置（规格第 14 节）：默认值、环境变量覆盖、非法取值报错并点名变量。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from relay.config import ConfigError, Settings, load_admin_settings, load_settings

PEPPER = "config-test-pepper-0123456789abcdef"
INGEST = "config-test-ingest-0123456789abcdef"
TOKEN = "config-test-admin-0123456789abcdef"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [key for key in os.environ if key.upper().startswith("RELAY_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)


def test_defaults_match_the_spec_table() -> None:
    s = load_settings()
    assert s.admin_token is None
    assert (s.admin_host, s.admin_port) == ("127.0.0.1", 8082)
    assert s.admin_static_dir is None
    assert s.admin_session_ttl_s == 43_200
    assert s.admin_allow_ips == ()
    assert s.archive_enabled is True
    assert s.archive_db_url == "sqlite:///data/relay_archive.db"
    assert s.archive_blocks == ()
    assert s.archive_step_overrides == (("panorama", 300),)
    assert s.archive_max_body_bytes == 1_048_576
    assert (s.archive_full_days, s.archive_mid_days, s.archive_max_days) == (7, 30, 365)
    assert (s.archive_mid_step_s, s.archive_coarse_step_s) == (300, 3600)
    assert s.history_enabled is True
    assert (s.history_max_days, s.history_rate_per_min) == (30, 600)


def test_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    values = {
        "RELAY_ADMIN_TOKEN": TOKEN,
        "RELAY_ADMIN_HOST": "0.0.0.0",  # noqa: S104
        "RELAY_ADMIN_PORT": "18082",
        "RELAY_ADMIN_STATIC_DIR": str(tmp_path),
        "RELAY_ADMIN_SESSION_TTL_S": "600",
        "RELAY_ADMIN_ALLOW_IPS": "172.30.0.1, 10.0.0.0/8",
        "RELAY_ARCHIVE_ENABLED": "false",
        "RELAY_ARCHIVE_DB_URL": f"sqlite:///{tmp_path / 'archive.db'}",
        "RELAY_ARCHIVE_BLOCKS": "market, range",
        "RELAY_ARCHIVE_STEP_OVERRIDES": "panorama=600, market = 120",
        "RELAY_ARCHIVE_MAX_BODY_BYTES": "2048",
        "RELAY_ARCHIVE_FULL_DAYS": "1",
        "RELAY_ARCHIVE_MID_DAYS": "2",
        "RELAY_ARCHIVE_MID_STEP_S": "60",
        "RELAY_ARCHIVE_COARSE_STEP_S": "120",
        "RELAY_ARCHIVE_MAX_DAYS": "3",
        "RELAY_HISTORY_ENABLED": "0",
        "RELAY_HISTORY_MAX_DAYS": "5",
        "RELAY_HISTORY_RATE_PER_MIN": "10",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert s.admin_token is not None
    assert s.admin_token.get_secret_value() == TOKEN
    assert (s.admin_host, s.admin_port) == ("0.0.0.0", 18082)  # noqa: S104
    assert (s.admin_static_dir, s.admin_session_ttl_s) == (tmp_path, 600)
    assert s.admin_allow_ips == ("172.30.0.1", "10.0.0.0/8")
    assert s.archive_enabled is False
    assert s.archive_db_url.endswith("/archive.db")
    assert s.archive_blocks == ("market", "range")
    assert s.archive_step_overrides == (("panorama", 600), ("market", 120))
    assert s.archive_max_body_bytes == 2048
    assert (s.archive_full_days, s.archive_mid_days, s.archive_max_days) == (1, 2, 3)
    assert (s.archive_mid_step_s, s.archive_coarse_step_s) == (60, 120)
    assert s.history_enabled is False
    assert (s.history_max_days, s.history_rate_per_min) == (5, 10)


# ------------------------------------------------ 管理口令：不设 = 不启用；设了就必须够强


@pytest.mark.parametrize(
    "token", ["", "   ", "CHANGE_ME_openssl_rand_hex_32", "change_me_" + "x" * 40, "x" * 31]
)
def test_weak_admin_token_refuses_to_start(monkeypatch: pytest.MonkeyPatch, token: str) -> None:
    monkeypatch.setenv("RELAY_ADMIN_TOKEN", token)
    with pytest.raises(ConfigError, match="RELAY_ADMIN_TOKEN") as info:
        load_settings()
    if token.strip():
        assert token not in str(info.value)


def test_empty_admin_token_is_caught_whatever_the_variable_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配置库读环境变量不分大小写，空口令的检查也不能只认大写。"""
    monkeypatch.setenv("relay_admin_token", "")
    with pytest.raises(ConfigError, match="RELAY_ADMIN_TOKEN"):
        load_settings()


def test_admin_token_never_appears_in_repr() -> None:
    s = Settings(
        code_pepper=SecretStr(PEPPER),
        ingest_secret=SecretStr(INGEST),
        admin_token=SecretStr(TOKEN),
    )
    assert TOKEN not in repr(s)


def test_admin_cli_ignores_the_admin_app_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """命令行管理照旧：管理应用的口令配错不影响它。"""
    monkeypatch.setenv("RELAY_ADMIN_TOKEN", "too-short")
    assert load_admin_settings().code_prefix


# ---------------------------------------------------------------- 非法取值


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RELAY_ADMIN_PORT", "70000"),
        ("RELAY_ADMIN_SESSION_TTL_S", "0"),
        ("RELAY_ADMIN_ALLOW_IPS", "nonsense"),
        ("RELAY_ARCHIVE_BLOCKS", "Market!"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "panorama"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "panorama=abc"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "panorama=0"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "panorama=-5"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "Panorama!=300"),
        ("RELAY_ARCHIVE_STEP_OVERRIDES", "panorama=300,panorama=60"),
        ("RELAY_ARCHIVE_MAX_BODY_BYTES", "0"),
        ("RELAY_ARCHIVE_FULL_DAYS", "0"),
        ("RELAY_HISTORY_MAX_DAYS", "0"),
        ("RELAY_HISTORY_RATE_PER_MIN", "0"),
    ],
)
def test_invalid_values_name_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=f"{name}（"):
        load_settings()


@pytest.mark.parametrize(
    ("env", "culprit"),
    [
        ({"RELAY_ARCHIVE_FULL_DAYS": "40"}, "RELAY_ARCHIVE_MID_DAYS"),
        ({"RELAY_ARCHIVE_MID_DAYS": "400"}, "RELAY_ARCHIVE_MAX_DAYS"),
        ({"RELAY_ARCHIVE_MID_STEP_S": "7200"}, "RELAY_ARCHIVE_COARSE_STEP_S"),
    ],
)
def test_archive_tiers_must_be_ordered(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], culprit: str
) -> None:
    """只改一档、另一档留默认值时顺序也可能颠倒，照样要拦下来。"""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=culprit):
        load_settings()


def test_archive_must_not_share_the_login_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_DB_URL", "sqlite:///data/one.db")
    monkeypatch.setenv("RELAY_ARCHIVE_DB_URL", "sqlite:///data/one.db")
    with pytest.raises(ConfigError, match="RELAY_ARCHIVE_DB_URL"):
        load_settings()


def test_step_overrides_accept_ready_made_pairs() -> None:
    s = Settings(
        code_pepper=SecretStr(PEPPER),
        ingest_secret=SecretStr(INGEST),
        archive_step_overrides=(("core", 60),),
    )
    assert dict(s.archive_step_overrides) == {"core": 60}
    with pytest.raises(ValidationError):
        Settings(
            code_pepper=SecretStr(PEPPER),
            ingest_secret=SecretStr(INGEST),
            archive_step_overrides=(("core", 0),),
        )
