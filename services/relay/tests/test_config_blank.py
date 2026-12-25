"""环境变量留空等同没设；管理口令例外：写了变量却是空的，要报错。"""

from __future__ import annotations

import os

import pytest

from relay.config import ConfigError, Settings, load_settings

REQUIRED = {"RELAY_CODE_PEPPER", "RELAY_INGEST_SECRET"}
ADMIN_TOKEN = "RELAY_ADMIN_TOKEN"
ALL_NAMES = sorted(f"RELAY_{name.upper()}" for name in Settings.model_fields)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [key for key in os.environ if key.upper().startswith("RELAY_")]:
        monkeypatch.delenv(name)
    for name in REQUIRED:
        monkeypatch.setenv(name, f"{name.lower()}-blank-test-0123456789abcdef")


@pytest.mark.parametrize("name", [n for n in ALL_NAMES if n not in {*REQUIRED, ADMIN_TOKEN}])
def test_blank_is_the_same_as_unset(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    unset = load_settings()
    monkeypatch.setenv(name, "")
    assert load_settings() == unset


@pytest.mark.parametrize("name", sorted({*REQUIRED, ADMIN_TOKEN}))
def test_a_blank_secret_is_still_refused(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """管理口令留空多半是漏填：不能悄悄不启用管理后台。"""
    monkeypatch.setenv(name, "")
    with pytest.raises(ConfigError, match=name):
        load_settings()
