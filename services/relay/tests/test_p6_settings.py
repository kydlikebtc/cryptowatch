"""P6 规格第 1.10 节的 `RELAY_*` 新变量：默认值、覆盖、留空、非法取值、启动日志。"""

from __future__ import annotations

import logging
import os

import pytest

from relay.config import ConfigError, load_settings

PEPPER = "config-test-pepper-0123456789abcdef"
INGEST = "config-test-ingest-0123456789abcdef"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [key for key in os.environ if key.upper().startswith("RELAY_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST)


def test_defaults_match_the_spec() -> None:
    s = load_settings()
    assert s.login_reserved_limit == 60
    assert s.ingest_access_log is False
    assert s.blocks_access_log is False


def test_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_LOGIN_RESERVED_LIMIT", "120")
    monkeypatch.setenv("RELAY_INGEST_ACCESS_LOG", "true")
    monkeypatch.setenv("RELAY_BLOCKS_ACCESS_LOG", "true")
    s = load_settings()
    assert s.login_reserved_limit == 120
    assert (s.ingest_access_log, s.blocks_access_log) == (True, True)


def test_the_reserved_limit_can_be_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """0 = 不预留：全局名额用满后谁都进不来，与加预留名额之前一样。"""
    monkeypatch.setenv("RELAY_LOGIN_RESERVED_LIMIT", "0")
    assert load_settings().login_reserved_limit == 0


def test_empty_means_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """中继的配置一律把空串当成没设置，这几个也一样。"""
    monkeypatch.setenv("RELAY_LOGIN_RESERVED_LIMIT", "")
    monkeypatch.setenv("RELAY_INGEST_ACCESS_LOG", "")
    monkeypatch.setenv("RELAY_BLOCKS_ACCESS_LOG", "")
    s = load_settings()
    assert (s.login_reserved_limit, s.ingest_access_log, s.blocks_access_log) == (60, False, False)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RELAY_LOGIN_RESERVED_LIMIT", "-1"),
        ("RELAY_LOGIN_RESERVED_LIMIT", "many"),
        ("RELAY_INGEST_ACCESS_LOG", "maybe"),
        ("RELAY_BLOCKS_ACCESS_LOG", "maybe"),
    ],
)
def test_invalid_values_name_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_config_loaded_reports_the_limits_without_secrets(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    load_settings()
    ctx = next(r.ctx for r in caplog.records if r.getMessage() == "config_loaded")  # type: ignore[attr-defined]
    assert (ctx["login_global_limit"], ctx["login_reserved_limit"]) == (300, 60)
    assert (ctx["ingest_access_log"], ctx["blocks_access_log"]) == (False, False)
    assert PEPPER not in repr(ctx)
    assert INGEST not in repr(ctx)
