"""P6 规格第 1.10 节的 `SQUEEZE_*` 新变量：默认值、覆盖、关闭、非法取值、启动日志。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from squeeze.config import ConfigError, load_settings

SECRET = "s3cret-for-test"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in [key for key in os.environ if key.startswith(("SQUEEZE_", "RELAY_INGEST_"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RELAY_INGEST_SECRET", SECRET)
    monkeypatch.chdir(tmp_path)


def test_defaults_match_the_spec() -> None:
    s = load_settings()
    assert s.watchdog_stall_s == 3600
    assert (s.inputs_interval_s, s.inputs_days) == (3600, 180)


def test_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQUEEZE_WATCHDOG_STALL_S", "7200")
    monkeypatch.setenv("SQUEEZE_INPUTS_INTERVAL_S", "1800")
    monkeypatch.setenv("SQUEEZE_INPUTS_DAYS", "30")
    s = load_settings()
    assert (s.watchdog_stall_s, s.inputs_interval_s, s.inputs_days) == (7200, 1800, 30)


def test_zero_turns_the_watchdog_and_input_archive_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SQUEEZE_WATCHDOG_STALL_S", "0")
    monkeypatch.setenv("SQUEEZE_INPUTS_INTERVAL_S", "0")
    s = load_settings()
    assert (s.watchdog_stall_s, s.inputs_interval_s) == (0, 0)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SQUEEZE_WATCHDOG_STALL_S", "-1"),
        ("SQUEEZE_WATCHDOG_STALL_S", "1h"),
        ("SQUEEZE_INPUTS_INTERVAL_S", "-1"),
        ("SQUEEZE_INPUTS_DAYS", "0"),
        ("SQUEEZE_INPUTS_DAYS", "inf"),
    ],
)
def test_invalid_values_name_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


@pytest.mark.parametrize(
    "name", ["SQUEEZE_WATCHDOG_STALL_S", "SQUEEZE_INPUTS_INTERVAL_S", "SQUEEZE_INPUTS_DAYS"]
)
def test_blank_numbers_are_an_error(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """留空按写错处理：既不当成 0（关闭），也不悄悄用默认值。"""
    monkeypatch.setenv(name, "")
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_config_loaded_reports_the_switches_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SQUEEZE_HTTP_PROXY", "http://user:hunter2@127.0.0.1:9")
    caplog.set_level(logging.INFO)
    load_settings()
    ctx = next(r.ctx for r in caplog.records if r.getMessage() == "config_loaded")  # type: ignore[attr-defined]
    assert ctx["interval_s"] == 600
    assert ctx["proxy"] is True
    assert ctx["watchdog_stall_s"] == 3600
    assert (ctx["inputs_interval_s"], ctx["inputs_days"]) == (3600, 180)
    assert "hunter2" not in repr(ctx)
    assert SECRET not in repr(ctx)
