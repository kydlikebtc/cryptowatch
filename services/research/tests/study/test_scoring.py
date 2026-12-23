"""给面板打分、按历史分数定分档、读写规则文件。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path

import pytest

from quant.factors.panel import PanelRow
from quant.factors.spec import load_factor_set
from quant.rules import config_hash, read_rules
from quant.scorer.model import load_scorer
from quant.series import HOUR_MS
from research.errors import ResearchError, StudyError
from research.study._rules_file import dump_rules, read_scorer, write_scorer
from research.study._scoring import quantile_bands, score_panel

from .synthetic import STEP, T0, cell

FACTORS = load_factor_set()
LOADED = load_scorer("scorer_v0_1", FACTORS)
BASE = LOADED.rules
PCTILES = (10, 30, 70, 90)


def row(ts_ms: int, norm: float | None, *, official: bool = True) -> PanelRow:
    """全部数值因子取同一个值；类别因子缺数据。"""
    values = tuple(
        cell(spec.id, ts_ms, None if spec.categories else norm) for spec in FACTORS.factors
    )
    return PanelRow("BTC", ts_ms, official, FACTORS.factor_set_version, values)


# ---------------------------------------------------------------- 打分
def test_scores_follow_the_rows_and_skip_previews() -> None:
    rows = [row(T0, 1.0), row(T0 + HOUR_MS, 1.0, official=False), row(T0 + STEP, None)]
    scores = score_panel(rows, LOADED, FACTORS)
    assert [score.ts_ms for score in scores] == [T0, T0 + STEP]
    assert scores[0].score is not None
    assert scores[1].score is None


def test_a_panel_without_scored_factors_is_refused() -> None:
    whole = row(T0, 1.0)
    partial = PanelRow("BTC", T0, True, FACTORS.factor_set_version, whole.values[1:])
    with pytest.raises(StudyError, match="打不了分"):
        score_panel([partial], LOADED, FACTORS)


# ---------------------------------------------------------------- 分档
def _edges(scores: Sequence[int], min_cells: int = 10) -> list[tuple[int, int]] | None:
    bands = quantile_bands(scores, BASE.bands, PCTILES, min_cells)
    return None if bands is None else [(b.min_score, b.max_score) for b in bands]


def test_bands_take_the_quantiles_of_past_scores() -> None:
    assert _edges(list(range(-50, 51))) == [(-100, -40), (-39, -20), (-19, 19), (20, 39), (40, 100)]
    bands = quantile_bands(list(range(-50, 51)), BASE.bands, PCTILES, 10)
    assert bands is not None
    assert [(b.code, b.label) for b in bands] == [(b.code, b.label) for b in BASE.bands]


def test_bands_need_enough_scores() -> None:
    assert _edges(list(range(9))) is None
    assert _edges([]) is None


@pytest.mark.parametrize("scores", [[0] * 50, [0] * 45 + [80] * 5, [-1, 0, 1] * 20])
def test_bands_that_would_be_empty_are_not_forced(scores: list[int]) -> None:
    assert _edges(scores) is None


def test_extreme_distributions_stay_inside_the_scale() -> None:
    scores = [-100] * 15 + list(range(-60, 61)) + [100] * 15
    edges = _edges(scores)
    assert edges is not None
    assert (edges[0][0], edges[-1][1]) == (-100, 100)
    assert all(low <= high for low, high in edges)
    assert all(b[0] == a[1] + 1 for a, b in pairwise(edges))


# ---------------------------------------------------------------- 规则文件
def test_written_rules_load_the_way_production_loads_them(tmp_path: Path) -> None:
    rules = BASE.model_copy(update={"scorer_version": "scorer_v0_9"})
    path = tmp_path / "scorer_v0_9.json"
    written = write_scorer(path, dump_rules(rules), FACTORS)
    assert load_scorer("scorer_v0_9", FACTORS, rules_dir=tmp_path) == written
    data, again = read_scorer(path, FACTORS)
    assert (again, config_hash(data)) == (written, written.config_hash)
    assert '"cat_map": null' not in path.read_text(encoding="utf-8")


def test_dumping_the_packaged_file_keeps_its_content() -> None:
    raw = read_rules("scorer_v0_1.json")
    assert json.loads(json.dumps(dump_rules(BASE))) == raw


def test_invalid_rules_are_never_written(tmp_path: Path) -> None:
    broken = dump_rules(BASE) | {"min_coverage": 7}
    with pytest.raises(StudyError, match="评分规则"):
        write_scorer(tmp_path / "x.json", broken, FACTORS)
    assert not list(tmp_path.iterdir())


def test_unreadable_rules_are_a_study_error(tmp_path: Path) -> None:
    with pytest.raises(StudyError, match="评分规则"):
        read_scorer(tmp_path / "none.json", FACTORS)


def test_a_full_disk_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ResearchError, match="写文件失败"):
        write_scorer(tmp_path / "no" / "dir.json", dump_rules(BASE), FACTORS)
