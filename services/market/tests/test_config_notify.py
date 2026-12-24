"""P2 规格第 8 节的推送配置：没配 = 渠道禁用；占位值、半配、非 https 一律拒绝且不泄露取值。"""

from __future__ import annotations

from pathlib import Path

import pytest

from market.config import ConfigError, load_settings

# 下面都是测试用的假值，不对应任何真实机器人或群
FAKE_TOKEN = "000000:TEST-ONLY-NOT-A-REAL-TOKEN"
FAKE_HOOK = "https://hooks.invalid/test-only/abc123"


@pytest.fixture
def env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", "market-test-secret")
    return clean_env


def test_nothing_configured_means_all_channels_disabled(env: pytest.MonkeyPatch) -> None:
    s = load_settings()
    assert s.notify_channels() == ()
    assert s.notify_min_severity == "warn"
    assert s.notify_telegram_bot_token is None
    assert s.notify_feishu_webhook is None
    assert s.notify_wecom_webhook is None
    assert (s.structure_rules_path, s.sentinel_rules_path, s.pivots_interval_s) == (None, None, 900)


def test_all_channels_configured_and_secrets_hidden(env: pytest.MonkeyPatch) -> None:
    env.setenv("NOTIFY_TELEGRAM_BOT_TOKEN", FAKE_TOKEN)
    env.setenv("NOTIFY_TELEGRAM_CHAT_ID", "-100123")
    env.setenv("NOTIFY_FEISHU_WEBHOOK", FAKE_HOOK + "/feishu")
    env.setenv("NOTIFY_FEISHU_SECRET", "sign-secret-for-test")
    env.setenv("NOTIFY_WECOM_WEBHOOK", FAKE_HOOK + "/wecom")
    env.setenv("NOTIFY_MIN_SEVERITY", "alert")
    env.setenv("MARKET_STRUCTURE_RULES_PATH", "rules/structure.json")
    env.setenv("MARKET_SENTINEL_RULES_PATH", "rules/sentinels.json")
    env.setenv("MARKET_MACRO_SENTINEL_RULES_PATH", "rules/macro.json")
    env.setenv("MARKET_PIVOTS_INTERVAL_S", "600")
    s = load_settings()
    assert s.notify_channels() == ("telegram", "feishu", "wecom")
    assert s.notify_min_severity == "alert"
    assert s.notify_telegram_bot_token is not None
    assert s.notify_telegram_bot_token.get_secret_value() == FAKE_TOKEN
    assert s.notify_telegram_chat_id == "-100123"
    text = repr(s)
    for secret in (FAKE_TOKEN, FAKE_HOOK, "sign-secret-for-test"):
        assert secret not in text
    assert s.structure_rules_path == Path("rules/structure.json")
    assert s.sentinel_rules_path == Path("rules/sentinels.json")
    assert s.macro_sentinel_rules_path == Path("rules/macro.json")
    assert s.pivots_interval_s == 600


def test_blank_values_disable_the_channel(env: pytest.MonkeyPatch) -> None:
    for name in (
        "NOTIFY_TELEGRAM_BOT_TOKEN", "NOTIFY_TELEGRAM_CHAT_ID", "NOTIFY_FEISHU_WEBHOOK",
        "NOTIFY_FEISHU_SECRET", "NOTIFY_WECOM_WEBHOOK", "MARKET_STRUCTURE_RULES_PATH",
        "MARKET_MACRO_SENTINEL_RULES_PATH",
    ):  # fmt: skip
        env.setenv(name, "  ")
    env.setenv("NOTIFY_WECOM_WEBHOOK", FAKE_HOOK)
    s = load_settings()
    assert s.notify_channels() == ("wecom",)
    assert s.structure_rules_path is None
    assert s.macro_sentinel_rules_path is None


@pytest.mark.parametrize(
    ("values", "mention"),
    [
        ({"NOTIFY_TELEGRAM_BOT_TOKEN": FAKE_TOKEN}, "NOTIFY_TELEGRAM_CHAT_ID"),
        ({"NOTIFY_TELEGRAM_CHAT_ID": "-100123"}, "NOTIFY_TELEGRAM_BOT_TOKEN"),
        ({"NOTIFY_FEISHU_SECRET": "sign-secret-for-test"}, "NOTIFY_FEISHU_WEBHOOK"),
        ({"NOTIFY_FEISHU_WEBHOOK": "http://hooks.invalid/plain"}, "NOTIFY_FEISHU_WEBHOOK"),
        ({"NOTIFY_WECOM_WEBHOOK": "hooks.invalid/no-scheme"}, "NOTIFY_WECOM_WEBHOOK"),
        ({"NOTIFY_WECOM_WEBHOOK": "CHANGE_ME"}, "NOTIFY_WECOM_WEBHOOK"),
        ({"NOTIFY_FEISHU_WEBHOOK": "change_me_feishu"}, "NOTIFY_FEISHU_WEBHOOK"),
        ({"NOTIFY_MIN_SEVERITY": "loud"}, "NOTIFY_MIN_SEVERITY"),
        ({"MARKET_PIVOTS_INTERVAL_S": "0"}, "MARKET_PIVOTS_INTERVAL_S"),
    ],
)
def test_bad_notify_config_is_rejected_without_leaking_values(
    env: pytest.MonkeyPatch, values: dict[str, str], mention: str
) -> None:
    for name, value in values.items():
        env.setenv(name, value)
    with pytest.raises(ConfigError) as excinfo:
        load_settings()
    message = str(excinfo.value)
    assert mention in message
    for value in values.values():
        if len(value) > 8:  # 短值（如 "0"、"loud"）本来就不是密钥，可能作为字段名的一部分出现
            assert value not in message
