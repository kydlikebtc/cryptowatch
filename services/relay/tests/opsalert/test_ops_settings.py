"""`RELAY_OPS_*` 配置：默认全关、空串等于没设、成对约束，以及报错只点名变量、不带取值。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from relay.config import ConfigError, load_ops_settings, load_settings

TOKEN = "000000:TEST-ONLY-NOT-A-REAL-TOKEN"
HOOK = "https://hooks.invalid/bot/test-only-hook-0001"
SECRET_VARS = (
    "RELAY_OPS_TELEGRAM_BOT_TOKEN",
    "RELAY_OPS_FEISHU_WEBHOOK",
    "RELAY_OPS_FEISHU_SECRET",
    "RELAY_OPS_WECOM_WEBHOOK",
    "RELAY_OPS_HEARTBEAT_URL",
)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [key for key in os.environ if key.upper().startswith("RELAY_")]:
        monkeypatch.delenv(name)


def test_everything_is_optional() -> None:
    ops = load_ops_settings()
    assert ops.ops_enabled is True
    assert ops.ops_channels() == ()
    assert ops.ops_heartbeat_url is None
    assert ops.ops_backup_status_path is None
    assert ops.ops_http_proxy is None


def test_blank_values_mean_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*SECRET_VARS, "RELAY_OPS_TELEGRAM_CHAT_ID", "RELAY_OPS_HTTP_PROXY"):
        monkeypatch.setenv(name, "")
    assert load_ops_settings().ops_channels() == ()
    for name in (*SECRET_VARS, "RELAY_OPS_TELEGRAM_CHAT_ID", "RELAY_OPS_HTTP_PROXY"):
        monkeypatch.setenv(name, "  ")
    assert load_ops_settings().ops_channels() == ()


def test_serve_settings_carry_the_same_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RELAY_CODE_PEPPER", "config-test-pepper-0123456789abcdef")
    monkeypatch.setenv("RELAY_INGEST_SECRET", "config-test-ingest-0123456789abcdef")
    monkeypatch.setenv("RELAY_OPS_ENABLED", "false")
    monkeypatch.setenv("RELAY_OPS_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("RELAY_OPS_TELEGRAM_CHAT_ID", "-1000000000001")
    monkeypatch.setenv("RELAY_OPS_WECOM_WEBHOOK", HOOK)
    monkeypatch.setenv("RELAY_OPS_HEARTBEAT_URL", "https://beat.invalid/ping/test-only-beat")
    monkeypatch.setenv("RELAY_OPS_HTTP_PROXY", "socks5://proxy.invalid:1080")
    monkeypatch.setenv("RELAY_OPS_BACKUP_STATUS_PATH", str(tmp_path / "backup.status.json"))
    settings = load_settings()
    assert settings.ops_enabled is False
    assert settings.ops_channels() == ("telegram", "wecom")
    assert settings.ops_backup_status_path == tmp_path / "backup.status.json"
    assert TOKEN not in repr(settings)
    assert HOOK not in repr(settings)
    assert "test-only-beat" not in repr(settings)


@pytest.mark.parametrize(
    ("env", "blamed"),
    [
        ({"RELAY_OPS_TELEGRAM_BOT_TOKEN": TOKEN}, "RELAY_OPS_TELEGRAM_CHAT_ID"),
        ({"RELAY_OPS_TELEGRAM_CHAT_ID": "-1000000000001"}, "RELAY_OPS_TELEGRAM_CHAT_ID"),
        ({"RELAY_OPS_FEISHU_SECRET": "test-only-sign"}, "RELAY_OPS_FEISHU_SECRET"),
        ({"RELAY_OPS_FEISHU_WEBHOOK": "http://hooks.invalid/x"}, "RELAY_OPS_FEISHU_WEBHOOK"),
        ({"RELAY_OPS_WECOM_WEBHOOK": "CHANGE_ME_webhook"}, "RELAY_OPS_WECOM_WEBHOOK"),
        ({"RELAY_OPS_HEARTBEAT_URL": "beat.invalid/test-only-beat"}, "RELAY_OPS_HEARTBEAT_URL"),
        ({"RELAY_OPS_HTTP_PROXY": "ftp://proxy.invalid"}, "RELAY_OPS_HTTP_PROXY"),
        ({"RELAY_OPS_HTTP_PROXY": "socks5://user:hunter2@"}, "RELAY_OPS_HTTP_PROXY"),
    ],
)
def test_bad_values_name_the_variable_but_never_the_value(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], blamed: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as caught:
        load_ops_settings()
    message = str(caught.value)
    assert blamed in message
    for value in (*env.values(), "hunter2"):
        assert value not in message
