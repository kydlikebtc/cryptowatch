"""结构口径对照的各档取值：现状一份，四处开关各自单独拨动、逐档一份规则。

每一档只动一处开关，其余保持默认，这样和现状的差别只可能来自它。箱体的单边走势上限对 4H 与 1H
取同一个值。档位是跑之前就定死的，不按结果增删。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from market.rules.structure_model import StructureRules

__all__ = ["DRIFT_TIERS", "GAP_TIERS", "SWITCHES", "Switch", "SwitchId", "Variant", "variants"]

SwitchId = Literal[
    "track_with_new_box", "count_from_next_bar", "max_drift_ratio", "min_gap_bars"
]  # fmt: skip

DRIFT_TIERS: Final = (0.9, 0.8, 0.7, 0.6, 0.5)
"""单边走势上限的各档：净位移占箱宽的比例，越小排除得越多。"""
GAP_TIERS: Final = (2, 3, 4, 6, 12)
"""背离两个极值之间最小根数的各档。"""


@dataclass(frozen=True, slots=True)
class Switch:
    """一处口径开关。

    Attributes:
        id / section: 规则文件里的键名与所在的节。
        title: 一句话说它改什么。
        default: 现状的写法。
        judged: 用哪几条哨兵规则的事件表现来判断它（这几条的事件因它而变得最直接）。
    """

    id: SwitchId
    section: str
    title: str
    default: str
    judged: tuple[str, ...]


SWITCHES: Final[Mapping[SwitchId, Switch]] = {
    "track_with_new_box": Switch(
        "track_with_new_box", "breakout", "新箱体成立后继续跟踪旧破位", "false",
        ("target_hit", "breakout_failed"),
    ),
    "count_from_next_bar": Switch(
        "count_from_next_bar", "breakout", "到达目标从破位的下一根 K 线数起", "false",
        ("target_hit",),
    ),
    "max_drift_ratio": Switch(
        "max_drift_ratio", "range.timeframes.*", "单边走势不成箱（净位移 ÷ 箱宽的上限）", "null",
        ("box_breakout", "breakout_failed"),
    ),
    "min_gap_bars": Switch(
        "min_gap_bars", "divergence", "背离两个极值之间的最小根数", "1",
        ("cvd_divergence", "divergence_confirmed"),
    ),
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Variant:
    """一档口径。`switch` 为 None 即现状（四处开关都是默认值）。"""

    switch: SwitchId | None
    value: str
    rules: StructureRules

    @property
    def label(self) -> str:
        """表格里的写法。"""
        return "现状" if self.switch is None else f"{self.switch} = {self.value}"


def _with(base: StructureRules, switch: SwitchId | None, value: Any) -> StructureRules:
    """只拨动一处开关；重新走一遍校验，规则版本随之重算（`model_copy` 不会）。"""
    raw = base.model_dump()
    raw["breakout"].update(track_with_new_box=False, count_from_next_bar=False)
    raw["divergence"]["min_gap_bars"] = 1
    for frame in raw["range"]["timeframes"].values():
        frame["max_drift_ratio"] = value if switch == "max_drift_ratio" else None
    if switch in ("track_with_new_box", "count_from_next_bar"):
        raw["breakout"][switch] = value
    if switch == "min_gap_bars":
        raw["divergence"]["min_gap_bars"] = value
    return StructureRules.model_validate(raw)


def variants(base: StructureRules) -> tuple[Variant, ...]:
    """全部档位，第一个是现状。`base` 里已经打开的开关先还原，免得「现状」不是现状。"""
    settings: tuple[tuple[SwitchId | None, Any, str], ...] = (
        (None, None, ""),
        ("track_with_new_box", True, "true"),
        ("count_from_next_bar", True, "true"),
        *(("max_drift_ratio", tier, f"{tier:g}") for tier in DRIFT_TIERS),
        *(("min_gap_bars", tier, str(tier)) for tier in GAP_TIERS),
    )  # fmt: skip
    return tuple(Variant(name, text, _with(base, name, value)) for name, value, text in settings)
