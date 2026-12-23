"""market 测试的共享夹具。单测一律不连网、不读开发者本机的环境变量。"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MARKET_ENV_PREFIXES = ("MARKET_", "RELAY_INGEST_", "NOTIFY_")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """清掉所有 MARKET_* / RELAY_INGEST_* / NOTIFY_* 变量并切到临时目录。"""
    import os

    for name in list(os.environ):
        if name.startswith(MARKET_ENV_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return monkeypatch


@pytest.fixture(scope="session")
def market_fixtures_dir() -> Path:
    """录制的交易所响应：`tests/fixtures/market/<venue>/`。"""
    return REPO_ROOT / "tests" / "fixtures" / "market"
