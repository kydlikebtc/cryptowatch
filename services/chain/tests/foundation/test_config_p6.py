"""P6 规格第 1.10 节的 `CHAIN_*` 新变量：默认值、覆盖、关闭、非法取值、启动日志。"""

from __future__ import annotations

import logging

import pytest

from chain.config import Settings, load_settings
from chain.errors import ConfigError


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, info in Settings.model_fields.items():
        monkeypatch.delenv(str(info.validation_alias or name), raising=False)
    monkeypatch.setenv("RELAY_INGEST_SECRET", "unit-test-relay-secret")


def test_defaults_match_the_spec() -> None:
    s = load_settings()
    assert s.watchdog_stall_s == 900
    assert s.liq_calibrate_interval_s == 86_400
    assert s.context_max_age_s == 600


def test_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAIN_WATCHDOG_STALL_S", "1200")
    monkeypatch.setenv("CHAIN_LIQ_CALIBRATE_INTERVAL_S", "3600")
    monkeypatch.setenv("CHAIN_CONTEXT_MAX_AGE_S", "300")
    s = load_settings()
    assert (s.watchdog_stall_s, s.liq_calibrate_interval_s, s.context_max_age_s) == (
        1200, 3600, 300,
    )  # fmt: skip


def test_zero_turns_the_watchdog_and_calibration_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAIN_WATCHDOG_STALL_S", "0")
    monkeypatch.setenv("CHAIN_LIQ_CALIBRATE_INTERVAL_S", "0")
    s = load_settings()
    assert (s.watchdog_stall_s, s.liq_calibrate_interval_s) == (0, 0)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CHAIN_WATCHDOG_STALL_S", "-731"),
        ("CHAIN_WATCHDOG_STALL_S", "15min"),
        ("CHAIN_LIQ_CALIBRATE_INTERVAL_S", "-731"),
        ("CHAIN_LIQ_CALIBRATE_INTERVAL_S", "daily"),
        ("CHAIN_CONTEXT_MAX_AGE_S", "0"),
        ("CHAIN_CONTEXT_MAX_AGE_S", "-731"),
    ],
)
def test_bad_values_are_reported_by_name(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize(
    "name", ["CHAIN_WATCHDOG_STALL_S", "CHAIN_LIQ_CALIBRATE_INTERVAL_S", "CHAIN_CONTEXT_MAX_AGE_S"]
)
def test_blank_numbers_are_an_error(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """留空按写错处理：既不当成 0（关闭），也不悄悄用默认值。"""
    monkeypatch.setenv(name, "")
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_config_loaded_reports_the_new_switches(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    load_settings()
    ctx = next(r.ctx for r in caplog.records if r.getMessage() == "config_loaded")  # type: ignore[attr-defined]
    assert ctx["watchdog_stall_s"] == 900
    assert ctx["liq_calibrate_interval_s"] == 86_400
    assert ctx["context_max_age_s"] == 600
