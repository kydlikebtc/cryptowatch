"""规则 `stablecoin_shift`：稳定币总市值 7 日变化达到门槛时提示一次（P6 规格 2.1）。"""

from __future__ import annotations

from typing import Any

import pytest

from market.sentinel.engine import run
from market.sentinel.macro_facts import DailyValue
from market.sentinel.rules.stablecoin_shift import stablecoin_shift
from market.sentinel.types import Candidate

from .daily_factories import DATA_DAY, daily_snapshot, days
from .factories import DAY, MIN, H, snapshot
from .macro_factories import macro_cfg
from .test_rules_all import INSTRUCTION_WORDS, LINE_MAX, TITLE_MAX

CFG = macro_cfg()
RULE = CFG.rule("stablecoin_shift")
END = DATA_DAY + DAY
SEEN = END + 6 * H
"""数据日结束、过了发布延迟：这一天的值从这一刻起才算定稿。"""
CAP = 300e9


def fire(now_ms: int, points: tuple[DailyValue, ...]) -> list[Candidate]:
    return stablecoin_shift(daily_snapshot(now_ms, caps=points), None, RULE)


def moved(pct: float) -> tuple[DailyValue, ...]:
    """最新一天比 7 天前多 `pct`%。"""
    return days({0: CAP * (1 + pct / 100)}, count=20, usual=CAP)


def test_the_defaults_are_the_ones_in_the_spec() -> None:
    assert (RULE.severity, RULE.notify, RULE.enabled) == ("info", False, True)
    assert (RULE.param("change_days"), RULE.param("abs_pct")) == (7, 1.5)
    assert RULE.dedup_s == 7 * 86_400


@pytest.mark.parametrize(("pct", "word", "sign"), [(2.0, "增加", "+"), (-2.0, "减少", "-")])
def test_a_large_change_names_the_day_the_amount_and_the_source(
    pct: float, word: str, sign: str
) -> None:
    (cand,) = fire(SEEN, moved(pct))
    assert cand.title == f"稳定币总市值近 7 日{word}"
    assert (cand.dir, cand.severity, cand.price) == (0, "info", 97_000.0)  # 供给变化不等于价格方向
    whole = "\n".join(cand.lines)
    assert f"{sign}2.00%" in whole
    assert "$6,000.0M" in whole
    assert "日度数据" in whole
    assert "DefiLlama" in whole
    assert dict(cand.kv)["数据日期"] in cand.lines[0]


def test_wording_fits_and_never_instructs() -> None:
    (cand,) = fire(SEEN, moved(-45.678))
    assert len(cand.title) <= TITLE_MAX
    assert 1 <= len(cand.lines) <= 4
    assert all(0 < len(line) <= LINE_MAX for line in cand.lines), cand.lines
    texts = [cand.title, *cand.lines, *(part for pair in cand.kv for part in pair)]
    assert not [word for word in INSTRUCTION_WORDS for text in texts if word in text]


@pytest.mark.parametrize(
    ("pct", "fires"), [(1.5, True), (-1.5, True), (1.49, False), (-1.49, False), (0.0, False)]
)
def test_the_threshold_is_inclusive_on_both_sides(pct: float, fires: bool) -> None:
    assert bool(fire(SEEN, moved(pct))) is fires


def test_a_day_that_is_not_final_yet_is_not_used() -> None:
    """数据源给的最后一点是当天、还在变；发布延迟过去之前也不当定稿。"""
    assert fire(SEEN - 1, moved(2.0)) == []  # 退回前一天：那天没有变化
    assert fire(DATA_DAY + 5 * H, moved(50.0)) == []


@pytest.mark.parametrize(("late_ms", "fires"), [(0, True), (1, False)])
def test_stale_data_is_silent(late_ms: int, fires: bool) -> None:
    limit = END + round(RULE.param("max_age_days") * DAY)
    assert bool(fire(limit + late_ms, moved(2.0))) is fires


def test_a_missing_reference_day_is_not_replaced_by_a_neighbour() -> None:
    points = tuple(p for p in moved(2.0) if p.day_ms != DATA_DAY - 7 * DAY)
    assert fire(SEEN, points) == []
    assert fire(SEEN, moved(2.0)[-3:]) == []
    zero = days({0: CAP, 7: 0.0}, count=20, usual=CAP)  # 参考值为 0：不能当分母
    assert fire(SEEN, zero) == []


def test_the_same_direction_is_reported_once_a_week_the_other_one_is_separate() -> None:
    first = run(fire(SEEN, moved(2.0)), [], SEEN, CFG)
    assert len(first) == 1
    assert run(fire(SEEN + MIN, moved(2.1)), first, SEEN + MIN, CFG) == []  # 重复执行、重启
    grown = tuple(DailyValue(p.day_ms + 6 * DAY, p.value) for p in moved(2.5))
    later = SEEN + 7 * DAY - 1
    assert fire(later, grown) != []
    assert run(fire(later, grown), first, later, CFG) == []  # 7 天之内：同一方向不再出
    after = SEEN + 7 * DAY
    assert len(run(fire(after, grown), first, after, CFG)) == 1
    assert len(run(fire(SEEN + MIN, moved(-2.0)), first, SEEN + MIN, CFG)) == 1


@pytest.mark.parametrize("now", [snapshot(SEEN), daily_snapshot(SEEN)])
def test_no_data_is_silent(now: Any) -> None:
    assert stablecoin_shift(now, None, RULE) == []
