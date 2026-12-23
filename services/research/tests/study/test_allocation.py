"""分配权重的四步：族内收缩、簇内平分、套上限、最大余数法取整。"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Mapping

import pytest

from research.errors import StudyError
from research.study._allocation import (
    Limits,
    cap_and_scale,
    round_to_total,
    share_clusters,
    shrink_to_family,
)


def _by_family(weights: Mapping[str, float], family: Mapping[str, str]) -> dict[str, float]:
    sums: defaultdict[str, float] = defaultdict(float)
    for key, value in weights.items():
        sums[family[key]] += value
    return dict(sums)


def _limits(family: Mapping[str, str], *, single: int = 20, room: int = 40) -> Limits:
    return Limits(family, dict.fromkeys(set(family.values()), room), single)


# ---------------------------------------------------------------- 族内收缩
def test_shrinking_moves_halfway_to_the_family_average() -> None:
    family = {"a": "F", "b": "F", "c": "S"}
    shrunk = shrink_to_family({"a": 0.9, "b": 0.3, "c": 0.5}, family, 0.5)
    assert shrunk == pytest.approx({"a": 0.75, "b": 0.45, "c": 0.5})


@pytest.mark.parametrize(("shrink", "expected"), [(0.0, 0.9), (1.0, 0.6)])
def test_shrink_extremes(shrink: float, expected: float) -> None:
    shrunk = shrink_to_family({"a": 0.9, "b": 0.3}, {"a": "F", "b": "F"}, shrink)
    assert shrunk["a"] == pytest.approx(expected)


# ---------------------------------------------------------------- 簇内平分
def test_a_cluster_counts_once_and_is_split_evenly() -> None:
    """簇拿到的是「一个因子的份额」，不是成员之和：复制一份因子不许让它的总权重翻倍。"""
    shared = share_clusters({"a": 0.6, "b": 0.4, "c": 0.5}, [("a", "b")])
    assert shared == pytest.approx({"a": 0.25, "b": 0.25, "c": 0.5})


def test_only_selected_members_share() -> None:
    assert share_clusters({"a": 0.6}, [("a", "x")]) == {"a": 0.6}
    assert share_clusters({"a": 0.6}, [("x", "y")]) == {"a": 0.6}


# ---------------------------------------------------------------- 上限
def test_without_binding_limits_weights_stay_proportional() -> None:
    family = {k: k for k in "abcdefgh"}
    raw = {k: 1.0 + 0.1 * i for i, k in enumerate(family)}
    scaled = cap_and_scale(raw, _limits(family), 80)
    assert math.fsum(scaled.values()) == pytest.approx(80)
    assert {round(scaled[k] / raw[k], 9) for k in raw} == {round(80 / sum(raw.values()), 9)}


def test_single_cap_spills_over_to_everyone_else() -> None:
    family = {k: k for k in "abcdef"}
    raw = {"a": 100.0} | dict.fromkeys("bcdef", 1.0)
    scaled = cap_and_scale(raw, _limits(family), 80)
    assert scaled["a"] == pytest.approx(20)
    assert [scaled[k] for k in "bcdef"] == pytest.approx([12.0] * 5)


def test_family_cap_binds_and_keeps_proportions_inside() -> None:
    family = {"a": "F", "b": "F", "c": "F", "d": "S", "e": "S", "g": "P"}
    raw = {"a": 3.0, "b": 2.0, "c": 1.0, "d": 1.0, "e": 1.0, "g": 1.0}
    scaled = cap_and_scale(raw, Limits(family, {"F": 30, "S": 40, "P": 40}, 20), 80)
    assert _by_family(scaled, family)["F"] == pytest.approx(30)
    assert [scaled[k] for k in "abc"] == pytest.approx([15, 10, 5])
    assert [scaled[k] for k in "deg"] == pytest.approx([50 / 3] * 3)


@pytest.mark.parametrize(
    ("family", "room"),
    [
        ({"a": "F", "b": "F", "c": "F"}, {"F": 40}),
        ({"a": "F", "b": "S", "c": "P"}, {"F": 40, "S": 40, "P": 40}),
        ({"a": "F", "b": "F", "c": "F", "d": "P", "e": "P"}, {"F": 40, "P": 36}),
        ({}, {}),
    ],
)
def test_too_few_factors_cannot_reach_the_total(
    family: dict[str, str], room: dict[str, int]
) -> None:
    with pytest.raises(StudyError, match="凑不满 80"):
        cap_and_scale(dict.fromkeys(family, 1.0), Limits(family, room, 20), 80)


def test_exactly_reachable_total_is_allowed() -> None:
    family = {"a": "F", "b": "F", "c": "S", "d": "S"}
    scaled = cap_and_scale({"a": 9.0, "b": 1.0, "c": 1.0, "d": 1.0}, _limits(family), 80)
    assert list(scaled.values()) == pytest.approx([20.0] * 4)


# ---------------------------------------------------------------- 取整
def test_largest_remainders_get_the_spare_points() -> None:
    family = {k: k for k in "abc"}
    rounded = round_to_total({"a": 3.6, "b": 3.3, "c": 3.1}, _limits(family), 10)
    assert rounded == {"a": 4, "b": 3, "c": 3}


def test_ties_go_to_the_earlier_factor() -> None:
    family = {k: k for k in "abc"}
    rounded = round_to_total({"b": 2.5, "a": 2.5, "c": 5.0}, _limits(family), 10)
    assert rounded == {"b": 3, "a": 2, "c": 5}


def test_rounding_never_breaks_a_family_cap() -> None:
    family = {"a": "F", "b": "F", "c": "F", "d": "S", "e": "P"}
    weights = {"a": 13.4, "b": 13.3, "c": 13.3, "d": 20.0, "e": 20.0}
    rounded = round_to_total(weights, _limits(family), 80)
    assert rounded == {"a": 14, "b": 13, "c": 13, "d": 20, "e": 20}


def test_whole_pipeline_always_lands_on_the_total_within_limits() -> None:
    rng = random.Random(11)  # noqa: S311
    reached = 0
    for _ in range(400):
        names = [f"f{i}" for i in range(rng.randint(2, 14))]
        family = {name: rng.choice("FPSVOE") for name in names}
        room = {code: rng.choice([30, 34, 36, 40]) for code in "FPSVOE"}
        limits = Limits(family, room, 20)
        raw = {name: rng.uniform(0.01, 1.5) for name in names}
        members = tuple(rng.sample(names, k=min(3, len(names))))
        shared = share_clusters(shrink_to_family(raw, family, 0.5), [members])
        try:
            scaled = cap_and_scale(shared, limits, 80)
        except StudyError:
            assert sum(min(room[c], 20 * list(family.values()).count(c)) for c in "FPSVOE") < 80
            continue
        rounded = round_to_total(scaled, limits, 80)
        reached += 1
        assert sum(rounded.values()) == 80
        assert max(rounded.values()) <= 20
        assert all(total <= room[c] for c, total in _by_family(rounded, family).items())
        assert all(abs(rounded[k] - scaled[k]) < 1 for k in names)
    assert reached > 100


def test_scale_of_the_input_does_not_matter() -> None:
    family = {k: k for k in "abcdef"}
    raw = {k: 0.3 + 0.2 * i for i, k in enumerate(family)}
    big = {k: value * 1000 for k, value in raw.items()}
    assert cap_and_scale(raw, _limits(family), 80) == pytest.approx(
        cap_and_scale(big, _limits(family), 80)
    )
