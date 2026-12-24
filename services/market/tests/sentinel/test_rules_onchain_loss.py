"""规则 `onchain_loss`：某个数据日的链上已实现亏损达到近 90 天高位时提示一次（P6 规格 2.1）。"""

from __future__ import annotations

from typing import Any

import pytest

from market.p4.macro.ruleset import load_macro_rules
from market.sentinel.engine import run
from market.sentinel.macro_facts import DailyValue
from market.sentinel.rules.onchain_loss import onchain_loss
from market.sentinel.types import Candidate

from .daily_factories import DATA_DAY, daily_snapshot, days
from .factories import DAY, MIN, H, snapshot
from .macro_factories import macro_cfg
from .test_rules_all import INSTRUCTION_WORDS, LINE_MAX, TITLE_MAX

CFG = macro_cfg()
RULE = CFG.rule("onchain_loss")
END = DATA_DAY + DAY
SEEN = END + 3 * H
"""数据日结束、过了发布延迟之后。"""
USUAL = 400e6
FLOOR = RULE.param("min_usd")


def fire(now_ms: int, points: tuple[DailyValue, ...], **params: float) -> list[Candidate]:
    rule = RULE.model_copy(update={"params": {**RULE.params, **params}})
    return onchain_loss(daily_snapshot(now_ms, loss=points), None, rule)


def spike(value: float = 1_600e6) -> tuple[DailyValue, ...]:
    return days({0: value}, usual=USUAL)


def test_the_defaults_are_the_ones_in_the_spec() -> None:
    assert (RULE.severity, RULE.notify, RULE.enabled) == ("info", False, True)
    assert (RULE.param("base_days"), RULE.param("pctile")) == (90, 95)
    assert RULE.param("max_age_days") == 3
    assert FLOOR == 5e8


def test_a_heavy_day_reads_as_daily_data_with_its_date_multiple_and_source() -> None:
    (cand,) = fire(SEEN, spike())
    assert (cand.dir, cand.severity, cand.price) == (0, "info", 97_000.0)
    assert cand.title == "链上已实现亏损处于近 90 天高位"
    whole = "\n".join(cand.lines)
    assert "$1,600.0M" in whole
    assert "4.00 倍" in whole
    assert "日度数据" in whole
    assert "发布延迟" in whole
    assert load_macro_rules().onchain.attribution in cand.lines  # 许可要求的署名，与宏观卡同一句
    kv = dict(cand.kv)
    assert kv["数据日期"] in cand.lines[0]
    assert kv["数据日期"].endswith("（UTC）")
    assert (kv["90 天分位"], kv["90 天日均的倍数"]) == ("100%", "4.00 倍")
    assert cand.dedup_key == f"onchain_loss:{DATA_DAY}"


def test_wording_fits_and_never_instructs() -> None:
    (cand,) = fire(SEEN, spike(123_456e6))
    assert len(cand.title) <= TITLE_MAX
    assert 1 <= len(cand.lines) <= 4
    assert all(0 < len(line) <= LINE_MAX for line in cand.lines), cand.lines
    texts = [cand.title, *cand.lines, *(part for pair in cand.kv for part in pair)]
    assert not [word for word in INSTRUCTION_WORDS for text in texts if word in text]


def test_an_ordinary_day_is_silent() -> None:
    assert fire(SEEN, days(usual=USUAL)) == []  # 天天一样：并列取中，不在高位
    assert fire(SEEN, days(usual=5e9)) == []  # 绝对值再大，没有比平时更多也不算


@pytest.mark.parametrize(("above", "fires"), [(4, True), (5, False)])
def test_the_percentile_threshold_is_exact(above: int, fires: bool) -> None:
    """往前 90 天里：4 天更高 → 86/90 = 95.6%；5 天更高 → 85/90 = 94.4%。"""
    higher = dict.fromkeys(range(10, 10 + above), 9e9)  # 放在可报期之外，免得它们自己先报
    assert bool(fire(SEEN, days({0: 1_600e6, **higher}, usual=USUAL))) is fires


def test_reaching_the_percentile_exactly_counts() -> None:
    points = days({0: 1_600e6, 1: 9e9}, count=21, usual=USUAL)  # 往前 20 天里 19 天更低：恰好 95%
    assert fire(SEEN, points, min_base_days=20)
    assert not fire(SEEN, points, min_base_days=20, pctile=95.1)


@pytest.mark.parametrize(("value", "fires"), [(FLOOR, True), (FLOOR - 1, False)])
def test_the_absolute_floor_is_inclusive(value: float, fires: bool) -> None:
    assert bool(fire(SEEN, days({0: value}, usual=1e6))) is fires


@pytest.mark.parametrize(("history", "fires"), [(45, True), (44, False), (0, False)])
def test_a_short_history_stays_silent(history: int, fires: bool) -> None:
    assert bool(fire(SEEN, days({0: 1_600e6}, count=history + 1, usual=USUAL))) is fires


def test_only_the_ninety_days_before_the_data_day_are_compared() -> None:
    older = tuple(DailyValue(DATA_DAY - back * DAY, 9e9) for back in range(120, 90, -1))
    points = (*older, *days({0: 1_600e6}, count=91, usual=USUAL))
    # 门槛取 100%：第 91 天那个更高的值只要混进基线就不会触发；第 90 天的算在内
    assert fire(SEEN, points, pctile=100)
    assert not fire(SEEN, days({0: 1_600e6, 90: 9e9}, count=91, usual=USUAL), pctile=100)


@pytest.mark.parametrize(
    ("now_ms", "fires"),
    [(END - 1, False), (END, True), (END + 3 * DAY, True), (END + 3 * DAY + 1, False)],
)
def test_data_days_that_are_unfinished_or_too_old_are_not_reported(
    now_ms: int, fires: bool
) -> None:
    assert bool(fire(now_ms, spike())) is fires


def test_a_day_that_arrived_late_is_still_reported_next_to_a_newer_quiet_one() -> None:
    (cand,) = fire(SEEN, days({1: 1_600e6}, usual=USUAL))
    assert cand.dedup_key == f"onchain_loss:{DATA_DAY - DAY}"


def test_the_same_data_day_is_reported_once_however_often_it_is_seen() -> None:
    points = spike()
    first = run(fire(SEEN, points), [], SEEN, CFG)
    assert len(first) == 1
    for later in (MIN, 5 * H, 3 * DAY - 3 * H):  # 下一分钟、重启之后、可报期的最后一刻
        assert run(fire(SEEN + later, points), first, SEEN + later, CFG) == []
    next_day = (*points, DailyValue(DATA_DAY + DAY, 3_000e6))
    (second,) = run(fire(SEEN + DAY, next_day), first, SEEN + DAY, CFG)
    assert second.dedup_key != first[0].dedup_key


@pytest.mark.parametrize("now", [snapshot(SEEN), daily_snapshot(SEEN)])
def test_no_data_is_silent(now: Any) -> None:
    assert onchain_loss(now, None, RULE) == []


def test_an_all_zero_baseline_is_not_divided_by() -> None:
    assert fire(SEEN, days({0: 1_600e6}, usual=0.0)) == []
