"""链上哨兵测试的共享夹具：包内默认规则文件。"""

from __future__ import annotations

import pytest

from chain.rules.chain_sentinels import load_chain_sentinels
from sentinelkit import EngineCfg


@pytest.fixture(scope="session")
def cfg() -> EngineCfg:
    """包内默认哨兵规则 `chain_sentinels_v1.json`（不可变，可放心共享）。"""
    return load_chain_sentinels()
