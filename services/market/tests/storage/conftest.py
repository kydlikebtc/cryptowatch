"""存储测试的共享夹具：内存库仓储。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from market.storage.repo import MarketRepo, open_repo


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://", book_keep=3)
    yield store
    store.close()
