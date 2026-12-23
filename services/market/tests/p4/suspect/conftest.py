"""疑似拐点任务测试的夹具：一套设置与一套「行情 + P2 状态 + 任务」。"""

from __future__ import annotations

import pytest

from market.config import Settings
from market.p4.storage import P4Store
from market.rules.structure_model import StructureRules
from market.storage.repo import MarketRepo

from .rig import Rig


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("RELAY_INGEST_URL", "http://relay.test")
    return Settings()


@pytest.fixture
def rig(
    repo: MarketRepo, store: P4Store, settings: Settings, structure_rules: StructureRules
) -> Rig:
    return Rig(repo, store, settings, structure_rules)
