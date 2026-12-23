"""squeeze 测试共享夹具。"""

from pathlib import Path

import pytest

from contract import SqueezeRules
from squeeze.rules import load_rules

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="session")
def rules() -> SqueezeRules:
    return load_rules()


@pytest.fixture(scope="session")
def contract_fixtures_dir() -> Path:
    return REPO_ROOT / "tests" / "fixtures" / "contract"
