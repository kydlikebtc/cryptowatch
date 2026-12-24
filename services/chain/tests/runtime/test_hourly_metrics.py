"""小时读数：各组的取值、等待与宽限，以及批次读数等游标推进到整点才写。"""

from __future__ import annotations

import logging

import pytest

from chain.runtime.metrics import (
    CEX_METRICS,
    HL_METRICS,
    LOTS_BASIS,
    HourlyMetrics,
    cex_values,
    hl_values,
)
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, floor_to
from chain.testing import NOW_MS, MemoryChainStore
from contract import CEX_VENUES, CexPositionsBlock, CexVenue
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.hl_sample import build_hl_positions_block

HL = build_hl_positions_block()
CEX = build_cex_positions_block()
HOUR = floor_to(NOW_MS, HOUR_MS)
LOTS = tuple(name for name in CEX_METRICS if name.startswith("cex.lots_"))
TILT = tuple(name for name in CEX_METRICS if name.startswith("cex.tilt_z:"))
EVER = 2**60


def metrics(store: MemoryChainStore) -> HourlyMetrics:
    return HourlyMetrics(
        store, "BTC", {"hl": "h1", "cex": "c1"}, grace_ms=300_000, lots_grace_ms=900_000
    )


def at(cursor_ms: int, **changed: int) -> dict[CexVenue, int]:
    """三所的批次游标；`changed` 单独改某一所。"""
    return {venue: changed.get(venue, cursor_ms) for venue in CEX_VENUES}


def written(store: MemoryChainStore, metric: str) -> dict[int, float | None]:
    return {row.ts_ms: row.value for row in store.metric_points(metric, "BTC", 0, EVER)}


# ---------------------------------------------------------------- 取值
def test_metric_values_follow_the_blocks() -> None:
    hl, cex = hl_values(HL), cex_values(CEX)
    assert tuple(hl) == HL_METRICS
    assert tuple(cex) == CEX_METRICS
    assert len(HL_METRICS) + len(CEX_METRICS) == 18
    assert hl["hl.coverage_pct"] == HL.coverage.pct
    smart = next(t for t in HL.tags if t.tag == "smart")
    assert HL.price is not None
    net = (smart.long_usd_m - smart.short_usd_m) * 1e6 / HL.price
    assert hl["hl.smart_net_btc"] == pytest.approx(net)
    assert cex["cex.tilt_z:binance"] == next(
        r.z for r in CEX.tilt.rows if (r.venue, r.kind) == ("binance", "top_position")
    )
    assert set(hl_values(None).values()) == set(cex_values(None).values()) == {None}


def test_net_positions_are_null_when_nobody_is_known_or_during_the_census() -> None:
    """「聪明钱净持仓为零」与「还没有画像」、「只查到一部分」必须分得开。"""
    empty = tuple(
        tag.model_copy(update={"n": 0, "long_usd_m": 0.0, "short_usd_m": 0.0})
        if tag.tag == "smart"
        else tag
        for tag in HL.tags
    )
    values = hl_values(HL.model_copy(update={"tags": empty}))
    assert values["hl.smart_net_btc"] is None
    assert values["hl.whale_net_btc"] is not None
    census = HL.model_copy(
        update={
            "coverage": HL.coverage.model_copy(update={"state": "census"}),
            "quadrants": None, "liq_map": None, "net_upnl_pct": None, "cost_bands": None,
        }
    )  # fmt: skip
    values = hl_values(census)
    assert values["hl.smart_net_btc"] is None
    assert values["hl.whale_net_btc"] is None
    assert values["hl.coverage_pct"] == HL.coverage.pct


# ---------------------------------------------------------------- 等待与宽限
def test_three_hours_give_exactly_three_rows_each_including_nulls() -> None:
    """规格 5.8：回放 3 小时，每条序列恰好 3 行，算不出来的写 null。"""
    store = MemoryChainStore()
    writer = metrics(store)
    for minute in range(3 * 60):
        now_ms = HOUR + minute * MINUTE_MS + 7_000
        cursors = at(floor_to(now_ms - 2 * MINUTE_MS, HOUR_MS))  # 批次比整点晚 2 分钟推进
        writer.record(now_ms, HL if minute < 60 else None, CEX, cursors=cursors)
    for name in (*HL_METRICS, *CEX_METRICS):
        assert list(written(store, name)) == [HOUR, HOUR + HOUR_MS, HOUR + 2 * HOUR_MS], name
    assert list(written(store, "hl.tracked_usd").values())[1:] == [None, None]


def test_metrics_wait_for_a_missing_block_within_grace() -> None:
    store = MemoryChainStore()
    writer = metrics(store)
    assert writer.record(HOUR + 5_000, HL, None, cursors={}) == len(HL_METRICS)
    assert writer.record(HOUR + 90_000, HL, CEX, cursors=at(HOUR)) == len(CEX_METRICS)
    assert writer.record(HOUR + 120_000, HL, CEX, cursors=at(HOUR)) == 0


def test_a_block_that_arrives_after_the_grace_is_not_the_hourly_reading() -> None:
    """HL 与倾向是「此刻的」读数：等过了宽限才有，写进整点就是拿后来的数冒充。"""
    store = MemoryChainStore()
    writer = metrics(store)
    writer.record(HOUR + 290_000, None, None, cursors={})
    writer.record(HOUR + 350_000, HL, CEX, cursors=at(HOUR))
    for name in (*HL_METRICS, *TILT):
        assert written(store, name) == {HOUR: None}, name
    assert written(store, "cex.lots_long_btc:binance") == {HOUR: 9_840.0}, "批次停在整点，不受影响"


def test_metrics_skip_an_hour_that_started_long_ago() -> None:
    store = MemoryChainStore()
    assert metrics(store).record(HOUR + 1_800_000, HL, CEX, cursors=at(HOUR)) == 0


def test_disabled_hl_still_writes_nulls_on_time() -> None:
    store = MemoryChainStore()
    now_ms = HOUR + 5_000
    assert metrics(store).record(now_ms, None, CEX, cursors=at(HOUR), hl_enabled=False) == 18


# ---------------------------------------------------------------- 批次读数跟着游标走
def test_lots_wait_until_the_cursor_reaches_the_hour() -> None:
    """整点刚过时块里还是上一小时收盘的批次：倾向照写，批次要等推进到这个整点。"""
    store = MemoryChainStore()
    writer = metrics(store)
    before = at(HOUR - HOUR_MS)
    assert writer.record(HOUR + 7_000, HL, CEX, cursors=before) == len(HL_METRICS) + len(TILT)
    assert writer.record(HOUR + 67_000, HL, CEX, cursors=before) == 0
    assert all(written(store, name) == {} for name in LOTS)
    assert writer.record(HOUR + 127_000, HL, CEX, cursors=at(HOUR)) == len(LOTS)
    assert written(store, "cex.lots_long_btc:binance") == {HOUR: 9_840.0}


def test_each_venue_is_written_as_soon_as_it_is_ready() -> None:
    store = MemoryChainStore()
    writer = metrics(store)
    writer.record(HOUR + 127_000, HL, CEX, cursors=at(HOUR, binance=HOUR - HOUR_MS))
    assert written(store, "cex.lots_long_btc:bybit") == {HOUR: 3_260.0}
    assert written(store, "cex.lots_long_btc:binance") == {}
    writer.record(HOUR + 420_000, HL, CEX, cursors=at(HOUR))  # 过了普通宽限，没过批次的
    assert written(store, "cex.lots_long_btc:binance") == {HOUR: 9_840.0}


def test_only_the_dark_venue_gets_nulls_after_the_lots_grace(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = MemoryChainStore()
    writer = metrics(store)
    cursors = at(HOUR, binance=HOUR - 3 * HOUR_MS)
    for minute in range(15):
        writer.record(HOUR + minute * MINUTE_MS + 7_000, HL, CEX, cursors=cursors)
    assert written(store, "cex.lots_long_btc:binance") == {}
    writer.record(HOUR + 15 * MINUTE_MS + 7_000, HL, CEX, cursors=cursors)
    assert written(store, "cex.lots_long_btc:binance") == {HOUR: None}
    assert written(store, "cex.lots_short_btc:binance") == {HOUR: None}
    assert written(store, "cex.lots_long_btc:bybit") == {HOUR: 3_260.0}
    late = [vars(r)["ctx"] for r in caplog.records if r.getMessage() == "metric_lots_timed_out"]
    assert [(item["venue"], item["cursor_ms"]) for item in late] == [
        ("binance", HOUR - 3 * HOUR_MS)
    ]


def test_a_cursor_arriving_in_the_last_round_still_counts() -> None:
    """批次状态停在那个整点，晚一点写也是同一个数：等它的最后一轮刚好到了就照写，不当断更。"""
    store = MemoryChainStore()
    writer = metrics(store)
    writer.record(HOUR + 14 * MINUTE_MS + 50_000, HL, CEX, cursors=at(HOUR - HOUR_MS))
    writer.record(HOUR + 15 * MINUTE_MS + 50_000, HL, CEX, cursors=at(HOUR))
    assert written(store, "cex.lots_long_btc:binance") == {HOUR: 9_840.0}


def test_a_venue_without_state_yet_is_waited_for() -> None:
    """启动后还在重建历史的场所没有游标：等，而不是当场写 null。"""
    store = MemoryChainStore()
    writer = metrics(store)
    writer.record(HOUR + 7_000, HL, CEX, cursors={"bybit": HOUR, "okx": HOUR})
    assert written(store, "cex.lots_long_btc:binance") == {}
    assert written(store, "cex.lots_long_btc:okx") == {HOUR: None}  # 基线还没攒够：就是 null


def _disabled(block: CexPositionsBlock, venue: CexVenue) -> CexPositionsBlock:
    batches = tuple(
        item.model_copy(update={"state": "disabled", "items": (), "lots": None})
        if item.venue == venue
        else item
        for item in block.batches
    )
    return block.model_copy(update={"batches": batches})


def test_a_disabled_venue_is_not_waited_for() -> None:
    store = MemoryChainStore()
    block = _disabled(CEX, "okx")
    metrics(store).record(HOUR + 7_000, HL, block, cursors={"binance": HOUR, "bybit": HOUR})
    assert written(store, "cex.lots_long_btc:okx") == {HOUR: None}


def test_only_lots_rows_carry_the_new_basis() -> None:
    """旧行是滞后一小时的口径，不回写；读的人按规则版本分段。"""
    store = MemoryChainStore()
    metrics(store).record(HOUR + 7_000, HL, CEX, cursors=at(HOUR))
    versions = {
        name: store.metric_points(name, "BTC", 0, EVER)[0].rule_version
        for name in (*HL_METRICS, *CEX_METRICS)
    }
    assert {versions[name] for name in HL_METRICS} == {"h1"}
    assert {versions[name] for name in TILT} == {"c1"}
    assert {versions[name] for name in LOTS} == {f"c1+{LOTS_BASIS}"}


def test_each_write_is_logged_with_its_groups(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    writer = metrics(MemoryChainStore())
    writer.record(HOUR + 7_000, HL, CEX, cursors=at(HOUR - HOUR_MS))
    [first] = [vars(r)["ctx"] for r in caplog.records if r.getMessage() == "metric_hour_written"]
    assert list(first["groups"]) == ["hl", "cex_tilt"]
    assert list(first["waiting"]) == [f"cex_lots:{venue}" for venue in CEX_VENUES]
