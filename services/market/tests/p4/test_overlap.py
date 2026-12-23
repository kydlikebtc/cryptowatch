"""重叠区间核对：同一段行情，行情库（1m 条）与导出目录（15m / 1h 条）各回放一次再逐条比。"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from market.domain import BarHtf
from market.p4._exchange_io import ExchangeFileError
from market.p4._overlap import Overlap, replay_overlap, report_lines
from market.p4._replay_diff import EXPECTED_CAUSES
from market.p4.longreplay import ReplayRules, load_long_series
from market.ports import Store
from market.rules.p2 import load_sentinel_rules, load_structure_rules
from market.runtime.p2.calcs import default_calcs
from market.runtime.tuning import Tuning
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS

from .helpers import SYMBOL
from .long_world import SeriesKey, World, WorldStore, build_world, write_export

RULES = ReplayRules(load_structure_rules(), load_sentinel_rules(), Tuning())


@pytest.fixture(scope="module")
def world() -> World:
    return build_world(days=22)


def compare(minutes: World, exported: World, base: Path,
            htf: dict[str, tuple[BarHtf, ...]] | None = None) -> Overlap:  # fmt: skip
    write_export(base / "in", exported)
    series = load_long_series(base / "in", RULES.structure)
    store = cast(Store, WorldStore(minutes, htf))
    return replay_overlap(store, series, default_calcs(), RULES)


@pytest.fixture(scope="module")
def clean(world: World, tmp_path_factory: pytest.TempPathFactory) -> Overlap:
    """行情库从某小时的 10 分开始、没有停机；导出更早就开始。"""
    late = world.first_ms + 5 * DAY_MS + 130 * MINUTE_MS
    return compare(world.without_minutes(0, late), world, tmp_path_factory.mktemp("clean"))


def test_both_sides_start_at_the_first_whole_day(world: World, clean: Overlap) -> None:
    assert clean.from_ms == world.first_ms + 6 * DAY_MS
    assert clean.to_ms == world.end_ms
    assert clean.steps == (clean.to_ms - clean.from_ms) // (15 * MINUTE_MS) + 1


def test_without_downtime_only_the_profile_differs(clean: Overlap) -> None:
    """规格 4.8 的核心断言：没有停机时，差异只剩箱内分布造成的那半句上下文。"""
    assert clean.inputs == ()
    assert {diff.cause for diff in clean.differences} == {"profile"}
    assert {diff.what for diff in clean.differences} == {"event"}
    assert all(diff.fields.keys() == {"context"} for diff in clean.differences)
    minutes, long = clean.produced["event"]
    assert minutes == long > 20
    assert min(min(pair) for pair in clean.produced.values()) > 0, "三类产物都要真的有东西可比"


def test_downtime_is_listed_and_blamed(world: World, tmp_path: Path) -> None:
    down = world.first_ms + 14 * DAY_MS
    broken = world.without_minutes(down + 7 * MINUTE_MS, down + 9 * HOUR_MS)
    found = compare(broken, world, tmp_path)
    assert found.inputs, "缺分钟的 K 线要逐根列出"
    assert {diff.kind for diff in found.inputs} == {"missing_minutes"}
    assert min(diff.ts_ms for diff in found.inputs) > down
    causes = Counter(diff.cause for diff in found.differences)
    assert causes["missing_minutes"] > 0
    assert set(causes) <= EXPECTED_CAUSES
    early = [diff for diff in found.differences if diff.ts_ms <= down]
    assert {diff.cause for diff in early} <= {"profile"}, "停机之前不许有别的差异"


def test_wrong_exported_prices_are_reported_as_values(world: World, tmp_path: Path) -> None:
    short = world.cut(world.first_ms + 12 * DAY_MS)
    at = world.first_ms + 8 * DAY_MS
    key: SeriesKey = ("binance", "perp")
    bent = tuple(
        replace(b, close=b.close * 1.02, high=b.high * 1.03) if b.open_ms == at + 14 * MINUTE_MS
        else b
        for b in short.minutes[key]
    )  # fmt: skip
    found = compare(short, replace(short, minutes={**short.minutes, key: bent}), tmp_path)
    assert {diff.kind for diff in found.inputs} == {"bar_values"}
    assert min(diff.ts_ms for diff in found.inputs) == at + 15 * MINUTE_MS
    assert "bar_values" in {diff.cause for diff in found.differences}
    assert found.unexpected > 0


def test_daily_history_from_the_venue_is_lined_up(world: World, tmp_path: Path) -> None:
    """行情库的日线历史没有买卖量：两侧只比计算器用得到的高低开收与量。"""
    exported = world.cut(world.first_ms + 14 * DAY_MS)
    late = world.first_ms + 10 * DAY_MS
    write_export(tmp_path / "probe", exported)
    probe = load_long_series(tmp_path / "probe", RULES.structure)
    daily = tuple(
        BarHtf("binance", "perp", SYMBOL, "1d", b.open_ms, b.open, b.high, b.low, b.close,
               b.vol_base)
        for b in probe.bars["binance", "perp", "1d"][3:]
    )  # fmt: skip
    found = compare(exported.without_minutes(0, late), exported, tmp_path, {"1d": daily})
    assert found.from_ms == late
    assert found.inputs == ()
    assert found.bars["binance.perp.1d"] == len(daily)


# ---------------------------------------------------------------- 报告
def test_report_lists_every_difference_then_a_summary(clean: Overlap) -> None:
    rows: list[dict[str, Any]] = [json.loads(line) for line in report_lines(clean, RULES)]
    *body, last = rows
    assert len(body) == len(clean.inputs) + len(clean.differences)
    assert last["type"] == "summary"
    assert last["differences"] == {"profile": len(clean.differences)}
    assert last["unexpected"] == 0
    assert last["produced"]["event"] == {
        "minutes": clean.produced["event"][0], "long": clean.produced["event"][1],
    }  # fmt: skip
    assert last["rule_versions"]["structure"] == RULES.structure.rule_version
    first = body[0]
    assert (first["type"], first["cause"], first["expected"]) == ("event", "profile", True)
    assert set(first["fields"]["context"]) == {"minutes", "long"}


def test_input_rows_come_first(world: World, tmp_path: Path) -> None:
    short = world.cut(world.first_ms + 4 * DAY_MS)
    at = world.first_ms + 2 * DAY_MS
    found = compare(short.without_minutes(at, at + MINUTE_MS), short, tmp_path)
    rows = [json.loads(line) for line in report_lines(found, RULES)]
    assert rows[0]["type"] == "input"
    assert rows[0]["detail"]["minutes"] == {"minutes": 14, "long": 15}
    assert rows[-1]["inputs"]["missing_minutes"] == len(found.inputs)


# ---------------------------------------------------------------- 失败路径
def test_empty_store_is_an_error(world: World, tmp_path: Path) -> None:
    empty = replace(world, minutes={})
    with pytest.raises(ExchangeFileError, match="没有主序列"):
        compare(empty, world.cut(world.first_ms + DAY_MS), tmp_path)


def test_disjoint_ranges_are_an_error(world: World, tmp_path: Path) -> None:
    late = world.first_ms + 10 * DAY_MS
    with pytest.raises(ExchangeFileError, match="没有重叠"):
        compare(world.without_minutes(0, late), world.cut(late - DAY_MS), tmp_path)
