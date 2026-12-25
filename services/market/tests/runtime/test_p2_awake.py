"""数据源「已中断多久」从哪算起：自己睡着的那段不算，恢复之后一轮接一轮地保持住。

电脑合盖时没有人在取数；按墙上时钟减最近一次成功，每晚合盖都会往事件流里灌一批假的中断。
"""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from market.domain import SourceHealth
from market.runtime.p2.awake import AwakeWatch
from market.runtime.p2.ledger import pause_limit_ms
from market.runtime.tuning import Tuning
from market.sentinel.rules.data_health import data_health
from market.sentinel.types import Candidate, EngineCfg, Snapshot

MIN = 60_000
HOUR = 60 * MIN
T0 = 1_798_200_000_000
LIMIT = 3 * MIN


class Feed:
    """一轮接一轮地跑规则；`last_ok` 是那个一直取不到的源最近一次成功。"""

    def __init__(self, cfg: EngineCfg, last_ok_ms: int) -> None:
        self.watch = AwakeWatch(LIMIT)
        self.last_ok_ms = last_ok_ms
        self.ok = False
        self._rule = cfg.rule("data_health")
        self._prev: Snapshot | None = None

    def round(self, now_ms: int) -> list[Candidate]:
        since_ms = self.watch.tick(now_ms)
        health = (SourceHealth("okx.rest", ok=self.ok, last_ok_ms=self.last_ok_ms),)
        snapshot = Snapshot(
            now_ms, "BTC", None, frozenset({"health"}),
            health=self.watch.on_this_clock(health, now_ms), health_since_ms=since_ms,
        )  # fmt: skip
        found = data_health(snapshot, self._prev, self._rule)
        self._prev = snapshot
        return found


def test_a_steady_run_has_no_starting_point_of_its_own() -> None:
    watch = AwakeWatch(LIMIT)
    assert [watch.tick(T0 + n * MIN) for n in range(4)] == [None] * 4
    assert watch.tick(T0 + 3 * MIN + LIMIT) is None  # 正好到界不算中断


def test_the_round_after_a_pause_becomes_the_starting_point_and_stays(
    caplog: pytest.LogCaptureFixture,
) -> None:
    watch = AwakeWatch(LIMIT)
    watch.tick(T0)
    woke = T0 + LIMIT + 1
    with caplog.at_level(logging.INFO):
        assert [watch.tick(woke + n * MIN) for n in range(3)] == [woke] * 3
    (said,) = [r.ctx for r in caplog.records if r.getMessage() == "p2_health_since_reset"]  # type: ignore[attr-defined]
    assert (said["last_ms"], said["gap_ms"], said["limit_ms"]) == (T0, LIMIT + 1, LIMIT)
    assert said["reason"] == "paused"
    again = woke + 2 * MIN + HOUR
    assert watch.tick(again) == again


def test_the_rounds_of_a_real_night_report_nothing(sentinel_cfg: EngineCfg) -> None:
    """2026-12-25 那次合盖的各轮时刻：当天按墙钟报了 16 条，全是睡着没去取。"""
    rounds = [1_798_187_074_400, 1_798_187_408_893, 1_798_188_308_840, 1_798_193_249_750,
              1_798_195_694_960, 1_798_195_754_928, 1_798_195_814_932]  # fmt: skip
    feed = Feed(sentinel_cfg, rounds[0])
    assert [feed.round(now_ms) for now_ms in rounds] == [[]] * len(rounds)


def test_a_source_that_stays_down_is_reported_once_after_a_full_wait(
    sentinel_cfg: EngineCfg,
) -> None:
    """醒来后真的一直取不到：从恢复的那一轮起满 5 分钟照报一次，时长也从那时算。"""
    feed = Feed(sentinel_cfg, T0)
    feed.round(T0 + MIN)
    woke = T0 + 8 * HOUR
    found = [feed.round(woke + n * MIN) for n in range(20)]
    assert [n for n, items in enumerate(found) if items] == [6]
    ((only,),) = [items for items in found if items]
    assert "已 6 分钟没有成功响应" in only.lines[0]


def test_a_success_after_waking_up_takes_over_as_the_starting_point(
    sentinel_cfg: EngineCfg,
) -> None:
    feed = Feed(sentinel_cfg, T0)
    feed.round(T0 + MIN)
    woke = T0 + 8 * HOUR
    feed.last_ok_ms = woke + 4 * MIN
    found = [feed.round(woke + n * MIN) for n in range(4, 12)]
    assert [n for n, items in enumerate(found, start=4) if items] == [10]


def test_a_clock_set_back_does_not_leave_the_starting_point_in_the_future(
    sentinel_cfg: EngineCfg, caplog: pytest.LogCaptureFixture
) -> None:
    """钟快了 6 小时又校正回来：恢复点与最近一次成功都落在未来，照用就要 6 小时后才报得出来。"""
    feed = Feed(sentinel_cfg, T0 + 6 * HOUR)
    with caplog.at_level(logging.INFO):
        feed.round(T0)
        feed.round(T0 + 6 * HOUR)  # 钟往前跳，看起来像睡了一觉
        found = [feed.round(T0 + n * MIN) for n in range(1, 20)]
    assert [n for n, items in enumerate(found, start=1) if items] == [7]
    reasons = [r.ctx["reason"] for r in caplog.records if r.getMessage() == "p2_health_since_reset"]  # type: ignore[attr-defined]
    assert reasons == ["paused", "clock_back"]


@pytest.mark.parametrize(
    ("minutes", "reported"),
    [(tuple(range(1, 400)), 7), ((*range(1, 6), *range(3, 400)), 9)],
    ids=["set_back_once", "set_back_twice"],
)
def test_an_outage_across_a_clock_correction_is_reported_exactly_once(
    sentinel_cfg: EngineCfg, minutes: tuple[int, ...], reported: int
) -> None:
    """钟拨回 6 小时（第二例几分钟后又拨回 2 分钟），源一直断着，一直跑到追上旧读数之后。

    从最后一次校正起满触发线报一次：不能等追上旧读数才报，追上时也不能把同一次中断再报一遍。
    """
    feed = Feed(sentinel_cfg, T0 + 6 * HOUR)
    feed.round(T0 + 6 * HOUR)
    found = [n for n in minutes if feed.round(T0 + n * MIN)]
    assert found == [reported]


def test_a_success_later_than_the_round_itself_is_kept_as_it_is() -> None:
    """一轮跑到一半睡过去、醒来才取到：成功的时刻比这一轮晚几个小时，是真的，不能改。"""
    watch = AwakeWatch(LIMIT)
    watch.tick(T0)
    watch.tick(T0 + HOUR)
    ahead = (SourceHealth("okx.rest", ok=False, last_ok_ms=T0 + 9 * HOUR),)
    assert watch.on_this_clock(ahead, T0 + HOUR) == ahead


def test_only_readings_from_the_old_clock_are_moved(caplog: pytest.LogCaptureFixture) -> None:
    watch = AwakeWatch(LIMIT)
    watch.tick(T0 + 6 * HOUR)
    back = T0 + MIN
    assert watch.tick(back) == back
    old = SourceHealth("okx.rest", ok=False, last_ok_ms=T0 + 6 * HOUR, error="断了")
    fresh = SourceHealth("bybit.rest", ok=True, last_ok_ms=back + 2_000)
    never = SourceHealth("deribit.rest", ok=False)
    with caplog.at_level(logging.INFO):
        for _ in range(2):  # 认出来只记一次日志
            moved = watch.on_this_clock((old, fresh, never), back)
            assert moved == (replace(old, last_ok_ms=back), fresh, never)
    (said,) = [r.ctx for r in caplog.records if r.getMessage() == "p2_health_old_clock"]  # type: ignore[attr-defined]
    assert said["readings"] == {"okx.rest": T0 + 6 * HOUR}
    assert (said["now_ms"], said["ahead_ms"], said["since_ms"]) == (back, T0 + 6 * HOUR, back)


def test_a_success_after_the_correction_is_taken_as_it_is() -> None:
    """校正之后又成功过就用新的读数，哪怕它比这一轮晚：那一轮跑到一半睡过去了，是真的。"""
    watch = AwakeWatch(LIMIT)
    watch.tick(T0 + 6 * HOUR)
    watch.tick(T0)
    old = SourceHealth("okx.rest", ok=False, last_ok_ms=T0 + 6 * HOUR)
    assert watch.on_this_clock((old,), T0) != (old,)
    for later_ms in (T0 + 2 * MIN, T0 + 9 * HOUR):
        again = replace(old, last_ok_ms=later_ms)
        assert watch.on_this_clock((again,), T0 + MIN) == (again,)


def test_an_entry_that_only_appears_later_is_recognised_as_well() -> None:
    """回补这类来源出了问题才有条目：校正那几轮看不到它，之后带着旧时钟的读数冒出来，也得认得。"""
    watch = AwakeWatch(LIMIT)
    for now_ms in (T0 + 6 * HOUR, T0 + 2 * MIN, T0):  # 连着校正两次，后一次只差两分钟
        watch.tick(now_ms)
        assert watch.on_this_clock((), now_ms) == ()
    late = SourceHealth("market.backfill", ok=False, last_ok_ms=T0 + 6 * HOUR)
    for now_ms in (T0 + HOUR, T0 + 7 * HOUR):  # 认出之后，追上旧时刻也不放过
        assert watch.on_this_clock((late,), now_ms) == (replace(late, last_ok_ms=T0),)


@pytest.mark.parametrize(("cycle_s", "minutes"), [(20, 3), (60, 3), (300, 15)])
def test_a_long_cycle_is_not_a_pause(cycle_s: int, minutes: int) -> None:
    """主周期配得长时，相邻两轮本来就隔得久，按三个周期算。"""
    assert pause_limit_ms(Tuning(), cycle_s) == minutes * MIN
