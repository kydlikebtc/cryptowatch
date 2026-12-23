"""存储测试的夹具：同一组语义断言跑在三种后端上（内存假实现、内存库、文件库）。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from chain.ports import ChainStore
from chain.storage import open_store
from chain.storage.repo import ChainRepo
from chain.testing import MemoryChainStore


@pytest.fixture(params=["fake", "memory", "file"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ChainStore]:
    """`chain.testing` 的假实现与真实现必须语义一致，所以三种都跑。"""
    if request.param == "fake":
        yield MemoryChainStore()
        return
    url = "sqlite://" if request.param == "memory" else f"sqlite:///{tmp_path / 'chain.db'}"
    opened = open_store(url)
    yield opened
    opened.close()


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ChainRepo]:
    """只针对真实现的断言用它（文件库）。"""
    opened = open_store(f"sqlite:///{tmp_path / 'chain.db'}")
    assert isinstance(opened, ChainRepo)
    yield opened
    opened.close()
