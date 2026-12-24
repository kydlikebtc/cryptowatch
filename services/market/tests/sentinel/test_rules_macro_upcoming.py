"""规则 `macro_upcoming`：高重要度事件公布前提醒一次，写明日程是否核对过（P5 规格 2.5）。"""

from __future__ import annotations

import pytest

from market.sentinel.rules.macro_upcoming import macro_upcoming
from market.sentinel.types import Candidate

from .factories import MIN, H, snapshot
from .macro_factories import CHECKED, RELEASE, macro_cfg, macro_event, macro_snapshot

RULE = macro_cfg().rule("macro_upcoming")


def fire(ts_ms: int, *events: object) -> list[Candidate]:
    return macro_upcoming(macro_snapshot(ts_ms, events), None, RULE)  # type: ignore[arg-type]


def text(cand: Candidate) -> str:
    return "\n".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


@pytest.mark.parametrize(
    ("before_ms", "fires"),
    [(30 * MIN + 1, False), (30 * MIN, True), (MIN, True), (1, True), (0, False), (-MIN, False)],
)
def test_fires_only_in_the_half_hour_before_the_release(before_ms: int, fires: bool) -> None:
    assert bool(fire(RELEASE - before_ms, macro_event())) is fires


def test_verified_event_reads_as_scheduled_and_never_mentions_doubt() -> None:
    (cand,) = fire(RELEASE - 30 * MIN + 20_000, macro_event("pce"))
    assert cand.title == "PCE 约 30 分钟后公布"
    assert cand.severity == "warn"
    assert cand.dir == 0
    assert cand.price == 97_000.0
    assert cand.lines[0].startswith("个人消费支出价格指数，预定 ")
    assert "13:30 UTC" in cand.lines[0]
    assert "日程已与官方核对" in cand.lines[1]
    assert "08:30 UTC" in cand.lines[1]  # 核对的时刻也写出来
    assert "未校验" not in text(cand)
    assert dict(cand.kv)["日程"] == "已校验"


@pytest.mark.parametrize(
    ("verified", "tentative", "label", "reason"),
    [
        (False, False, "未校验", "兜底表"),
        (True, True, "未校验（暂定）", "暂定"),
        (False, True, "未校验（暂定）", "兜底表"),
    ],
)
def test_unverified_or_tentative_schedule_is_spelled_out(
    verified: bool, tentative: bool, label: str, reason: str
) -> None:
    (cand,) = fire(RELEASE - 10 * MIN, macro_event("nfp", verified=verified, tentative=tentative))
    assert any("日程未校验" in line and reason in line for line in cand.lines)
    assert dict(cand.kv)["日程"] == label
    assert "已与官方核对" not in text(cand)


def test_a_date_checked_against_the_yearly_schedule_is_not_called_unverified() -> None:
    """兜底表里对照过官方原文的日期：不写「未校验」，但也不冒充刚刚在线核对过。"""
    (cand,) = fire(RELEASE - 10 * MIN, macro_event("nfp", verified=False, verified_ms=CHECKED))
    assert "未校验" not in text(cand)
    assert "已与官方核对" not in text(cand)
    assert "官方年度日程" in cand.lines[1]
    assert "临时改期" in cand.lines[1]
    assert "08:30 UTC" in cand.lines[1]
    assert dict(cand.kv)["日程"] == "已校验（年度日程）"


def test_one_event_from_the_yearly_schedule_is_enough_to_say_so() -> None:
    table = macro_event("cpi", verified=False, verified_ms=CHECKED - 3 * H)
    (cand,) = fire(RELEASE - 10 * MIN, table, macro_event("pce"))
    assert "官方年度日程" in cand.lines[1]
    assert "05:30 UTC" in cand.lines[1]
    assert dict(cand.kv)["日程"] == "已校验（年度日程）"


def test_a_tentative_date_stays_doubtful_even_when_checked() -> None:
    event = macro_event("fomc", verified=False, verified_ms=CHECKED, tentative=True)
    (cand,) = fire(RELEASE - 10 * MIN, event)
    assert "日程未校验：官方仍标为暂定，实际时刻可能不同" in cand.lines
    assert dict(cand.kv)["日程"] == "未校验（暂定）"


def test_a_restart_shortly_before_the_release_states_the_real_time_left() -> None:
    (cand,) = fire(RELEASE - 4 * MIN - 30_000, macro_event("nfp"))
    assert cand.title == "非农约 5 分钟后公布"
    assert dict(cand.kv)["剩余"] == "约 5 分钟"
    (last,) = fire(RELEASE - 10_000, macro_event("nfp"))
    assert last.title == "非农约 1 分钟后公布"


def test_only_high_importance_events_are_announced() -> None:
    assert fire(RELEASE - 10 * MIN, macro_event("gdp"), macro_event("ppi")) == []


def test_same_minute_events_share_one_reminder_that_names_them_all() -> None:
    events = (
        macro_event("cpi", verified=False), macro_event("gdp"), macro_event("pce", RELEASE + 5_000)
    )  # fmt: skip
    (cand,) = fire(RELEASE - 10 * MIN, *events)
    assert cand.title == "CPI、PCE 约 10 分钟后公布"
    assert "消费者价格指数、个人消费支出价格指数" in cand.lines[0]
    assert "GDP" in cand.lines[0]  # 同一分钟的次要事件也写出来，价格反应不能只归给前两个
    doubt = next(line for line in cand.lines if "日程未校验" in line)
    assert "CPI" in doubt
    assert "PCE" not in doubt  # 只点名没核对过的那个
    assert dict(cand.kv)["同时公布"] == "GDP"


def test_the_oldest_check_is_quoted_when_the_events_were_checked_at_different_times() -> None:
    older = macro_event("pce", verified_ms=CHECKED - 3 * H)
    (cand,) = fire(RELEASE - 10 * MIN, macro_event("cpi"), older)
    assert "05:30 UTC" in cand.lines[1]  # 报新的那个会让人以为两个都刚核对过
    assert "08:30 UTC" not in cand.lines[1]


def test_different_minutes_are_different_reminders() -> None:
    events = (macro_event("cpi"), macro_event("fomc", RELEASE + 15 * MIN))
    fired = fire(RELEASE - 10 * MIN, *events)
    assert [c.title for c in fired] == ["CPI 约 10 分钟后公布", "议息会议声明约 25 分钟后公布"]
    assert len({c.dedup_key for c in fired}) == 2


def test_the_key_follows_time_and_events_but_not_the_verification_state() -> None:
    now_ms = RELEASE - 10 * MIN
    (first,) = fire(now_ms, macro_event("cpi", verified=False))
    (again,) = fire(now_ms + MIN, macro_event("cpi"))  # 中途核对上了：还是同一件事
    assert first.dedup_key == again.dedup_key == f"macro_upcoming:{RELEASE}:cpi"
    (moved,) = fire(now_ms, macro_event("cpi", RELEASE + 15 * MIN))  # 改期：是另一次提醒
    assert moved.dedup_key != first.dedup_key
    (joined,) = fire(now_ms, macro_event("cpi"), macro_event("nfp"))  # 临时又加进来一个
    assert joined.dedup_key not in (first.dedup_key, moved.dedup_key)


def test_the_previous_round_and_missing_data_do_not_matter() -> None:
    now = macro_snapshot(RELEASE - 10 * MIN, [macro_event()])
    alone = macro_upcoming(now, None, RULE)
    assert alone == macro_upcoming(now, macro_snapshot(RELEASE - 11 * MIN, [macro_event()]), RULE)
    assert macro_upcoming(snapshot(RELEASE - 10 * MIN), None, RULE) == []
    assert macro_upcoming(macro_snapshot(RELEASE - H, []), None, RULE) == []
