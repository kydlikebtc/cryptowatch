"""链上哨兵事后表现：登记、到期回填、行情库缺失或落后时不丢样本、只发当前规则版本。"""

from __future__ import annotations

import pytest

from chain.domain import MktBar1m
from chain.errors import MarketDbError
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.sentinel import LATE_SUFFIX
from contract import StatsRow
from quant.outcomes import OutcomeEvent

from .outcome_rig import (
    HOLD,
    MARK_PRICE,
    RULES,
    SETTLE,
    T0,
    TRIGGER,
    VERSION,
    Rig,
    due,
    many,
    ramp,
    reopened,
    sentinel,
)


@pytest.fixture
def rig() -> Rig:
    return Rig()


def only(rows: tuple[StatsRow, ...], **want: object) -> StatsRow:
    (row,) = [r for r in rows if all(getattr(r, k) == v for k, v in want.items())]
    return row


# ---------------------------------------------------------------- 登记
def test_first_round_registers_everything_already_stored(rig: Rig) -> None:
    old = sentinel(T0 - 300 * DAY_MS, "old", rule_version="chain-sentinel-rules-v1")
    recent = sentinel(TRIGGER, dir=-1, severity="warn", cat="positioning")
    system = sentinel(T0, "health", cat="system")
    rig.at(TRIGGER, [old, recent, system])
    assert rig.registered() == {old.id, recent.id}
    assert rig.store.outcome_events(VERSION) == (
        OutcomeEvent(recent.id, "big_taker_trade", VERSION, "positioning", -1, "warn", TRIGGER,
                     MARK_PRICE, "live"),
    )  # fmt: skip


def test_late_events_are_not_registered_in_any_round(rig: Rig) -> None:
    """成交早已过去才查到的：从发现时刻起算收益，等于拿几小时后的行情去评它。"""
    late = sentinel(TRIGGER, f"hl_whale_liq:0123456789ab:1{LATE_SUFFIX}", rule_id="hl_whale_liq")
    fresh = sentinel(TRIGGER, "hl_whale_liq:0123456789ab:2", rule_id="hl_whale_liq")
    rig.at(TRIGGER, [late, fresh])
    assert rig.registered() == {fresh.id}
    rig.restart()  # 重启后从头扫描整张事件表
    rig.at(TRIGGER + HOUR_MS)
    assert rig.registered() == {fresh.id}


def test_later_rounds_pick_up_new_events_even_when_they_land_late(rig: Rig) -> None:
    """事件的时刻是那一轮快车道的开始：落库可能晚于这边上一次扫描。"""
    rig.at(T0 + HOUR_MS)
    late = sentinel(T0 + HOUR_MS - MINUTE_MS, "late")
    fresh = sentinel(T0 + HOUR_MS + MINUTE_MS, "fresh")
    rig.at(T0 + HOUR_MS + 15 * MINUTE_MS, [late, fresh])
    assert rig.registered() == {late.id, fresh.id}


def test_statistics_survive_the_cleanup_of_the_event_table(rig: Rig) -> None:
    rig.feed(ramp(T0, 26 * 60))
    now = T0 + 26 * HOUR_MS
    before = rig.at(now, many(5))
    rig.store.prune_sentinel_events(2**60)
    rig.restart()
    assert rig.at(now) == before
    assert only(before.rows, period="all").n == 5


# ---------------------------------------------------------------- 回填
def test_nothing_is_filled_before_window_plus_settle_delay(rig: Rig) -> None:
    rig.feed(ramp(T0, 3 * 60))
    event = sentinel(TRIGGER)
    rig.at(due(TRIGGER, 1) - 1, [event])
    assert rig.outcome(event, 1) is None
    rig.at(due(TRIGGER, 1))
    assert rig.outcome(event, 1) is not None
    assert rig.outcome(event, 4) is None


def test_entry_and_exit_both_come_from_binance_perp_after_the_trigger(rig: Rig) -> None:
    """事件带的是 HL 标记价：拿它当入场价，两所的价差会被算成收益。"""
    bars = ramp(T0, 80)
    rig.feed([reopened(bars[8], 97_100.0), *bars[:8], *bars[9:]])
    event = sentinel(TRIGGER)  # 00:07:20，触发后第一根是 00:08
    rig.at(due(TRIGGER, 1), [event])
    got = rig.outcome(event, 1)
    assert got is not None
    assert got.entry_px == 97_100.0
    assert (got.used, got.expected) == (3, 3), "含触发时刻的那根 15 分钟条不用"
    assert got.ret_pct == pytest.approx((97_059 / 97_100 - 1) * 100)
    assert got.mfe_pct == pytest.approx((97_069 / 97_100 - 1) * 100)
    assert got.mae_pct == pytest.approx((97_005 / 97_100 - 1) * 100)


def test_no_settle_delay_still_never_reads_an_unfinished_window() -> None:
    """结算延迟配成 0、本机时钟又比最新一根的收盘慢几秒：走不完的窗口等着，而不是整轮失败。"""
    rig = Rig(rules=RULES.model_copy(update={"settle_delay_min": 0}))
    rig.feed(ramp(T0, 90))
    event = sentinel(T0 + 29 * MINUTE_MS + 40_000)
    rig.at(T0 + 89 * MINUTE_MS + 50_000, [event])
    assert rig.outcome(event, 1) is None
    rig.at(T0 + 90 * MINUTE_MS)
    assert rig.outcome(event, 1) is not None


def test_a_quarter_with_missing_minutes_counts_as_missing(rig: Rig) -> None:
    whole = ramp(T0, 80)
    rig.feed([b for b in whole if not T0 + 30 * MINUTE_MS <= b.open_ms < T0 + 35 * MINUTE_MS])
    event = sentinel(TRIGGER)
    rig.at(due(TRIGGER, 1), [event])
    assert rig.outcome(event, 1) is None
    rig.feed([b for b in whole if b.open_ms != T0 + 33 * MINUTE_MS])  # 只缺一分钟：够
    rig.at(due(TRIGGER, 1) + MINUTE_MS)
    assert rig.outcome(event, 1) is not None


# ---------------------------------------------------------------- 行情库缺失、落后、恢复
def test_missing_market_database_keeps_events_pending_and_logs_once(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    rig.market.available = False
    event = sentinel(TRIGGER)
    for day in range(1, 12):
        block = rig.at(T0 + day * DAY_MS, [event])
        row = only(block.rows, period="all")
        assert (row.n, [w.filled for w in row.by_window]) == (1, [0, 0, 0, 0]), "块照发"
    assert rig.gave_up() == {}
    assert caplog.messages.count("outcomes_market_unavailable") == 1
    rig.market.available = True
    now = T0 + 12 * DAY_MS
    rig.feed(ramp(T0, 12 * 24 * 60))
    rig.at(now)
    assert [rig.outcome(event, h) is not None for h in (1, 4, 24, 72)] == [True] * 4
    assert caplog.messages.count("outcomes_market_recovered") == 1


def test_lagging_market_database_keeps_events_pending_and_logs_once(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """行情停在 4 小时窗口中间：1 小时的照填，4 小时的等着，过了放弃期限也不放弃。"""
    rig.feed(ramp(T0, 2 * 60))
    event = sentinel(TRIGGER)
    for day in range(1, 6):
        rig.at(T0 + day * DAY_MS, [event])
    assert rig.outcome(event, 1) is not None
    assert rig.outcome(event, 4) is None
    assert rig.gave_up() == {}
    assert caplog.messages.count("outcomes_market_unavailable") == 1


def test_a_window_whose_last_minute_is_missing_waits_for_it(rig: Rig) -> None:
    """行情停在窗口最后一分钟之前：缺一分钟的末根也够覆盖率，但收盘价还没到，不能拿前一分钟顶替。"""
    event = sentinel(T0 + 30 * MINUTE_MS)
    rig.feed(ramp(T0, 89))
    rig.at(T0 + 5 * HOUR_MS, [event])
    assert rig.outcome(event, 1) is None
    rig.feed(ramp(T0, 90))
    rig.at(T0 + 5 * HOUR_MS + MINUTE_MS)
    got = rig.outcome(event, 1)
    assert got is not None
    assert got.ret_pct == pytest.approx((97_089 / 97_030 - 1) * 100), "收盘取 01:29，入场取 00:30"


def test_a_gap_is_given_up_only_after_the_market_has_been_fresh_for_a_while(rig: Rig) -> None:
    """行情服务停机几天后重启：最新一根先到，历史随后才补，刚恢复时缺的数据不算数。"""
    event, now = sentinel(TRIGGER), T0 + 10 * DAY_MS
    rig.quote(now)
    rig.at(now, [event])
    assert rig.gave_up() == {}
    rig.quote(now + HOLD - 1)
    rig.at(now + HOLD - 1)
    assert rig.gave_up() == {}
    rig.quote(now + HOLD)
    rig.at(now + HOLD)
    assert rig.gave_up() == {(event.id, h): "no_price" for h in (1, 4, 24, 72)}
    rig.feed(ramp(T0, 10 * 24 * 60))
    rig.at(now + 2 * HOLD)
    assert rig.outcome(event, 1) is None, "放弃了就不再翻案"


def test_nothing_is_given_up_right_after_the_machine_sleeps_for_days(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """两个进程都没重启：醒来时最近一天的行情先到，更早的一小时内才补齐。"""
    caplog.set_level("INFO")
    events = many(5)
    rig.feed(ramp(T0, 180))
    for hour in range(4):
        rig.at(T0 + hour * HOUR_MS, events if hour == 0 else ())
    woke = T0 + 75 * HOUR_MS
    rig.feed(ramp(woke - DAY_MS, 24 * 60))
    rig.at(woke)
    assert rig.gave_up() == {}
    assert caplog.messages.count("outcomes_watch_paused") == 1
    later = woke + 30 * MINUTE_MS
    rig.feed(ramp(T0, 75 * 60 + 30))
    rig.at(later)
    assert rig.gave_up() == {}
    assert all(rig.outcome(event, h) is not None for event in events for h in (1, 4, 24))


def test_the_observation_period_starts_over_after_every_outage(rig: Rig) -> None:
    event, now = sentinel(TRIGGER), T0 + 10 * DAY_MS
    rig.quote(now)
    rig.at(now, [event])
    rig.market.available = False
    rig.at(now + HOLD // 2)
    rig.market.available = True
    rig.quote(now + HOLD)
    rig.at(now + HOLD)
    assert rig.gave_up() == {}


@pytest.mark.parametrize("failure", ["broken", "available"])
def test_market_failing_in_the_middle_of_a_round_loses_nothing(
    rig: Rig, failure: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """先读得到最新一根、接着就读不到了：读取器返回空不等于这段没有行情。"""
    event, now = sentinel(TRIGGER), T0 + 10 * DAY_MS
    rig.quote(now - HOLD)
    rig.at(now - HOLD, [event])
    rig.quote(now)
    real, calls = type(rig.market).latest_bar_ms, []

    def once(self: object, venue: str, market: str, symbol: str) -> int | None:
        found: int | None = real(rig.market, venue, market, symbol)
        calls.append(found)
        if len(calls) == 1:
            setattr(rig.market, failure, failure == "broken")
        return found

    monkeypatch.setattr(type(rig.market), "latest_bar_ms", once)
    block = rig.at(now)
    assert only(block.rows, period="all").n == 1
    assert rig.gave_up() == {}
    assert "outcomes_market_unavailable" in caplog.messages


def test_reads_that_keep_failing_are_logged_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """最新一根每次都读得到、整段总是读不出来（比如坏页）：不算恢复，不能每轮喊一对。"""
    caplog.set_level("INFO")
    real = type(rig.market).bars_1m

    def bad_pages(self: object, venue: str, market: str, symbol: str, lo: int, hi: int) -> object:
        if lo:
            raise MarketDbError("数据页损坏")
        return real(rig.market, venue, market, symbol, lo, hi)

    monkeypatch.setattr(type(rig.market), "bars_1m", bad_pages)
    for day in range(1, 5):
        rig.quote(T0 + day * DAY_MS)
        rig.at(T0 + day * DAY_MS, [sentinel(TRIGGER)])
    assert caplog.messages.count("outcomes_market_unavailable") == 1
    assert "outcomes_market_recovered" not in caplog.messages
    assert rig.gave_up() == {}


def test_stopping_the_service_cuts_the_backfill_short(rig: Rig) -> None:
    from chain.runtime.outcomes_part import OutcomesPart

    rig.feed(ramp(T0, 26 * 60))
    rig.store.insert_sentinel_events(many(5))
    part = OutcomesPart(
        rig.store, rig.market, RULES, symbol="BTC", sentinel_version=VERSION,
        giveup_hold_ms=HOLD, halted=lambda: True,
    )  # fmt: skip
    part.build(T0 + 26 * HOUR_MS)
    assert rig.store.outcomes(VERSION) == ()


# ---------------------------------------------------------------- 块
def test_an_empty_history_still_gives_a_valid_block(rig: Rig) -> None:
    block = rig.at(T0)
    assert (block.rows, block.rule_version, block.windows_h) == ((), "outcomes-v1", (1, 4, 24, 72))
    assert {(b.n, b.up_share_pct, b.avg_ret_pct) for b in block.baseline} == {(0, None, None)}
    assert len(block.baseline) == 8


def test_only_the_current_rule_version_is_published_but_all_are_filled(rig: Rig) -> None:
    rig.feed(ramp(T0, 3 * 60))
    old = sentinel(TRIGGER, "old", rule_version="chain-sentinel-rules-v1")
    new = sentinel(TRIGGER + HOUR_MS, "new")
    rows = rig.at(T0 + 3 * HOUR_MS, [old, new]).rows
    assert {(r.rule_version, r.n, r.source) for r in rows} == {(VERSION, 1, "live")}
    assert rig.outcome(old, 1) is not None


def test_directions_are_scored_their_own_way_against_the_same_baseline(rig: Rig) -> None:
    rig.feed(ramp(T0, 4 * 24 * 60))
    shorts = many(30, dir=-1)
    longs = [sentinel(e.ts_ms, f"l{i}", rule_id="hl_smart_move") for i, e in enumerate(shorts)]
    rows = rig.at(T0 + 4 * DAY_MS, [*shorts, *longs]).rows
    short = only(rows, rule_id="big_taker_trade", period="all").by_window[0]
    long = only(rows, rule_id="hl_smart_move", period="all").by_window[0]
    assert (short.filled, short.sample_tag) == (30, "low_confidence")
    assert (short.win_rate_pct, long.win_rate_pct) == (0, 100)
    assert short.edge_pct == pytest.approx(-(long.edge_pct or 0), abs=1e-3)


def test_too_few_samples_only_show_the_count(rig: Rig) -> None:
    rig.feed(ramp(T0, 4 * 24 * 60))
    window = only(rig.at(T0 + 4 * DAY_MS, many(29)).rows, period="all").by_window[0]
    assert (window.filled, window.sample_tag, window.win_rate_pct) == (29, "insufficient", None)


def test_rows_beyond_the_cap_drop_the_smallest_samples() -> None:
    rig = Rig(rules=RULES.model_copy(update={"max_rows": 2}))
    events = [sentinel(T0 + i * MINUTE_MS, f"{rule}{i}", rule_id=rule)
              for n, rule in enumerate(("a", "b", "c"), start=1) for i in range(n)]  # fmt: skip
    rows = rig.at(T0 + HOUR_MS, events).rows
    assert [(r.rule_id, r.n) for r in rows] == [("c", 3), ("c", 3)]


# ---------------------------------------------------------------- 基准
def test_baseline_covers_every_finished_official_slot_since_the_first_live_event(rig: Rig) -> None:
    rig.feed(ramp(T0, 2 * 24 * 60))
    older = sentinel(T0, "older", rule_version="chain-sentinel-rules-v1")
    first = sentinel(T0 + 5 * HOUR_MS, "first")
    last = sentinel(T0 + 18 * HOUR_MS, "last")  # 停机后一次补登多条：起点仍是最早的那条
    block = rig.at(T0 + DAY_MS + 15 * MINUTE_MS, [older, last, first])
    n = {b.window_h: b.n for b in block.baseline if b.period == "all"}
    assert n == {1: 4, 4: 4, 24: 0, 72: 0}, "8、12、16、20 点；旧版本的事件不把起点往前拉"
    slots = [x.t_ms for x in rig.store.baseline_labels("outcomes-v1", 1, 0)]
    assert slots == [T0 + h * HOUR_MS for h in (8, 12, 16, 20)]


def test_baseline_outlives_the_minute_bars_and_a_restart(rig: Rig) -> None:
    rig.feed(ramp(T0, 40 * 24 * 60, 50_000.0))
    now = T0 + 40 * DAY_MS
    before = rig.at(now, [sentinel(T0, "first")])
    assert {(b.period, b.n) for b in before.baseline if b.window_h == 1} == {
        ("30d", 30 * 6 - 1), ("all", 40 * 6),
    }  # fmt: skip
    rig.market.bars = ()
    rig.quote(now)
    rig.restart()
    assert rig.at(now) == before


def test_baseline_slots_without_data_are_left_out_not_guessed(rig: Rig) -> None:
    def gap(bar: MktBar1m) -> bool:
        return T0 + 8 * HOUR_MS <= bar.open_ms < T0 + 9 * HOUR_MS

    rig.feed([b for b in ramp(T0, 24 * 60) if not gap(b)])
    block = rig.at(T0 + DAY_MS, [sentinel(T0, "first")])
    assert next(b.n for b in block.baseline if (b.period, b.window_h) == ("all", 1)) == 5
    rig.feed(ramp(T0, 24 * 60))
    block = rig.at(T0 + DAY_MS + MINUTE_MS)
    assert next(b.n for b in block.baseline if (b.period, b.window_h) == ("all", 1)) == 6


def test_overdue_baseline_slots_wait_while_the_history_is_still_coming(rig: Rig) -> None:
    """行情服务停机几天后重启，历史补齐之前缺的格不作废：同一个进程里补上了就照算。"""
    now = T0 + 10 * DAY_MS
    rig.quote(now)
    rig.at(now, [sentinel(T0, "first")])
    rig.feed(ramp(T0, 10 * 24 * 60))
    block = rig.at(now + MINUTE_MS)
    assert next(b.n for b in block.baseline if (b.period, b.window_h) == ("all", 1)) == 60


def test_written_off_baseline_slots_are_not_read_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = T0 + 10 * DAY_MS
    rig.store.insert_sentinel_events([sentinel(T0, "first")])
    rig.settled_at(now)
    asked: list[int] = []
    real = type(rig.market).bars_1m

    def spy(self: object, venue: str, market: str, symbol: str, lo: int, hi: int) -> object:
        asked.extend([lo] if lo else [])  # 从 0 起的是「最新一根」那种查询
        return real(rig.market, venue, market, symbol, lo, hi)

    monkeypatch.setattr(type(rig.market), "bars_1m", spy)
    rig.quote(now + MINUTE_MS)
    rig.at(now + MINUTE_MS)
    # 72 小时窗口的格要到期满 48 小时才作废，所以最早还会再读 5 天前的那一天
    assert min(asked) >= now - 5 * DAY_MS


def test_the_same_moment_gives_the_same_block_whatever_came_later(rig: Rig) -> None:
    """截断重算：之后的事件、K 线、结果都不影响那一刻的块。"""
    at = T0 + 3 * DAY_MS + SETTLE  # 刚走完窗口的那一格也过了等待期
    rig.feed(ramp(T0, 3 * 24 * 60 + 15))
    first = rig.at(at, many(34))
    rig.feed(ramp(at, 4 * 24 * 60, 10_000.0))
    rig.at(at + 4 * DAY_MS, [sentinel(at + HOUR_MS, "later")])
    rig.restart()
    assert rig.at(at) == first
