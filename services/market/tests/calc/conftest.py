"""calc 测试的共享夹具：默认规则表。"""

from __future__ import annotations

import pytest

from market.rules import MarketRules, load_rules


@pytest.fixture(scope="session")
def rules() -> MarketRules:
    """包内默认规则 `v1.json`。"""
    return load_rules()
