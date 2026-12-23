"""P4 规格第 14 节的 `MARKET_*` 新变量：默认值、覆盖、留空、非法取值、联系方式不外泄。"""

from __future__ import annotations

from pathlib import Path

import pytest

from market.config import ConfigError, load_settings

SECRET = "p4-config-test"
CONTACT = "ops-desk@example.test"


@pytest.fixture
def env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    return clean_env


def test_defaults_match_the_spec(env: pytest.MonkeyPatch) -> None:
    s = load_settings()
    assert s.p4_enabled is True
    assert (s.scorer_live, s.scorer_shadow) == ("scorer_v0_1", None)
    assert s.p4_rules_dir is None
    assert s.p4_panel_settle_s == 120
    assert (s.lsratio_interval_s, s.calendar_interval_s) == (300, 86_400)
    assert s.macro_sources == ("qqq", "bitview", "bea", "fed")
    assert s.http_contact is None


def test_overrides(env: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MARKET_P4_ENABLED": "false",
        "MARKET_SCORER_LIVE": "scorer_v1_0",
        "MARKET_SCORER_SHADOW": "scorer_v0_1",
        "MARKET_P4_RULES_DIR": "/etc/market/p4",
        "MARKET_P4_PANEL_SETTLE_S": "90",
        "MARKET_LSRATIO_INTERVAL_S": "600",
        "MARKET_CALENDAR_INTERVAL_S": "43200",
        "MARKET_MACRO_SOURCES": " bitview , bls,",
        "MARKET_HTTP_CONTACT": CONTACT,
    }.items():
        env.setenv(name, value)
    s = load_settings()
    assert s.p4_enabled is False
    assert (s.scorer_live, s.scorer_shadow) == ("scorer_v1_0", "scorer_v0_1")
    assert s.p4_rules_dir == Path("/etc/market/p4")
    assert (s.p4_panel_settle_s, s.lsratio_interval_s, s.calendar_interval_s) == (90, 600, 43_200)
    assert s.macro_sources == ("bitview", "bls")
    assert s.http_contact is not None
    assert s.http_contact.get_secret_value() == CONTACT
    assert CONTACT not in repr(s)


def test_blank_means_unset(env: pytest.MonkeyPatch) -> None:
    for name in ("MARKET_SCORER_SHADOW", "MARKET_P4_RULES_DIR", "MARKET_HTTP_CONTACT",
                 "MARKET_MACRO_SOURCES"):  # fmt: skip
        env.setenv(name, "  ")
    s = load_settings()
    assert (s.scorer_shadow, s.p4_rules_dir, s.http_contact) == (None, None, None)
    assert s.macro_sources == ()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MARKET_P4_ENABLED", "maybe"),
        ("MARKET_SCORER_LIVE", "../etc/passwd"),
        ("MARKET_SCORER_LIVE", ""),
        ("MARKET_SCORER_SHADOW", "v2"),
        ("MARKET_P4_PANEL_SETTLE_S", "-1"),
        ("MARKET_P4_PANEL_SETTLE_S", "3600"),
        ("MARKET_LSRATIO_INTERVAL_S", "0"),
        ("MARKET_CALENDAR_INTERVAL_S", "0"),
        ("MARKET_MACRO_SOURCES", "qqq,unknown"),
        ("MARKET_MACRO_SOURCES", "qqq,qqq"),
        ("MARKET_HTTP_CONTACT", "CHANGE_ME"),
    ],
)
def test_invalid_values_name_the_variable(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    env.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_shadow_must_differ_from_live(env: pytest.MonkeyPatch) -> None:
    env.setenv("MARKET_SCORER_SHADOW", "scorer_v0_1")
    with pytest.raises(ConfigError, match="MARKET_SCORER_SHADOW"):
        load_settings()
