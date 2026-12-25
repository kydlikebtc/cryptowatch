"""`UniverseRunner`：在假时间里跑完整的常驻循环与 `run_once`。"""

from __future__ import annotations

import asyncio
import itertools
from collections import Counter
from collections.abc import Callable, Coroutine, Sequence
from typing import Any

import pytest

from chain.domain import StreamGap
from chain.errors import StorageError
from chain.testing import (
    NOW_MS,
    MemoryChainStore,
    default_rules,
    make_account,
    make_address_row,
    make_ctx,
    make_leader_row,
    make_position,
    make_trade,
    synthetic_address,
)
from chain.universe.runner import LEADERBOARD_META_KEY

from .fake_world import Desk
from .virtual import run_virtual

RULES = default_rules().universe
MINUTE = 60_000


def virtual(test: Callable[[], Coroutine[Any, Any, None]]) -> Callable[[], None]:
    """在假时间里跑一个异步测试。"""

    def wrapper() -> None:
        run_virtual(test())

    wrapper.__name__ = test.__name__
    wrapper.__doc__ = test.__doc__
    return wrapper


def _addr(index: int) -> str:
    return synthetic_address(index)


# ---------------------------------------------------------------- 常驻


@virtual
async def test_census_then_steady_polling_and_persistence() -> None:
    desk = Desk(
        sizes={1: 20, 2: -5, 3: 0}, board=[make_leader_row(i, month_vlm=9 - i) for i in (1, 2, 3)]
    )
    await desk.run_for(125)
    seen = Counter(address for _, _, address in desk.info.sent)
    assert [a for _, category, a in desk.info.sent if category == "cold"] == [
        _addr(1), _addr(2), _addr(3),
    ]  # fmt: skip
    assert (seen[_addr(1)], seen[_addr(2)], seen[_addr(3)]) == (2, 2, 1)
    rows = {row.address: row for row in desk.store.addresses()}
    assert (rows[_addr(1)].tier, rows[_addr(3)].tier) == ("hot", "cold")
    assert (rows[_addr(1)].last_ok_ms or 0) >= NOW_MS + 120_000
    assert desk.store.get_meta(LEADERBOARD_META_KEY) == "v1"
    assert len(desk.sink.of("on_account")) == 5
    snapshot = desk.runner.snapshot()
    assert {p.position.address for p in snapshot.positions} == {_addr(1), _addr(2)}
    assert snapshot.leaderboard_last_ok_ms == NOW_MS


@virtual
async def test_restart_continues_from_the_store() -> None:
    first = Desk(sizes={1: 20}, board=[make_leader_row(1)])
    await first.run_for(10)
    second = Desk(sizes={1: 20}, board=[make_leader_row(1)], store=first.store)
    await second.run_for(10)
    # 排行榜没变、地址刚查过：一个请求都不用发。
    assert second.info.sent == []
    assert second.board.base.called("fetch") == [("fetch", "v1")]
    assert second.runner.snapshot().universe_n == 1


@virtual
async def test_trades_reach_the_sink_with_sizes_before_the_trade() -> None:
    desk = Desk(sizes={1: 20}, rows=[make_address_row(1, tier="hot")])

    async def script() -> None:
        await asyncio.sleep(5)
        now = desk.clock.now_ms()
        desk.stream.trade_queue.put_nowait(make_trade(1, 1, 7, 0.1, ts_ms=now))
        desk.stream.trade_queue.put_nowait(make_trade(2, 1, 7, 0.2, ts_ms=now + 1))
        desk.stream.trade_queue.put_nowait(make_trade(3, 7, 8, 0.01, ts_ms=now + 2))

    await asyncio.gather(desk.run_for(20), script())
    trades = desk.sink.of("on_trade")
    assert [tid for tid, _ in trades] == [1, 2]
    assert trades[0][1] == {_addr(1): 20}
    assert trades[1][1] == {_addr(1): pytest.approx(20.1)}
    causes = [seen.cause for seen in desk.sink.of("on_account")]
    assert causes == ["poll", "trade"]
    event_at = [ts for ts, category, _ in desk.info.sent if category == "event"]
    assert NOW_MS + 13_000 <= event_at[0] <= NOW_MS + 14_000


@virtual
async def test_unknown_big_trader_is_probed() -> None:
    desk = Desk(sizes={7: 40})
    desk.stream.trade_queue.put_nowait(make_trade(1, 7, 7, 1, ts_ms=NOW_MS))
    await desk.run_for(5)
    assert [(category, a) for _, category, a in desk.info.sent] == [("probe", _addr(7))]
    row = desk.store.addresses()[0]
    assert (row.address, row.source, row.tier) == (_addr(7), "trades", "hot")


@virtual
async def test_gap_is_forwarded_and_the_hot_layer_rescanned() -> None:
    rows = [make_address_row(i, tier="hot", last_polled_ms=NOW_MS) for i in (1, 2)]
    desk = Desk(sizes={1: 9, 2: 9}, rows=rows)
    gap = StreamGap("BTC", NOW_MS - 9_000, NOW_MS)
    desk.stream.trade_queue.put_nowait(gap)
    await desk.run_for(5)
    assert desk.sink.of("on_gap") == [gap]
    assert Counter(category for _, category, _ in desk.info.sent) == {"cold": 2}


@virtual
async def test_429_silences_every_request_for_five_seconds() -> None:
    board = [make_leader_row(i, month_vlm=1e6 - i) for i in range(1_500)]
    desk = Desk(board=board)
    desk.info.limit_after_ms = [NOW_MS + 60_000]
    await desk.run_for(180)
    hit = desk.budget.usage()
    assert hit.n_429_24h == 1
    sent = [ts for ts, _, _ in desk.info.sent]
    after = [ts for ts in sent if ts >= NOW_MS + 60_000]
    start = next(ts for ts, later in itertools.pairwise(after) if later - ts > 4_000)
    resumed = next(ts for ts in after if ts > start)
    assert resumed - start >= 4_600  # 429 在请求发出 0.4 秒之后才知道
    half = [ts for ts in sent if resumed <= ts < resumed + 55_000]
    assert len(half) * 2 <= 55 * 860 / 60 / 2 + 2
    # 没有重试风暴：每个地址至多因为那次 429 多查一次。
    counts = Counter(address for _, _, address in desk.info.sent)
    assert max(counts.values()) <= 2
    assert sum(count - 1 for count in counts.values()) <= 1


@virtual
async def test_one_bad_address_does_not_stop_the_others() -> None:
    rows = [make_address_row(i, tier="hot") for i in (1, 2, 3)]
    desk = Desk(sizes={1: 9, 2: 9, 3: 9}, rows=rows)
    desk.info.failing = {_addr(1)}
    desk.info.crash = {_addr(2)}
    await desk.run_for(125)
    ok = {seen.state.address for seen in desk.sink.of("on_account")}
    assert ok == {_addr(3)}
    by_address = {row.address: row for row in desk.store.addresses()}
    assert by_address[_addr(1)].fail_count >= 1
    assert by_address[_addr(2)].fail_count >= 1


@virtual
async def test_broken_sink_and_broken_stream_do_not_stop_the_runner() -> None:
    desk = Desk(sizes={1: 9}, rows=[make_address_row(1, tier="hot")])
    desk.sink.broken = {"on_account", "on_trade", "refresh_profile"}
    desk.runner.set_profile_queue([_addr(1), _addr(2)])

    async def script() -> None:
        await asyncio.sleep(3)
        desk.stream.trade_queue.put_nowait(ValueError("解析失败"))
        now = desk.clock.now_ms()
        desk.stream.trade_queue.put_nowait(make_trade(1, 1, 7, 0.1, ts_ms=now))

    await asyncio.gather(desk.run_for(130), script())
    assert len(desk.sink.of("on_trade")) == 1
    assert len(desk.sink.of("on_account")) >= 2
    assert desk.sink.of("refresh_profile")[0] == _addr(1)


@virtual
async def test_ctx_falls_back_to_rest_only_when_the_stream_is_silent() -> None:
    desk = Desk()

    async def feed() -> None:
        for second in range(0, 150, 10):
            desk.stream.ctx_queue.put_nowait(make_ctx(ts_ms=desk.clock.now_ms()))
            await asyncio.sleep(10 if second < 140 else 0)

    await asyncio.gather(desk.run_for(320), feed())
    # 最后一条在 140 秒：180 秒那次检查还不到 60 秒，240 秒时兜底，300 秒再兜底一次。
    assert desk.info.ctx_calls == 2
    assert desk.runner.snapshot().ctx is not None


@virtual
async def test_failed_ctx_poll_is_survivable() -> None:
    desk = Desk()
    desk.info.down = True
    await desk.run_for(70)
    assert desk.info.ctx_calls == 1
    assert desk.runner.snapshot().ctx is None


@virtual
async def test_user_stream_follows_pinned_and_tagged_addresses() -> None:
    pinned = RULES.model_copy(update={"pinned": (_addr(1),)})
    desk = Desk(rules=pinned, sizes={1: 9, 2: 9})

    async def script() -> None:
        await asyncio.sleep(10)
        now = desk.clock.now_ms()
        desk.stream.account_queue.put_nowait(make_account(1, make_position(1, 8), ts_ms=now))
        desk.stream.account_queue.put_nowait(make_account(1, make_position(1, 7), ts_ms=now - 9))
        desk.stream.trade_queue.put_nowait(make_trade(1, 2, 2, 1, ts_ms=now))
        await asyncio.sleep(5)
        desk.runner.apply_tag(_addr(2), "smart", "v1")
        desk.runner.apply_tag(_addr(9), "smart", "v1")

    await asyncio.gather(desk.run_for(RULES.tiers.retier_s + 10), script())
    assert desk.stream.subscribed[0] == (_addr(1),)
    assert set(desk.stream.subscribed[-1]) == {_addr(1), _addr(2)}
    assert len(desk.stream.subscribed) == 2
    pushed = [o for o in desk.sink.of("on_account") if o.cur.size_base == 8]
    assert [o.cause for o in pushed] == ["poll"]
    assert not [o for o in desk.sink.of("on_account") if o.cur.size_base == 7]


@virtual
async def test_user_stream_failure_is_retried_and_does_not_affect_polling() -> None:
    desk = Desk(rules=RULES.model_copy(update={"pinned": (_addr(1),)}), sizes={1: 9})
    desk.stream.account_queue.put_nowait(ValueError("订阅被拒"))
    await desk.run_for(20)
    assert len(desk.stream.subscribed) == 2
    assert desk.info.sent != []


@virtual
async def test_leaderboard_failure_is_retried_sooner() -> None:
    desk = Desk(board=[make_leader_row(1)])
    desk.board.base.fail = {"fetch"}

    async def script() -> None:
        await asyncio.sleep(10)
        desk.board.base.fail = set()

    await asyncio.gather(desk.run_for(310), script())
    assert len(desk.board.base.called("fetch")) == 2
    assert desk.runner.snapshot().universe_n == 1


# ---------------------------------------------------------------- 排行榜按墙钟

HOUR_S = 3600
HOUR_MS = 3_600_000


def _run_board(
    caplog: pytest.LogCaptureFixture,
    seconds: float,
    *,
    naps: Sequence[tuple[float, int]] = (),
    down_s: tuple[float, float] = (0, 0),
    took_s: float = 0,
) -> tuple[list[float], list[dict[str, Any]]]:
    """常驻运行 `seconds` 秒（循环时间），返回每次取排行榜的时刻与「到点了」的日志。

    `naps` 每项是（循环走到第几秒, 墙钟这一刻多走多少毫秒）：正数是睡了一觉，负数是墙钟被拨回去。
    `down_s` 是断网的区间：排行榜取不到，标的上下文也收不到。
    """

    async def main() -> list[float]:
        desk = Desk(board=[make_leader_row(1)])
        desk.board.down_s, desk.board.took_s = down_s, took_s

        def hear() -> None:
            desk.stream.ctx_queue.put_nowait(make_ctx(ts_ms=desk.clock.now_ms()))

        async def nap(at_s: float, wall_ms: int) -> None:
            await asyncio.sleep(at_s)
            desk.clock.shift_ms += wall_ms
            hear()  # 睡前就收进缓冲区的那条，醒来才处理：不说明网络通了

        async def network() -> None:
            for second in range(int(seconds)):
                desk.info.down = down_s[0] <= second < down_s[1]
                if not desk.info.down:
                    hear()
                await asyncio.sleep(1)

        await asyncio.gather(desk.run_for(seconds), network(), *(nap(*item) for item in naps))
        return desk.board.at_s

    with caplog.at_level("INFO"):
        at_s = run_virtual(main())
    return at_s, [vars(r)["ctx"] for r in caplog.records if r.message == "hl_leaderboard_due"]


def _why(logs: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    return [(due["why"], due["after_failure"]) for due in logs]


def test_leaderboard_is_fetched_once_an_hour(caplog: pytest.LogCaptureFixture) -> None:
    at_s, logs = _run_board(caplog, 4 * HOUR_S - 1)
    assert at_s == [0, 3600, 7200, 10800]
    assert _why(logs) == [("first", False), *[("on_time", False)] * 3]
    assert [due["slept_ms"] for due in logs] == [0, 0, 0, 0]


def test_leaderboard_is_fetched_right_after_a_long_sleep(caplog: pytest.LogCaptureFixture) -> None:
    """2026-12-25 的真事：睡了两个多小时，醒来还要数完剩下的定时器，18 分钟后误报断源。"""
    at_s, logs = _run_board(caplog, 1200 + 3000, naps=[(1200, 3 * HOUR_MS)])
    # 醒来后的下一次检查就去取（先确认网络通了），取到以后不再打。
    assert len(at_s) == 2
    assert 1200 < at_s[1] <= 1200 + 60
    assert _why(logs) == [("first", False), ("overslept", False)]
    woke_ms = 3 * HOUR_MS + 1_200_000
    assert woke_ms <= logs[1]["since_ok_ms"] <= woke_ms + 30_000
    assert logs[1]["late_ms"] == logs[1]["since_ok_ms"] - HOUR_MS
    assert logs[1]["slept_ms"] == 3 * HOUR_MS


@pytest.mark.parametrize("online_s", [2, 8, 13, 19, 72])
@pytest.mark.parametrize("woke_at_s", [1201, 1215, 1229, 1230])  # 每 30 秒检查一次，1230 是同一刻
def test_leaderboard_waits_for_the_network_after_waking(
    caplog: pytest.LogCaptureFixture, woke_at_s: int, online_s: int
) -> None:
    """网络要多久才通没有准数（这几个数是 2026-12-24、25 日真机醒来的实测）：通了再取，一次就成。"""
    at_s, logs = _run_board(
        caplog, 1600, naps=[(woke_at_s, 3 * HOUR_MS)], down_s=(woke_at_s, woke_at_s + online_s)
    )
    assert len(at_s) == 2
    assert online_s <= at_s[1] - woke_at_s <= max(online_s, 30) + 3
    assert _why(logs) == [("first", False), ("overslept", False)]
    waited = [vars(r)["ctx"] for r in caplog.records if r.message == "hl_leaderboard_woke"]
    assert [(item["online"], item["waited_s"] <= online_s + 2) for item in waited] == [(True, True)]


def test_leaderboard_failing_after_a_sleep_is_not_hammered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    at_s, logs = _run_board(caplog, 1200 + 3000, naps=[(1200, 3 * HOUR_MS)], down_s=(1200, 2100))
    # 醒来后 15 分钟里网络都不通：等满 5 分钟还是照试一次（上下文收不到不等于排行榜取不到），
    # 之后每 5 分钟试一次，不是每次检查都试；通了就停。
    assert 300 <= at_s[1] - 1200 <= 335
    waits = [later - earlier for earlier, later in itertools.pairwise(at_s[1:])]
    assert len(waits) == 2
    assert all(300 <= wait <= 330 for wait in waits)
    assert _why(logs) == [
        ("first", False), ("overslept", False), ("on_time", True), ("on_time", True),
    ]  # fmt: skip
    woke = [vars(r)["ctx"]["online"] for r in caplog.records if r.message == "hl_leaderboard_woke"]
    assert woke == [False]


@pytest.mark.parametrize("took_s", [50, 250, 290, 310, 400, 900])
def test_slow_failures_still_rest_five_minutes(
    caplog: pytest.LogCaptureFixture, took_s: float
) -> None:
    """网络很慢、拖了好几分钟才失败：从失败的时刻起歇满 5 分钟，不连着重下 40 MB。"""
    at_s, logs = _run_board(caplog, 5 * HOUR_S, down_s=(0, 5 * HOUR_S), took_s=took_s)
    rests = [later - earlier - took_s for earlier, later in itertools.pairwise(at_s)]
    assert len(rests) >= 10
    assert all(300 <= rest <= 330 for rest in rests)
    # 机器一直醒着，就不能记成睡过头。
    assert _why(logs) == [("first", False), *[("on_time", True)] * len(rests)]


@pytest.mark.parametrize("nap_ms", [41_500, 60_000, HOUR_MS])
@pytest.mark.parametrize("asleep_at_s", [1231, 1235, 1239.5, 1241, 1255, 1269])
def test_leaderboard_is_retried_right_after_the_next_wake(
    caplog: pytest.LogCaptureFixture, asleep_at_s: float, nap_ms: int
) -> None:
    """睡眠途中短暂醒来、网络没通；又睡一会儿才真正醒来，8 秒后网络接通。

    中继从醒来起只宽限 180 秒，所以中间要是取失败过，不能把 5 分钟等完。不论第二次是什么时候睡过去
    的，都要在一分钟内取到，而且至多白试一次。
    """
    at_s, logs = _run_board(
        caplog, 3000, naps=[(1229, 3 * HOUR_MS), (asleep_at_s, nap_ms)],
        down_s=(1229, asleep_at_s + 8),
    )  # fmt: skip
    assert 0 < at_s[-1] - asleep_at_s <= 60
    assert len(at_s) <= 3
    assert {why for why, _ in _why(logs[1:])} == {"overslept"}


def test_leaderboard_request_that_spans_a_sleep_is_retried_at_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """请求发出去以后睡过去，醒来连接已断：下一次检查就重试。"""
    at_s, logs = _run_board(caplog, 300, naps=[(10, HOUR_MS)], down_s=(0, 1), took_s=20)
    assert len(at_s) == 2
    assert 20 + 30 < at_s[1] <= 20 + 30 + 3
    assert _why(logs) == [("first", False), ("overslept", True)]
    assert logs[1]["since_ok_ms"] is None
    assert logs[1]["slept_ms"] == HOUR_MS


def test_leaderboard_survives_the_clock_going_back(caplog: pytest.LogCaptureFixture) -> None:
    at_s, logs = _run_board(caplog, 600 + 3700, naps=[(600, -24 * HOUR_MS)])
    # 往回拨了一天：马上取一次、从新的时刻重新数；不等墙钟自己走回来，也不连着打。
    assert len(at_s) == 3
    assert at_s[1] <= 600 + 30
    assert at_s[2] - at_s[1] == HOUR_S
    assert _why(logs) == [("first", False), ("clock_back", False), ("on_time", False)]


# ---------------------------------------------------------------- 落库与回调


class _FlakyStore(MemoryChainStore):
    """前几次写登记表失败。"""

    failures = 1

    def upsert_addresses(self, rows: Any) -> int:
        if rows and self.failures > 0:
            self.failures -= 1
            raise StorageError("磁盘满了")
        return super().upsert_addresses(rows)


@virtual
async def test_validator_is_saved_only_after_rows_are_persisted() -> None:
    desk = Desk(board=[make_leader_row(1)], store=_FlakyStore())
    await desk.run_for(30)
    # 登记行没落库成功：校验值不能写，否则重启后排行榜「未变化」、这批地址就丢了。
    assert desk.store.get_meta(LEADERBOARD_META_KEY) is None
    assert len(desk.store.addresses()) == 1  # 退出时补写成功


@virtual
async def test_callbacks_are_serialized_in_order() -> None:
    desk = Desk(sizes={1: 9}, rows=[make_address_row(1, tier="hot")])
    desk.sink.slow_s = 0.3

    async def script() -> None:
        await asyncio.sleep(3)
        now = desk.clock.now_ms()
        for tid in range(5):
            desk.stream.trade_queue.put_nowait(make_trade(tid, 1, 7, 0.1, ts_ms=now + tid))

    await asyncio.gather(desk.run_for(12), script())
    assert [tid for tid, _ in desk.sink.of("on_trade")] == [0, 1, 2, 3, 4]


# ---------------------------------------------------------------- 只跑一轮


@virtual
async def test_run_once_spends_at_most_what_it_was_given() -> None:
    desk = Desk(
        sizes=dict.fromkeys(range(40), 10),
        board=[make_leader_row(i, month_vlm=1e6 - i) for i in range(40)],
    )
    await desk.runner.run_once(60)
    assert desk.info.ctx_calls == 1
    assert [a for _, _, a in desk.info.sent] == [_addr(i) for i in range(20)]
    assert len(desk.store.addresses()) == 40
    snapshot = desk.runner.snapshot()
    assert snapshot.ctx is not None
    assert len(snapshot.positions) == 20
    assert desk.stream.subscribed == []


@virtual
async def test_run_once_finishes_the_round_and_each_address_once() -> None:
    rows = [make_address_row(i, tier="hot") for i in range(200)]
    desk = Desk(sizes=dict.fromkeys(range(200), 10), rows=rows)
    desk.info.failing = {_addr(5)}
    desk.runner.set_profile_queue([_addr(1)])
    await desk.runner.run_once(10_000)
    # 热层配额 300 / 分：200 个地址要跨过一分钟，但每个只查一次，失败的本轮不重试。
    assert Counter(a for _, _, a in desk.info.sent) == dict.fromkeys(map(_addr, range(200)), 1)
    assert desk.sink.of("refresh_profile") == []
    assert desk.runner.snapshot().universe_n == 200


@virtual
async def test_run_once_with_a_tiny_budget_skips_the_context() -> None:
    desk = Desk(sizes={1: 9}, rows=[make_address_row(1, tier="hot")])
    await desk.runner.run_once(5)
    assert desk.info.ctx_calls == 0
    assert len(desk.info.sent) == 1


@virtual
async def test_run_once_survives_a_failing_interface() -> None:
    desk = Desk(board=[make_leader_row(i) for i in range(5)])
    desk.info.down = True
    await desk.runner.run_once(1_000)
    assert len(desk.info.sent) == 5


# ---------------------------------------------------------------- 种子


@virtual
async def test_seed_import_registers_persists_and_is_checked_first() -> None:
    seed = RULES.seed.model_copy(update={"enabled": True, "attribution": "署名"})
    desk = Desk(rules=RULES.model_copy(update={"seed": seed}), rows=[make_address_row(1)])
    given = [_addr(1), _addr(2).upper().replace("0X", "0x"), f" {_addr(3)} ", _addr(3)]
    assert await desk.runner.import_addresses(given) == 2
    stored = {row.address: row for row in desk.store.addresses()}
    assert (stored[_addr(2)].source, stored[_addr(2)].tier) == ("seed", "cold")
    await desk.runner.run_once(24)
    assert [a for _, _, a in desk.info.sent] == [_addr(1), _addr(2)]


@virtual
async def test_seed_import_validates_first() -> None:
    desk = Desk()
    with pytest.raises(ValueError, match="没有启用种子"):
        await desk.runner.import_addresses([_addr(1)])
    seed = RULES.seed.model_copy(update={"enabled": True, "attribution": "署名"})
    desk = Desk(rules=RULES.model_copy(update={"seed": seed}))
    with pytest.raises(ValueError, match="1 个不合法"):
        await desk.runner.import_addresses([_addr(1), "0x123"])
    assert desk.store.addresses() == ()


@virtual
async def test_unreadable_store_fails_fast() -> None:
    class Broken(MemoryChainStore):
        def addresses(self) -> Any:
            raise StorageError("打不开")

    desk = Desk(store=Broken())
    with pytest.raises(StorageError):
        await desk.runner.run()
