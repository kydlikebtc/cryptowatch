"""research 测试的共享夹具：内存库、录制响应目录。单测一律不连网、不读开发者本机的环境变量。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from research.storage.engine import ResearchStore, open_store

FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "p4"


@pytest.fixture(autouse=True)
def _no_research_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("RESEARCH_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def store() -> Iterator[ResearchStore]:
    """建好表的内存研究库。"""
    opened = open_store("sqlite://")
    yield opened
    opened.close()


@pytest.fixture(scope="session")
def recorded() -> Callable[[str], Any]:
    """读一份录制的真实响应：`recorded("bybit_hist/oi_1h.json")`。"""

    def load(name: str) -> Any:
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    return load
