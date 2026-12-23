"""契约测试共享夹具。"""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return REPO_ROOT / "tests" / "fixtures" / "contract"


@pytest.fixture(scope="session")
def schema_dir() -> Path:
    return REPO_ROOT / "packages" / "contract" / "schema"
