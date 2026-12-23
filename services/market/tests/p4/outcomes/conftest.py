"""事后表现任务测试的夹具：一套设置与一套「任务 + 依赖」。"""

from __future__ import annotations

import pytest

from market.config import Settings
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo

from .rig import Rig


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("RELAY_INGEST_URL", "http://relay.test")
    return Settings()


@pytest.fixture
def rig(repo: MarketRepo, store: P4Store, settings: Settings) -> Rig:
    return Rig(repo, store, settings)
