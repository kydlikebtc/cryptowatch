"""把入选因子的 ICIR 变成整数权重（P4 规格 5.3 第 2–4 步）。都是纯函数，不看行情也不看面板。

顺序固定：向族内等权收缩 → 相关簇内平分 → 按上限放缩到合计 → 最大余数法取整。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Final

from research.errors import StudyError

__all__ = ["Limits", "cap_and_scale", "round_to_total", "share_clusters", "shrink_to_family"]

_HALVINGS: Final = 100
_NOISE_DIGITS: Final = 9
"""取整前先抹掉的浮点噪声位数，免得 19.999999999999996 被当成 19。"""

Weights = Mapping[str, float]


@dataclass(frozen=True, slots=True)
class Limits:
    """权重上限。

    Attributes:
        family: 因子 → 族。
        room: 族 → 核心层在这一族里最多能占多少（族上限扣掉卫星层已占的）。
        single: 单因子上限。
    """

    family: Mapping[str, str]
    room: Mapping[str, int]
    single: int


def _families(names: Sequence[str], family: Mapping[str, str]) -> dict[str, list[str]]:
    groups: defaultdict[str, list[str]] = defaultdict(list)
    for name in names:
        groups[family[name]].append(name)
    return dict(groups)


def shrink_to_family(
    weights: Weights, family: Mapping[str, str], shrink: float
) -> dict[str, float]:
    """向族内平均收缩 `shrink`（0 不动，1 完全等权）；每族的合计不变。"""
    average: dict[str, float] = {}
    for members in _families(tuple(weights), family).values():
        mean = math.fsum(weights[name] for name in members) / len(members)
        average |= dict.fromkeys(members, mean)
    return {k: (1 - shrink) * value + shrink * average[k] for k, value in weights.items()}


def share_clusters(weights: Weights, clusters: Sequence[Sequence[str]]) -> dict[str, float]:
    """同一相关簇只算「一个因子」：成员的平均权重再平分给各成员。

    不能按成员之和平分：那样把一个因子换个名字再放一遍，同一条信息的总权重就翻倍了。
    只在入选的成员之间分；没入选的不占份额。
    """
    shared = dict(weights)
    for cluster in clusters:
        members = [name for name in cluster if name in weights]
        if members:
            total = math.fsum(weights[name] for name in members)
            shared |= dict.fromkeys(members, total / len(members) ** 2)
    return shared


def _level(
    filled: Callable[[float], dict[str, float]], total: float, top: float
) -> dict[str, float]:
    """找一个放缩倍数，让 `filled(倍数)` 的合计等于 `total`；合计随倍数单调不减。"""
    low, high = 0.0, top
    for _ in range(_HALVINGS):
        middle = (low + high) / 2
        if math.fsum(filled(middle).values()) < total:
            low = middle
        else:
            high = middle
    return filled(high)


def cap_and_scale(weights: Weights, limits: Limits, total: int) -> dict[str, float]:
    """按比例放大到合计 `total`；碰到单因子或单族上限的停在上限，差额由其余因子按比例补。

    Args:
        weights: 取值全部为正。

    Raises:
        StudyError: 全部顶到上限也凑不满。
    """
    groups = _families(tuple(weights), limits.family)
    reachable = sum(min(limits.room[c], limits.single * len(g)) for c, g in groups.items())
    if reachable < total:
        raise StudyError(
            f"入选的 {len(weights)} 个因子受单因子 {limits.single}、单族上限限制，"
            f"最多凑到 {reachable} 分，凑不满 {total}"
        )
    top = limits.single / min(weights.values())

    def capped(scale: float, names: Sequence[str]) -> dict[str, float]:
        return {name: min(limits.single, scale * weights[name]) for name in names}

    def filled(scale: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for code, names in groups.items():
            part = capped(scale, names)
            if math.fsum(part.values()) > limits.room[code]:
                part = _level(partial(capped, names=names), limits.room[code], scale)
            out |= part
        return out

    found = _level(filled, total, top)
    return {name: found[name] for name in weights}


def round_to_total(weights: Weights, limits: Limits, total: int) -> dict[str, int]:
    """最大余数法取整到合计 `total`；余数相同的，先给排在前面的。取整后仍不超过两种上限。

    Args:
        weights: `cap_and_scale` 的结果。
    """
    exact = {name: round(value, _NOISE_DIGITS) for name, value in weights.items()}
    points = {name: math.floor(value) for name, value in exact.items()}
    spare = total - sum(points.values())
    order = sorted(exact, key=lambda name: points[name] - exact[name])
    for name in order:
        code = limits.family[name]
        used = sum(points[other] for other in points if limits.family[other] == code)
        if spare > 0 and points[name] < limits.single and used < limits.room[code]:
            points[name] += 1
            spare -= 1
    if spare:  # pragma: no cover - cap_and_scale 的结果一定取得整；留着防调用方传错
        raise StudyError(f"取整后还差 {spare} 分")
    return points
