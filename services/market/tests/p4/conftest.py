"""P4 接线测试的共享夹具。单测一律不连网、不读开发者本机的环境变量。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from market.p4.storage import P4Store, open_p4_store
from market.rules import MarketRules, load_rules
from market.rules.p2 import load_structure_rules
from market.rules.structure_model import StructureRules
from market.storage.repo import MarketRepo, open_repo

from .helpers import SYMBOL, T0


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


@pytest.fixture
def store(repo: MarketRepo) -> P4Store:
    return open_p4_store(repo, SYMBOL, T0)


@pytest.fixture(scope="session")
def market_rules() -> MarketRules:
    return load_rules()


@pytest.fixture(scope="session")
def structure_rules() -> StructureRules:
    return load_structure_rules()
