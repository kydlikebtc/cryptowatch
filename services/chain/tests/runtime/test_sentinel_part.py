"""哨兵一轮：冷启动不外推、跨轮计数落库、写库失败重来、长去重期补查。"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from chain.domain import BigTradeCell
from chain.errors import StorageError
from chain.runtime import states
from chain.runtime.counters import SentinelCounters
from chain.runtime.notify_ops import undelivered_events
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.sentinel import default_registry
from chain.testing import NOW_MS, MemoryChainStore, assert_no_full_address
from contract import HlPositionsBlock, SentinelEvent
from contract.samples.hl_sample import build_hl_positions_block

from .harness import RULES

HL = build_hl_positions_block()
CFG = RULES.sentinels


WINDOW_MS = 15 * MINUTE_MS
SETTLE_MS = MINUTE_MS
ROUND_GAP_MS = 3 * MINUTE_MS
"""相邻两轮隔得比它久就算中断过；各轮照常每分钟一次，这里的测试用两分钟一步。"""


def cell(ts_ms: int, side: str = "buy") -> BigTradeCell:
    buy, sell = (60.0, 0.0) if side == "buy" else (0.0, 60.0)
    return BigTradeCell("binance", "BTC", ts_ms, 97_000.0, 3, buy, sell, 1)


def trade_before(store: MemoryChainStore, now_ms: int, side: str = "buy") -> None:
    """往 `now_ms` 之前刚收完的那个窗口里放一笔过得了门槛的大额成交。"""
    end_ms = (now_ms - SETTLE_MS) // WINDOW_MS * WINDOW_MS
    store.upsert_big_trades([cell(end_ms - MINUTE_MS, side)])


def inputs(now_ms: int, *, hl: HlPositionsBlock | None = None,
           leaderboard_ok_ms: int | None = None) -> RoundInputs:  # fmt: skip
    return RoundInputs(
        now_ms=now_ms, hl=hl, cex=None, liq_est=None, health=(),
        hl_enabled=True, market_ok=True, leaderboard_last_ok_ms=leaderboard_ok_ms,
        hl_429_10m=0,
    )  # fmt: skip


def make(
    store: MemoryChainStore, channels: Sequence[str] = ("telegram",)
) -> tuple[SentinelPart, list[SentinelEvent]]:
    pushed: list[SentinelEvent] = []
    part = SentinelPart(
        store, CFG, default_registry(), symbol="BTC", big_settle_ms=SETTLE_MS,
        round_gap_ms=ROUND_GAP_MS, channels=channels, submit=lambda e: pushed.extend(e),
    )  # fmt: skip
    return part, pushed


def big_events(store: MemoryChainStore) -> list[SentinelEvent]:
    return [e for e in store.sentinel_events(0, 2**60) if e.rule_id == "big_taker_trade"]


async def test_cold_start_events_are_stored_but_not_pushed() -> None:
    store = MemoryChainStore()
    part, pushed = make(store)
    trade_before(store, NOW_MS)
    block = await part.round(inputs(NOW_MS))
    assert len(big_events(store)) == 1
    assert len(block.events) >= 1
    assert pushed == []
    # 每个渠道都记了 skipped：重启后的补发扫描不会把它推出去
    assert undelivered_events(store, ("telegram",), now_ms=NOW_MS, window_ms=DAY_MS) == ()

    later = NOW_MS + 16 * MINUTE_MS
    trade_before(store, later)
    await part.round(inputs(later))
    assert [e.ts_ms for e in pushed if e.rule_id == "big_taker_trade"] == [later]


async def test_quick_restart_keeps_pushing_but_long_downtime_is_cold_again() -> None:
    store = MemoryChainStore()
    await make(store)[0].round(inputs(NOW_MS))
    quick, pushed = make(store)
    soon = NOW_MS + 5 * MINUTE_MS
    trade_before(store, soon)
    await quick.round(inputs(soon))
    assert len(pushed) == 1
    slow, pushed = make(store)
    later = NOW_MS + DAY_MS
    trade_before(store, later)
    await slow.round(inputs(later))
    assert pushed == []
    assert len(big_events(store)) == 2


async def test_a_window_is_judged_one_minute_after_it_closes() -> None:
    """00:00 收完的窗口等到 00:01 才看：最后一分钟的单元要过几秒才落库。"""
    store = MemoryChainStore()
    part, _ = make(store)
    close_ms = NOW_MS + WINDOW_MS
    await part.round(inputs(NOW_MS + 10 * MINUTE_MS))
    store.upsert_big_trades([cell(NOW_MS), cell(close_ms)])  # 后一笔属于下一个窗口
    await part.round(inputs(close_ms + SETTLE_MS - 1))
    assert big_events(store) == []
    await part.round(inputs(close_ms + SETTLE_MS))
    [event] = big_events(store)
    assert event.dedup_key == f"big_taker_trade:buy:{NOW_MS}"
    assert dict(event.kv)["数量"] == "60.00 BTC"


async def test_a_window_is_reported_once_even_across_a_restart() -> None:
    store = MemoryChainStore()
    trade_before(store, NOW_MS + SETTLE_MS)
    first, _ = make(store)
    for minute in range(1, 8):
        await first.round(inputs(NOW_MS + minute * MINUTE_MS))
    again, pushed = make(store)
    for minute in range(8, 16):
        await again.round(inputs(NOW_MS + minute * MINUTE_MS))
    assert len(big_events(store)) == 1
    assert [e for e in pushed if e.rule_id == "big_taker_trade"] == []


async def test_a_late_cell_can_still_lift_a_window_over_the_threshold() -> None:
    """求值之后才落库的单元（断线补推、写库重试）：同一窗口下一轮补报，不会漏。"""
    store = MemoryChainStore()
    part, _ = make(store)
    store.upsert_big_trades([replace(cell(NOW_MS - 2 * MINUTE_MS), buy_base=30.0)])
    await part.round(inputs(NOW_MS + MINUTE_MS))
    assert big_events(store) == []
    store.upsert_big_trades([replace(cell(NOW_MS - MINUTE_MS), buy_base=30.0)])
    await part.round(inputs(NOW_MS + 2 * MINUTE_MS))
    assert [dict(e.kv)["笔数"] for e in big_events(store)] == ["2 笔"]


async def test_each_closed_window_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    """不到门槛的窗口没有事件，日志里要查得到当时的合计。"""
    caplog.set_level(logging.INFO)
    store = MemoryChainStore()
    part, _ = make(store)
    store.upsert_big_trades([replace(cell(NOW_MS - MINUTE_MS), buy_base=10.0)])
    for minute in range(1, 17):
        await part.round(inputs(NOW_MS + minute * MINUTE_MS))
    logged = [
        vars(record)["ctx"]
        for record in caplog.records
        if record.getMessage() == "big_trade_window_closed"
    ]
    assert [item["start_ms"] for item in logged] == [NOW_MS - WINDOW_MS, NOW_MS]
    assert (logged[0]["buy_usd"], logged[0]["sell_usd"]) == (970_000, 0)


async def test_a_kind_appearing_late_is_cold_on_its_own() -> None:
    """HL 首次出现时，72 小时内的历史动作不该一次推出去，而大额成交照推。"""
    store = MemoryChainStore()
    part, pushed = make(store)
    await part.round(inputs(NOW_MS))
    now_ms = NOW_MS + 5 * MINUTE_MS
    trade_before(store, now_ms)
    await part.round(inputs(now_ms, hl=HL))
    assert {e.rule_id for e in pushed} == {"big_taker_trade"}


async def test_magnet_rounds_survive_a_restart() -> None:
    store = MemoryChainStore()
    first, _ = make(store)
    await first.round(inputs(NOW_MS, hl=HL))
    await first.round(inputs(NOW_MS + MINUTE_MS, hl=HL))
    second, _ = make(store)
    await second.round(inputs(NOW_MS + 2 * MINUTE_MS, hl=HL))
    counters = states.load_or_none(store, states.KEY_COUNTERS, SentinelCounters, CFG.rule_version)
    assert counters is not None
    assert counters.magnet_label_rounds == 3


async def test_store_failure_does_not_advance_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryChainStore()
    part, pushed = make(store)
    await part.round(inputs(NOW_MS))
    real = store.insert_sentinel_events

    def broken(_events: Any) -> int:
        raise StorageError("写不进")

    monkeypatch.setattr(store, "insert_sentinel_events", broken, raising=False)
    now_ms = NOW_MS + 5 * MINUTE_MS
    trade_before(store, now_ms)
    round_inputs = inputs(now_ms)
    with pytest.raises(StorageError):
        await part.round(round_inputs)
    monkeypatch.setattr(store, "insert_sentinel_events", real, raising=False)
    await part.round(round_inputs)
    assert len(pushed) == 1


def fail_once(monkeypatch: pytest.MonkeyPatch, store: Any, name: str, *, on_call: int = 1) -> None:
    """让 `store.<name>` 第 `on_call` 次调用时抛一次 `StorageError`，其余照常。"""
    real, calls = getattr(store, name), [0]

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls[0] += 1
        if calls[0] == on_call:
            raise StorageError("磁盘满")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, name, flaky, raising=False)


@pytest.mark.parametrize("step", ["save_calc_state", "latest_sentinel_events"])
async def test_events_already_stored_are_pushed_even_if_the_round_fails_later(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """事件已经落库，之后保存计数或拼块失败：下一轮它会被去重，这一轮不推就永远不推了。"""
    store = MemoryChainStore()
    part, pushed = make(store)
    await part.round(inputs(NOW_MS))
    fail_once(monkeypatch, store, step)
    now_ms = NOW_MS + 5 * MINUTE_MS
    trade_before(store, now_ms)
    round_inputs = inputs(now_ms)
    with pytest.raises(StorageError):
        await part.round(round_inputs)
    assert len(big_events(store)) == 1
    assert [e.id for e in pushed] == [e.id for e in big_events(store)]
    for minute in (6, 7, 8):  # 恢复之后不再推第二次
        await part.round(inputs(NOW_MS + minute * MINUTE_MS))
    assert len(pushed) == len(big_events(store)) == 1


async def test_events_stored_before_a_failed_insert_are_still_pushed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一轮两条事件，第二条写不进：第一条照推，第二条下一轮重新比较后补报。"""
    store = MemoryChainStore()
    part, pushed = make(store)
    await part.round(inputs(NOW_MS))
    fail_once(monkeypatch, store, "insert_sentinel_events", on_call=2)
    now_ms = NOW_MS + 5 * MINUTE_MS
    store.upsert_big_trades([
        cell(NOW_MS - 2 * MINUTE_MS), cell(NOW_MS - MINUTE_MS, side="sell"),
    ])  # fmt: skip
    with pytest.raises(StorageError):
        await part.round(inputs(now_ms))
    assert len(pushed) == len(big_events(store)) == 1
    await part.round(inputs(now_ms + 1_000))
    assert sorted(e.id for e in pushed) == sorted(e.id for e in big_events(store))
    assert len(pushed) == 2


async def test_thirty_day_dedup_reaches_beyond_the_recent_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """强平的去重期是 30 天，近期窗口只有 48 小时：窗口滑过之后也不能重复报。"""
    store = MemoryChainStore()
    part, _ = make(store)
    base = HL.model_copy(update={"liq_events": (), "smart_events": ()})
    await part.round(inputs(NOW_MS, hl=base))
    await part.round(inputs(NOW_MS + MINUTE_MS, hl=HL))
    whale = [e for e in store.sentinel_events(0, 2**60) if e.rule_id == "hl_whale_liq"]
    assert whale
    again, pushed = make(store)
    later = NOW_MS + 5 * DAY_MS
    await again.round(inputs(later, hl=base))
    await again.round(inputs(later + MINUTE_MS, hl=HL))
    after = [e for e in store.sentinel_events(0, 2**60) if e.rule_id == "hl_whale_liq"]
    assert after == whale
    assert [e for e in pushed if e.rule_id == "hl_whale_liq"] == []


async def test_block_has_no_full_address() -> None:
    store = MemoryChainStore()
    part, _ = make(store, channels=())
    await part.round(inputs(NOW_MS))
    assert_no_full_address(await part.round(inputs(NOW_MS + MINUTE_MS, hl=HL)))


def test_undelivered_events_only_lists_unhandled_channels() -> None:
    assert undelivered_events(MemoryChainStore(), (), now_ms=NOW_MS, window_ms=DAY_MS) == ()
    assert undelivered_events(MemoryChainStore(), ("x",), now_ms=NOW_MS, window_ms=DAY_MS) == ()


def leaderboard_events(store: MemoryChainStore) -> list[SentinelEvent]:
    rows = store.sentinel_events(0, 2**60)
    return [e for e in rows if e.dedup_key == "chain_data_health:leaderboard"]


async def test_leaderboard_that_never_succeeded_is_reported_after_the_limit() -> None:
    """从未成功时采集器给的是 None：从开始等它的那一轮起算，否则永远不会报。"""
    store = MemoryChainStore()
    part, _ = make(store)
    limit_ms = round(CFG.rule("chain_data_health").param("leaderboard_max_age_h") * HOUR_MS)
    for step in range(0, limit_ms, 2 * MINUTE_MS):
        await part.round(inputs(NOW_MS + step))
    assert leaderboard_events(store) == []
    await part.round(inputs(NOW_MS + limit_ms))
    assert len(leaderboard_events(store)) == 1


async def test_leaderboard_age_survives_a_restart() -> None:
    """重启后采集器不记得上次成功，要接着库里记下的时刻算。"""
    store = MemoryChainStore()
    limit_ms = round(CFG.rule("chain_data_health").param("leaderboard_max_age_h") * HOUR_MS)
    before, _ = make(store)
    for step in range(0, limit_ms, 2 * MINUTE_MS):
        await before.round(inputs(NOW_MS + step, leaderboard_ok_ms=NOW_MS))
    after, _ = make(store)
    await after.round(inputs(NOW_MS + limit_ms - MINUTE_MS))
    assert leaderboard_events(store) == []
    await after.round(inputs(NOW_MS + limit_ms))
    assert len(leaderboard_events(store)) == 1


async def test_leaderboard_is_not_awaited_when_hyperliquid_is_off() -> None:
    store = MemoryChainStore()
    part, _ = make(store)
    for step in range(0, 5 * HOUR_MS, 2 * MINUTE_MS):
        await part.round(replace(inputs(NOW_MS + step), hl_enabled=False))
    assert leaderboard_events(store) == []
