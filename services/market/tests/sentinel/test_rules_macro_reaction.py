"""规则 `macro_reaction`：公布满 15 分钟后总结价格与成交量，不写公布的数值（P5 规格 2.5）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from contract.macro import MacroEvent
from market.sentinel.macro_facts import ReleaseBars
from market.sentinel.rules.macro_reaction import macro_reaction
from market.sentinel.types import Candidate

from .factories import DAY, MIN, H, snapshot
from .macro_factories import (
    CHECKED,
    RELEASE,
    hourly,
    macro_cfg,
    macro_event,
    macro_snapshot,
    minute,
    minutes,
    release_bars,
)

RULE = macro_cfg().rule("macro_reaction")
SETTLED = RELEASE + 15 * MIN


def fire(
    ts_ms: int = SETTLED, events: tuple[MacroEvent, ...] = (macro_event("pce"),),
    bars: tuple[ReleaseBars, ...] | None = None,
) -> list[Candidate]:  # fmt: skip
    found = (release_bars(),) if bars is None else bars
    return macro_reaction(macro_snapshot(ts_ms, events, found), None, RULE)


@pytest.mark.parametrize(
    ("age_ms", "fires"),
    [
        (0, False), (15 * MIN - 1, False), (15 * MIN, True), (60 * MIN, True),
        (60 * MIN + 1, False), (3 * 60 * MIN, False),
    ],
)  # fmt: skip
def test_fires_from_fifteen_minutes_until_one_hour_after(age_ms: int, fires: bool) -> None:
    assert bool(fire(RELEASE + age_ms)) is fires


def test_numbers_are_change_atr_multiple_and_volume_multiple() -> None:
    (cand,) = fire()
    # 97,000 每分钟跌 20，15 根后 96,700：-300 美元；1H ATR 恰为 400；成交量 30 对平时 10
    assert cand.title == "PCE 公布后 15 分钟下跌"
    assert (cand.severity, cand.dir) == ("info", -1)
    assert "-0.31%（97,000 → 96,700）" in cand.lines[0]
    assert "1H ATR 的 0.75 倍" in cand.lines[0]
    assert "近 30 日同时段均量的 3.00 倍" in cand.lines[1]
    kv = dict(cand.kv)
    assert (kv["涨跌幅"], kv["ATR 倍数"], kv["日程"]) == ("-0.31%", "0.75 倍", "已校验")
    assert cand.dedup_key == f"macro_reaction:{RELEASE}"
    assert cand.price == 97_000.0


def test_it_says_that_the_published_figure_is_unknown() -> None:
    (cand,) = fire()
    assert any("不含公布的实际数值" in line for line in cand.lines)


@pytest.mark.parametrize(
    ("step", "word", "direction"),
    [(10.0, "上涨", 1), (0.0, "持平", 0), (0.1, "持平", 0), (-0.1, "持平", 0)],
)
def test_direction_words(step: float, word: str, direction: int) -> None:
    (cand,) = fire(bars=(release_bars(step=step),))
    assert cand.title == f"PCE 公布后 15 分钟{word}"
    assert cand.dir == direction


@pytest.mark.parametrize("changes", [{"verified": False}, {"tentative": True}])
def test_an_unverified_schedule_never_claims_that_something_was_published(
    changes: dict[str, bool],
) -> None:
    (cand,) = fire(events=(macro_event("nfp", **changes),))
    assert cand.title == "非农预定时刻后 15 分钟下跌"
    assert any("日程未校验" in line and "不能确认" in line for line in cand.lines)
    assert dict(cand.kv)["日程"].startswith("未校验")


def test_the_yearly_schedule_counts_as_known_and_says_where_it_came_from() -> None:
    (cand,) = fire(events=(macro_event("nfp", verified=False, verified_ms=CHECKED),))
    assert cand.title == "非农公布后 15 分钟下跌"
    assert any("官方年度日程" in line and "不含公布的实际数值" in line for line in cand.lines)
    assert not any("未校验" in line for line in cand.lines)


def test_the_atr_ignores_the_hour_of_the_release_itself() -> None:
    wild = hourly()
    top = RELEASE // (60 * MIN) * 60 * MIN
    later = replace(wild["perp.1h"][-1], open_ms=top, high=120_000.0, low=80_000.0)
    (cand,) = fire()
    calm = macro_snapshot(
        RELEASE + 59 * MIN, [macro_event("pce")], [release_bars()],
        bars={"perp.1h": [*wild["perp.1h"], later]},
    )  # fmt: skip
    (with_later,) = macro_reaction(calm, None, RULE)
    assert dict(with_later.kv)["1H ATR"] == dict(cand.kv)["1H ATR"] == "400.00"


def test_the_hour_that_closes_exactly_at_the_release_counts_towards_the_atr() -> None:
    """议息声明在整点公布：前一小时那根恰好在公布时刻收盘，是已知数据。"""
    top = RELEASE // H * H + H
    rows = hourly(top)["perp.1h"]
    wide = replace(rows[-1], high=97_400.0, low=96_600.0)
    assert wide.close_ms == top
    now = macro_snapshot(
        top + 15 * MIN, [macro_event("fomc", top)], [release_bars(top)],
        bars={"perp.1h": [*rows[:-1], wide]},
    )  # fmt: skip
    (cand,) = macro_reaction(now, None, RULE)
    assert dict(cand.kv)["1H ATR"] == "428.57"  # (400 × 13 + 800) ÷ 14


@pytest.mark.parametrize("missing", [0, 7, 14])
def test_a_missing_minute_keeps_it_silent(missing: int) -> None:
    whole = release_bars()
    after = tuple(b for i, b in enumerate(whole.after) if i != missing)
    assert fire(bars=(replace(whole, after=after),)) == []


def test_no_bars_at_all_keeps_it_silent() -> None:
    assert fire(bars=()) == []
    assert fire(bars=(ReleaseBars(RELEASE, (), ()),)) == []


def test_bars_that_opened_before_the_release_are_not_used() -> None:
    shifted = ReleaseBars(RELEASE, minutes(RELEASE - MIN), release_bars().base)
    assert fire(bars=(shifted,)) == []


def test_short_baselines_are_reported_as_accumulating_not_guessed() -> None:
    (few,) = fire(bars=(release_bars(base_days=4),))
    assert any("成交量对比积累中" in line for line in few.lines)
    whole = release_bars(base_days=6)
    gap = (whole.base[0][1:], whole.base[1][:-1], *whole.base[2:])  # 两天缺分钟：只剩 4 天可比
    (broken,) = fire(bars=(replace(whole, base=gap),))
    assert any("成交量对比积累中" in line for line in broken.lines)


def test_only_the_same_slot_of_earlier_days_is_a_baseline() -> None:
    whole = release_bars(base_days=6)
    other_slot = tuple(minutes(RELEASE - day * DAY - H, vol=1.0) for day in (1, 2))
    (cand,) = fire(bars=(replace(whole, base=(*other_slot, *whole.base[2:])),))
    assert any("成交量对比积累中" in line for line in cand.lines)  # 同时段的只剩 4 天


def test_a_missing_atr_is_reported_as_accumulating() -> None:
    short = macro_snapshot(SETTLED, [macro_event("pce")], [release_bars()], bars=hourly(count=5))
    (cand,) = macro_reaction(short, None, RULE)
    assert "1H ATR 积累中" in cand.lines[0]
    assert dict(cand.kv)["ATR 倍数"] == "积累中"


def test_same_minute_events_share_one_summary() -> None:
    events = (macro_event("cpi"), macro_event("pce"), macro_event("gdp"))
    (cand,) = fire(events=events)
    assert cand.title == "CPI、PCE 公布后 15 分钟下跌"
    assert dict(cand.kv)["同时公布"] == "GDP"
    assert cand.dedup_key == f"macro_reaction:{RELEASE}"  # 价格窗口相同，不因名单变化再报一次


def test_medium_importance_alone_gets_no_summary() -> None:
    assert fire(events=(macro_event("gdp"),)) == []


def test_missing_facts_are_quiet_and_a_non_positive_price_is_not_divided() -> None:
    assert macro_reaction(snapshot(SETTLED), None, RULE) == []
    zero = tuple(minute(RELEASE + i * MIN, 0.0, 0.0) for i in range(15))
    assert fire(bars=(ReleaseBars(RELEASE, zero, ()),)) == []
