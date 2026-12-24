"""事件研究的统计口径：读入、分组、顺向换算、有效样本与基准差，以及区间在扎堆样本上的覆盖率。"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from statistics import variance
from typing import Literal

import pytest

from quant.exchange import encode_event
from quant.labels import Label
from quant.outcomes import OutcomeEvent
from quant.series import HOUR_MS
from research.errors import StudyError
from research.study._event_edge import edge_test, with_edge_fdr
from research.study.events import EventStudy, Tercile, load_events, study_events

from .synthetic import STEP, T0, label, overlapping_returns


def event(i: int, ts_ms: int, direction: Literal[1, -1, 0] = 1, **changes: object) -> OutcomeEvent:
    base = OutcomeEvent(f"e{i:04d}", "box_break", "v1", "price", direction, "A", ts_ms, 100.0,
                        "replay")  # fmt: skip
    return replace(base, **changes)  # type: ignore[arg-type]


def _grid(rets: Sequence[float], window_h: int = 24) -> dict[int, list[Label]]:
    return {window_h: [label(T0 + i * STEP, ret, window_h) for i, ret in enumerate(rets)]}


def _one(
    events: Sequence[OutcomeEvent], rets: Sequence[float], base: Sequence[float]
) -> EventStudy:
    labels = {(e.event_id, 24): label(e.ts_ms, r) for e, r in zip(events, rets, strict=True)}
    (study,) = study_events(events, labels, _grid(base), (24,), "dev")
    return study


# ---------------------------------------------------------------- 读入


def _write(path: Path, lines: Sequence[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_load_orders_events_and_drops_system_ones(tmp_path: Path) -> None:
    rows = [event(2, T0 + 5), event(1, T0 + 5), event(3, T0), event(4, T0 + 1, cat="system")]
    path = _write(tmp_path / "events.jsonl", [encode_event(row) for row in rows])
    assert [e.event_id for e in load_events(path)] == ["e0003", "e0001", "e0002"]


def test_load_names_the_offending_line(tmp_path: Path) -> None:
    good = encode_event(event(1, T0))
    with pytest.raises(StudyError, match="第 2 行"):
        load_events(_write(tmp_path / "bad.jsonl", [good, '{"event_id": 1}']))
    with pytest.raises(StudyError, match="重复"):
        load_events(_write(tmp_path / "twice.jsonl", [good, good]))
    with pytest.raises(StudyError, match="读不到"):
        load_events(tmp_path / "none.jsonl")
    (tmp_path / "binary.jsonl").write_bytes(b"\xff\xfe")
    with pytest.raises(StudyError, match="读不到"):
        load_events(tmp_path / "binary.jsonl")


# ---------------------------------------------------------------- 统计口径


def test_numbers_match_a_hand_calculation() -> None:
    events = [event(i, T0 + i * 24 * HOUR_MS) for i in range(40)]
    rets = [2.0 if i % 4 else -1.0 for i in range(40)]
    study = _one(events, rets, [0.5, 1.5, 1.0])
    assert (study.n, study.n_eff, study.segment, study.tercile) == (40, 40, "dev", None)
    assert study.win_rate_pct == 75
    assert study.avg_ret_pct == pytest.approx(1.25)
    assert study.med_ret_pct == 2
    assert study.edge_pct == pytest.approx(0.25)
    assert study.cluster_share_pct == 0
    assert study.ci_low_pct is not None
    assert study.ci_high_pct is not None
    assert study.ci_low_pct < 75 < study.ci_high_pct


def test_bearish_events_are_scored_in_their_own_direction() -> None:
    events = [event(i, T0 + i * 24 * HOUR_MS, -1) for i in range(30)]
    study = _one(events, [-2.0] * 30, [-0.5] * 5)
    assert study.win_rate_pct == 100
    assert study.avg_ret_pct == 2
    assert study.edge_pct == pytest.approx(1.5), "跌势里做空的基准本来就赚 0.5"
    assert study.avg_mfe_pct == 3
    assert study.avg_mae_pct == -1


def test_edge_of_bearish_events_is_tested_against_the_same_direction() -> None:
    """做空事件的检验必须把事件与基准一起换成顺向：只换一边，跌势里人人都有「优势」。"""
    events = [event(i, T0 + i * 24 * HOUR_MS, -1) for i in range(40)]
    rets, base = [-2.0, 0.0] * 20, [-1.5, 0.5] * 120
    study = _one(events, rets, base)
    assert study.edge_pct == pytest.approx(0.5)
    assert study.edge_t == pytest.approx(0.5 / (variance(rets) / 40 + variance(base) / 40) ** 0.5)


def test_clustered_events_do_not_count_as_independent() -> None:
    events = [event(i, T0 + i * 6 * HOUR_MS) for i in range(40)]
    study = _one(events, [1.0] * 40, [0.0])
    assert study.n == 40
    assert study.n_eff == 10
    assert study.cluster_share_pct == 100


def test_edge_test_matches_a_hand_calculation_and_uses_effective_counts() -> None:
    rets, base = [2.0, 0.0] * 20, [1.0, -1.0] * 120
    got = edge_test(rets, 40, base, 24, 30)
    assert got is not None
    se = (variance(rets) / 40 + variance(base) / 40) ** 0.5  # 基准 240 格、每 6 格一个有效样本
    assert got[0] == pytest.approx(1.0 / se)
    assert got[1] == pytest.approx(math.erfc(got[0] / math.sqrt(2)))
    crowded = edge_test(rets, 30, base, 24, 30)
    assert crowded is not None
    assert crowded[0] < got[0], "事件扎堆，同样的差就没那么可信"


@pytest.mark.parametrize(("n_eff", "cells"), [(29, 240), (40, 179)])
def test_edge_needs_enough_events_and_enough_baseline(n_eff: int, cells: int) -> None:
    base = [float(i % 5) for i in range(cells)]
    assert edge_test([1.0, 2.0] * 20, n_eff, base, 24, 30) is None


def test_edge_without_dispersion_gets_no_verdict() -> None:
    assert edge_test([1.0] * 40, 40, [0.0] * 240, 24, 30) is None


def test_edge_fdr_covers_every_tested_group_and_nothing_else() -> None:
    events = [event(i, T0 + i * 24 * HOUR_MS) for i in range(40)]
    base = _one(events, [0.1 * (i % 3) for i in range(40)], [float(i % 2) for i in range(240)])
    assert base.edge_p is not None
    assert (base.edge_q, base.edge_fdr_pass) == (None, False)
    studies = [replace(base, edge_p=p) for p in (0.001, 0.04, None, 0.9)]
    judged = with_edge_fdr(studies, 0.1)
    assert [s.edge_q for s in judged] == [
        pytest.approx(0.003), pytest.approx(0.06), None, pytest.approx(0.9),
    ]  # fmt: skip
    assert [s.edge_fdr_pass for s in judged] == [True, True, False, False]


def test_too_few_samples_give_counts_only() -> None:
    events = [event(i, T0 + i * 12 * HOUR_MS) for i in range(29)]
    study = _one(events, [1.0] * 29, [0.0])
    assert (study.n, study.n_eff) == (29, 15)
    numbers = (study.win_rate_pct, study.ci_low_pct, study.avg_ret_pct, study.med_ret_pct,
               study.avg_mfe_pct, study.edge_pct, study.cluster_share_pct)  # fmt: skip
    assert numbers == (None,) * 7


def test_undirected_events_only_get_amplitude() -> None:
    events = [event(i, T0 + i * 24 * HOUR_MS, 0) for i in range(30)]
    study = _one(events, [1.0] * 30, [0.0])
    assert study.avg_mfe_pct == 2
    assert (study.win_rate_pct, study.avg_ret_pct, study.edge_pct) == (None, None, None)


def test_groups_keep_versions_severities_and_directions_apart() -> None:
    events = [event(0, T0), event(1, T0, rule_version="v2"), event(2, T0, severity="B"),
              event(3, T0, -1)]  # fmt: skip
    studies = study_events(events, {}, {}, (4, 24), "holdout")
    keys = {(s.rule_version, s.severity, s.dir, s.window_h) for s in studies}
    assert len(studies) == len(keys) == 8
    assert {(s.n, s.n_eff, s.segment) for s in studies} == {(0, 0, "holdout")}


def test_live_and_replay_are_never_pooled() -> None:
    with pytest.raises(StudyError, match="live"):
        study_events([event(0, T0), event(1, T0, source="live")], {}, {}, (24,), "dev")
    assert study_events([], {}, {}, (24,), "dev") == ()


def test_terciles_split_groups_and_ignore_unassigned_events() -> None:
    events = [event(i, T0 + i * 24 * HOUR_MS) for i in range(100)]
    names: tuple[Tercile, ...] = ("low", "mid", "high")
    terciles = {e.event_id: names[i % 3] for i, e in enumerate(events) if i < 93}
    by_id = {e.event_id: i % 3 - 1.0 for i, e in enumerate(events)}
    labels = {(key, 24): label(T0, ret) for key, ret in by_id.items()}
    studies = study_events(events, labels, _grid([0.0]), (24,), "dev", terciles)
    assert [(s.tercile, s.n, s.avg_ret_pct) for s in studies] == [
        ("low", 31, -1), ("mid", 31, 0), ("high", 31, 1)
    ]  # fmt: skip


def test_interval_stays_honest_when_noise_events_cluster() -> None:
    """300 组没有任何优势、又成簇触发的事件：95% 区间排除 50% 的比例不应明显超过 5%。"""
    rng = random.Random(21)  # noqa: S311
    misses = 0
    for _ in range(300):
        rets = overlapping_returns(rng, 1500, 6)
        starts = sorted(rng.sample(range(0, 1480, 10), 50))
        cells = [start + k for start in starts for k in range(3)]
        events = [event(i, T0 + cell * STEP) for i, cell in enumerate(cells)]
        study = _one(events, [rets[cell] for cell in cells], [0.0])
        assert study.n == 150
        assert study.n_eff <= 60
        assert study.ci_low_pct is not None
        assert study.ci_high_pct is not None
        misses += not study.ci_low_pct <= 50 <= study.ci_high_pct
    assert misses / 300 <= 0.085
