"""哨兵测试的共享夹具：包内默认规则文件。"""

from __future__ import annotations

import pytest

from market.rules.p2 import load_sentinel_rules
from market.sentinel.types import EngineCfg


@pytest.fixture(scope="session")
def cfg() -> EngineCfg:
    """包内默认哨兵规则 `sentinels_v1.json`（不可变，可放心共享）。"""
    return load_sentinel_rules()
