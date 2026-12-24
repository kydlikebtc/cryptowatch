"""哨兵事后表现任务：登记、到期、不用含触发时刻的条、覆盖率、放弃、配置与装配。"""

from __future__ import annotations

import itertools
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from contract import MAX_STATS_ROWS, BlockEnvelope, SentinelStatsBlock, build_envelope
from market.config import Settings
from market.p4.api import NOTHING, CycleCtx, P4Job
from market.p4.hooks import P4Runtime
from market.p4.outcomes_job import OutcomesJob, build_job
from market.p4.scheduler import SourceScheduler, Timing
from market.p4.storage import P4Store
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.outcomes import OutcomeEvent
from quant.rules import RulesError

from ..helpers import DAY, HOUR, MIN, T0, bar, bars
from .rig import BLOCK, TRIGGER, VERSION, Rig, due, flat, many, sentinel, step, with_rules


# ---------------------------------------------------------------- 登记
def test_every_cycle_registers_new_events_except_system_ones(rig: Rig) -> None:
    first, noise = sentinel(T0, "a"), sentinel(T0, "health", cat="system")
    rig.run(T0, [first, noise])
    assert rig.registered() == {first.id}
    later = sentinel(T0 + MIN, "b")
    assert rig.run(T0 + MIN, [later]) == NOTHING  # 没到出块周期，照样登记
    assert rig.registered() == {first.id, later.id}
    rig.run(T0 + 2 * MIN, [later])
    assert len(rig.store.outcome_events(0, 2**60)) == 2


def test_registered_copy_keeps_the_fields_used_as_aggregation_keys(rig: Rig) -> None:
    event = sentinel(TRIGGER, dir=-1, severity="alert", price=None, cat="structure")
    rig.run(TRIGGER, [event])
    (copy,) = rig.store.outcome_events(0, 2**60)
    assert copy == OutcomeEvent(event.id, "price_spike", VERSION, "structure", -1, "alert",
                                TRIGGER, None, "live")  # fmt: skip


def test_events_already_in_the_p2_table_are_picked_up_on_the_first_run(rig: Rig) -> None:
    old = [sentinel(T0 - DAY, "old"), sentinel(T0 - 2 * DAY, "sys", cat="system")]
    rig.repo.insert_sentinel_events(old)
    rig.run(T0)
    assert rig.registered() == {old[0].id}


def test_an_event_missed_by_a_failed_cycle_is_picked_up_by_the_next_round(rig: Rig) -> None:
    rig.run(T0)
    missed = sentinel(T0 + MIN, "missed")
    rig.repo.insert_sentinel_events([missed])  # P4 那一轮整个失败，没拿到它
    assert rig.run(T0 + 2 * MIN) == NOTHING
    assert rig.registered() == set()
    rig.block(T0 + 15 * MIN)
    assert rig.registered() == {missed.id}


# ---------------------------------------------------------------- 回填纪律
def test_nothing_is_filled_before_window_plus_settle_delay(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 3 * 60))
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    rig.fresh_block(due(TRIGGER, 1) - 1)
    assert rig.outcome(event, 1) is None
    rig.fresh_block(due(TRIGGER, 1))
    assert rig.outcome(event, 1) is not None
    assert rig.outcome(event, 4) is None


def test_the_bar_containing_the_trigger_is_never_used(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 60))
    # 触发所在的 15m 条里有极端价：触发前的、触发后的都不许进结果
    rig.repo.upsert_bars_1m([bar(T0 + 2 * MIN, 1.0), bar(T0 + 9 * MIN, 999_999.0)])
    event = sentinel(TRIGGER, price=100_007.0)
    rig.run(TRIGGER, [event])
    rig.fresh_block(due(TRIGGER, 1))
    got = rig.outcome(event, 1)
    assert got is not None
    assert (got.used, got.expected, got.entry_px) == (3, 3, 100_007.0)
    assert got.ret_pct == pytest.approx((100_059 / 100_007 - 1) * 100)
    assert got.mfe_pct == pytest.approx((100_060 / 100_007 - 1) * 100)
    assert got.mae_pct == pytest.approx((100_014 / 100_007 - 1) * 100)
    assert got.filled_ms == due(TRIGGER, 1)


def test_bars_after_the_window_never_leak_into_the_outcome(rig: Rig) -> None:
    """同一条事件，回填时库里有没有窗口之后的数据，结果相同。"""
    event = sentinel(TRIGGER)
    rig.repo.upsert_bars_1m(bars(T0, 60))
    rig.repo.upsert_bars_1m(flat(T0 + 65 * MIN, T0 + 3 * HOUR, 1.0))  # 窗口之后暴跌
    rig.run(TRIGGER, [event])
    rig.fresh_block(T0 + 3 * HOUR)
    got = rig.outcome(event, 1)
    assert got is not None
    assert got.mae_pct == pytest.approx((100_014 / 100_000 - 1) * 100)


def test_missing_price_falls_back_to_the_first_minute_open_after_the_trigger(rig: Rig) -> None:
    rig.repo.upsert_bars_1m([replace(b, open=b.open - 0.5) for b in bars(T0, 60)])
    event = sentinel(TRIGGER, price=None)
    rig.run(TRIGGER, [event])
    rig.fresh_block(due(TRIGGER, 1))
    got = rig.outcome(event, 1)
    assert got is not None
    assert got.entry_px == 100_007.5  # 00:07:20 触发，第一根是 00:08 那根的开盘


def test_a_minute_bar_long_after_the_trigger_is_not_a_trigger_price(rig: Rig) -> None:
    """行情断了 20 分钟才恢复：那时的开盘价已经不是触发价，按没有价格处理。"""
    rig.repo.upsert_bars_1m(bars(T0 + 28 * MIN, 5 * 60))
    event = sentinel(TRIGGER, price=None)
    rig.run(TRIGGER, [event])
    rig.feed(due(TRIGGER, 4) + 48 * HOUR)
    rig.fresh_block(due(TRIGGER, 4) + 48 * HOUR + 1)
    assert rig.outcome(event, 4) is None
    assert rig.gave_up()[event.id, 4] == "no_price"


def test_low_coverage_waits_then_gives_up_once_and_for_all(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 30))  # 1 小时窗口缺后半段
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    deadline = due(TRIGGER, 1) + 48 * HOUR
    rig.feed(deadline)
    rig.fresh_block(due(TRIGGER, 1))
    rig.fresh_block(deadline)
    assert rig.gave_up() == {}
    assert rig.outcome(event, 1) is None
    rig.fresh_block(deadline + 1)
    assert rig.gave_up()[event.id, 1] == "low_coverage"
    rig.repo.upsert_bars_1m(bars(T0, 60))  # 之后数据补上了也不再翻案
    rig.fresh_block(deadline + HOUR)
    assert rig.outcome(event, 1) is None


def test_data_that_arrives_before_the_deadline_is_still_filled(rig: Rig) -> None:
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    rig.fresh_block(due(TRIGGER, 1))
    rig.repo.upsert_bars_1m(bars(T0, 60))
    rig.fresh_block(due(TRIGGER, 1) + 40 * HOUR)
    got = rig.outcome(event, 1)
    assert got is not None
    assert got.filled_ms == due(TRIGGER, 1) + 40 * HOUR


def test_a_quarter_hour_bar_with_missing_minutes_counts_as_missing(rig: Rig) -> None:
    """15m 条由 1m 聚合：只有 5 分钟的条不能算一整根。"""
    whole = bars(T0, 60)
    rig.repo.upsert_bars_1m([b for b in whole if not T0 + 30 * MIN <= b.open_ms < T0 + 40 * MIN])
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    rig.fresh_block(due(TRIGGER, 1))
    assert rig.outcome(event, 1) is None
    rig.repo.upsert_bars_1m([b for b in whole if b.open_ms != T0 + 33 * MIN])  # 只缺一分钟：够
    rig.fresh_block(due(TRIGGER, 1) + HOUR)
    assert rig.outcome(event, 1) is not None


def test_nothing_is_given_up_while_p2_is_still_waiting_for_the_backfill(rig: Rig) -> None:
    """停机几天后重启：回补还没做完时缺的数据不算数，不能就此放弃。"""
    event = sentinel(TRIGGER)
    rig.repo.insert_sentinel_events([event])
    now = due(TRIGGER, 72) + 60 * HOUR
    rig.block(now, ready=False)
    assert rig.gave_up() == {}
    rig.repo.upsert_bars_1m(bars(T0, 75 * 60))  # 回补完成，P2 就绪：不等下个周期，立刻再算
    rig.block(now + MIN)
    assert [rig.outcome(event, h) is not None for h in (1, 4, 24, 72)] == [True] * 4
    assert rig.gave_up() == {}


@pytest.mark.parametrize(
    ("wake_every", "online"), [(60 * HOUR, True), (13 * MIN, False), (4 * MIN, False)],
    ids=["asleep", "short-offline-wakes", "awake-but-offline"],
)  # fmt: skip
def test_nothing_is_given_up_right_after_the_machine_sleeps_for_days(
    rig: Rig, wake_every: int, online: bool
) -> None:
    """进程没重启、P2 一直就绪：醒来先补到最近一天，更早的缺口要等下一次每小时的回补。

    合着盖子时可能每十几分钟就醒一下、只是没有网：开盖那一轮离上一轮并不久，行情却断了几天。
    """
    event = sentinel(TRIGGER)
    rig.repo.upsert_bars_1m(bars(T0, 30))
    for minute in range(3):
        rig.run(TRIGGER + minute * MIN, [event] if minute == 0 else ())
    slept, woke = due(TRIGGER, 72), due(TRIGGER, 72) + 60 * HOUR
    for now in range(slept, woke, wake_every):
        rig.run(now)
    if online:
        rig.feed(woke)
    rig.run(woke)
    for minute in range(2, 122, 2):
        rig.feed(woke + minute * MIN)
        rig.run(woke + minute * MIN)
    assert rig.gave_up() == {}
    rig.repo.upsert_bars_1m(bars(T0, 24 * 60))  # 回补补上了头一天
    for minute in range(122, 142, 2):
        rig.feed(woke + minute * MIN)
        rig.run(woke + minute * MIN)
    assert [rig.outcome(event, h) is not None for h in (1, 4, 24)] == [True] * 3
    assert set(rig.gave_up()) == {(event.id, 72)}  # 过了观察期还缺的才是真缺


@pytest.mark.parametrize(
    ("interval_s", "gaps"), [(3600, [HOUR]), (60, [*[MIN] * 100, 30 * MIN])],
    ids=["long-cycle", "naps-every-two-hours"],
)  # fmt: skip
def test_the_verdict_is_not_postponed_forever(
    rig: Rig, interval_s: int, gaps: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    """主周期很长、或每用一个多小时就合一次盖：短睡的缺口醒来就补齐，不能让结论永远等下去。"""
    rig.settings = rig.settings.model_copy(update={"interval_s": interval_s})
    rig.restart()
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    now, wait = due(TRIGGER, 1) + 47 * HOUR, itertools.cycle(gaps)
    while now < due(TRIGGER, 1) + 53 * HOUR:
        rig.feed(now)
        rig.run(now)
        now += next(wait)
    assert (event.id, 1) in rig.gave_up()
    assert caplog.messages.count("outcome_give_up") == len(rig.gave_up())  # 真放弃才说，只说一次


def test_a_failed_read_right_after_waking_does_not_forget_the_sleep(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = sentinel(TRIGGER)
    rig.run(TRIGGER, [event])
    woke = due(TRIGGER, 72) + 60 * HOUR
    rig.feed(woke)

    def broken(*args: Any) -> Any:
        raise StorageError("读不到")

    with monkeypatch.context() as patch:
        patch.setattr(rig.repo, "bar_1m_bounds", broken)
        with pytest.raises(StorageError):
            rig.run(woke)
    rig.run(woke + MIN)
    assert rig.gave_up() == {}


# ---------------------------------------------------------------- 配置与装配
@pytest.mark.parametrize(
    "changes", [{"min_n": 20}, {"ok_n": 90}, {"max_rows": MAX_STATS_ROWS + 1}], ids=str
)
def test_rules_that_contradict_the_contract_are_rejected_at_startup(
    store: P4Store, settings: Settings, tmp_path: Path, changes: dict[str, object]
) -> None:
    """展示门槛写死在契约里：规则文件改了它，每一轮出块都会被拒，不如启动时就说清楚。"""
    with pytest.raises(RulesError, match=next(iter(changes))):
        build_job(with_rules(settings, tmp_path, **changes), store)


def test_a_rules_directory_without_the_file_is_a_configuration_error(
    store: P4Store, settings: Settings, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(RulesError):
        build_job(settings.model_copy(update={"p4_rules_dir": empty}), store)


def test_a_store_that_cannot_mark_rebuilt_events_is_reported_not_guessed(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    class Plain:
        """只有协议里的读取方法，没有「重建出来的」标记。"""

        def __init__(self, repo: MarketRepo) -> None:
            self.sentinel_events = repo.sentinel_events
            self.bars_1m = repo.bars_1m
            self.bar_1m_bounds = repo.bar_1m_bounds

    rig.repo.insert_sentinel_events([sentinel(T0)])
    plain: Any = Plain(rig.repo)
    deps = replace(rig.deps(T0 + HOUR), market=plain)
    ctx = CycleCtx(T0 + HOUR, {}, step(T0 + HOUR))
    block = rig.job.run(ctx, deps).extra[BLOCK]
    assert isinstance(block, SentinelStatsBlock)
    assert [r.source for r in block.rows] == ["live", "live"]
    assert "outcome_rebuilt_marks_unsupported" in caplog.messages


@pytest.fixture
def runtime(rig: Rig) -> P4Runtime:
    return P4Runtime(
        scheduler=SourceScheduler((), Timing(0.05, 60, 0)), feeds=(), jobs=(rig.job,),
        make_deps=rig.deps,
    )  # fmt: skip


def test_the_runtime_accepts_the_block_and_it_fits_an_envelope(
    rig: Rig, runtime: P4Runtime
) -> None:
    assert isinstance(rig.job, P4Job)
    assert isinstance(rig.job, OutcomesJob)
    rig.repo.upsert_bars_1m(bars(T0, 4 * 24 * 60))
    rig.repo.insert_sentinel_events(many(31))
    now = T0 + 4 * DAY
    out = runtime.on_cycle(CycleCtx(now, {}, step(now)))
    assert out.failed == ()
    assert dict(out.cadences) == {BLOCK: 900}
    envelope: BlockEnvelope[Any] = build_envelope(
        BLOCK, out.extra[BLOCK], generated_ms=now, cadence_s=out.cadences[BLOCK]
    )
    assert envelope.schema_version == "sentinel_stats-1.0"
