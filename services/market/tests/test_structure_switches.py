"""结构口径的四处开关：默认等于现状、动一处就换规则版本、写错的值启动时就报。"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from importlib import resources
from typing import Any

import pytest

from market.rules import RulesError
from market.rules.p2 import (
    DEFAULT_STRUCTURE_RULES_FILE,
    load_structure_rules,
    parse_structure_rules,
)
from market.rules.structure_model import StructureRules

Raw = dict[str, Any]
BASE = "structure-rules-v1"


def _raw() -> Raw:
    text = resources.files("market.rules").joinpath(DEFAULT_STRUCTURE_RULES_FILE).read_text("utf-8")
    data: Raw = json.loads(text)
    return data


def _parsed(change: Callable[[Raw], object]) -> StructureRules:
    raw = copy.deepcopy(_raw())
    change(raw)
    return parse_structure_rules(json.dumps(raw))


def _breakout(**changes: Any) -> Callable[[Raw], object]:
    return lambda raw: raw["breakout"].update(changes)


def _divergence(**changes: Any) -> Callable[[Raw], object]:
    return lambda raw: raw["divergence"].update(changes)


def _drift(timeframe: str, value: float | None) -> Callable[[Raw], object]:
    return lambda raw: raw["range"]["timeframes"][timeframe].update(max_drift_ratio=value)


SWITCHES: tuple[tuple[Callable[[Raw], object], str], ...] = (
    (_breakout(track_with_new_box=True), f"{BASE}+new_box"),
    (_breakout(count_from_next_bar=True), f"{BASE}+next_bar"),
    (_drift("4h", 0.6), f"{BASE}+drift_4h_0.6"),
    (_drift("1h", 0.75), f"{BASE}+drift_1h_0.75"),
    (_divergence(min_gap_bars=4), f"{BASE}+gap_4"),
)


# ---------------------------------------------------------------- 默认 = 现状
def test_every_switch_is_off_by_default_and_written_out_in_the_file() -> None:
    rules = load_structure_rules()
    assert rules.rule_version == BASE
    assert rules.breakout.track_with_new_box is False
    assert rules.breakout.count_from_next_bar is False
    assert [tf.max_drift_ratio for tf in rules.range.timeframes.values()] == [None, None]
    assert rules.divergence.min_gap_bars == 1

    raw = _raw()  # 键都写在文件里：要改口径的人在一处就能看全，不用翻代码
    assert raw["breakout"]["track_with_new_box"] is False
    assert raw["breakout"]["count_from_next_bar"] is False
    assert raw["divergence"]["min_gap_bars"] == 1
    assert all("max_drift_ratio" in tf for tf in raw["range"]["timeframes"].values())


def test_a_rules_file_written_before_the_switches_still_loads_unchanged() -> None:
    def drop(raw: Raw) -> None:
        del raw["breakout"]["track_with_new_box"], raw["breakout"]["count_from_next_bar"]
        del raw["divergence"]["min_gap_bars"]
        for frame in raw["range"]["timeframes"].values():
            del frame["max_drift_ratio"]

    assert _parsed(drop) == load_structure_rules()


# ---------------------------------------------------------------- 版本
@pytest.mark.parametrize(("change", "version"), SWITCHES)
def test_any_switch_changes_the_rule_version(change: Callable[[Raw], object], version: str) -> None:
    assert _parsed(change).rule_version == version


def test_different_settings_never_share_a_version() -> None:
    def everything(raw: Raw) -> None:
        for change, _ in SWITCHES:
            change(raw)

    versions = [
        *(_parsed(change).rule_version for change, _ in SWITCHES),
        _parsed(_divergence(min_gap_bars=5)).rule_version,
        _parsed(_drift("4h", 0.61)).rule_version,
        _parsed(everything).rule_version,
        load_structure_rules().rule_version,
    ]
    assert len(set(versions)) == len(versions)
    assert _parsed(everything).rule_version == (
        f"{BASE}+new_box+next_bar+drift_4h_0.6+drift_1h_0.75+gap_4"
    )


def test_the_version_suffix_is_recomputed_not_stacked() -> None:
    on = _parsed(_breakout(track_with_new_box=True))
    assert StructureRules.model_validate(on.model_dump()) == on  # 再读一遍不会叠出第二个后缀

    raw = on.model_dump()
    raw["breakout"]["track_with_new_box"] = False  # 关回去：连同后缀一起回到原样
    assert StructureRules.model_validate(raw) == load_structure_rules()


def test_a_custom_version_keeps_its_own_name() -> None:
    def custom(raw: Raw) -> None:
        raw["rule_version"] = "mine+v7"
        raw["divergence"]["min_gap_bars"] = 3

    assert _parsed(custom).rule_version == "mine+v7+gap_3"
    assert _parsed(lambda raw: raw.update(rule_version="mine+v7")).rule_version == "mine+v7"


# ---------------------------------------------------------------- 写错的值
@pytest.mark.parametrize(
    "change",
    [
        _divergence(min_gap_bars=0),
        _divergence(min_gap_bars=25),  # 比回看窗口（24）还长：永远不会有背离
        _divergence(min_gap_bars=2.5),
        _drift("4h", 0),
        _drift("1h", 1.2),
        _breakout(track_with_new_box="也许"),
    ],
)
def test_impossible_switch_values_are_rejected(change: Callable[[Raw], object]) -> None:
    with pytest.raises(RulesError):
        _parsed(change)


def test_the_gap_may_be_as_long_as_the_lookback() -> None:
    assert _parsed(_divergence(min_gap_bars=24)).divergence.min_gap_bars == 24
