"""研究测试的共享夹具：定权用的合成世界建一次、定权跑一次，各测试各拿一份复制品。"""

from __future__ import annotations

from pathlib import Path

import pytest

from quant.series import DAY_MS
from research.commands import CommandContext, FitScorerArgs
from research.study.fit import run_fit_scorer

from . import fit_world as f
from . import study_world as w

NOW = f.END + DAY_MS


@pytest.fixture(scope="session")
def fit_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """埋了真信号的研究库文件。"""
    bars = f.market()
    return f.build_file(tmp_path_factory.mktemp("fit") / "s.db", bars, f.panel(bars))


@pytest.fixture(scope="session")
def fake_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """同一个世界，只是留出集的行情与面板全换成极端假数据。"""
    bars = f.market()
    broken = w.tampered(bars, f.SPLIT.holdout_from_ms)
    rows = f.flipped_holdout(f.panel(bars))
    return f.build_file(tmp_path_factory.mktemp("fake") / "s.db", broken, rows)


@pytest.fixture(scope="session")
def fitted(fit_db: Path, tmp_path_factory: pytest.TempPathFactory) -> CommandContext:
    """已经跑过一次定权的环境；只读，不许在上面再跑命令。"""
    ctx = w.context(fit_db, tmp_path_factory.mktemp("fitted"), NOW)
    run_fit_scorer(ctx, FitScorerArgs(f.PANEL_ID, f.VERSION))
    return ctx


@pytest.fixture
def fit_ctx(fit_db: Path, tmp_path: Path) -> CommandContext:
    """一份还没跑过任何命令的环境。"""
    return w.context(fit_db, tmp_path, NOW)


@pytest.fixture(scope="session")
def new_scorer(fitted: CommandContext) -> Path:
    """定权产出的规则文件。"""
    (path,) = fitted.settings.runs_dir.glob(f"fit-*/{f.VERSION}.json")
    return path
