"""研究库读取器：聚合对齐、窗口口径、经得起 AsOf 严格模式与截断重算。"""

from collections.abc import Sequence

import pytest

from quant.asof import AsOf, LookaheadError
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Point, Tf, bucket_open
from research.reader import ResearchReader, aggregate
from research.storage.engine import ResearchStore

T0 = 1_609_459_200_000
"""2021-01-01 00:00 UTC，周五。"""


def bar(open_ms: int, step: int = HOUR_MS, *, buy: float | None = 3.0) -> Bar:
    n = (open_ms - T0) // step
    price = 100.0 + n
    sell = None if buy is None else 7.0
    return Bar(
        open_ms, open_ms + step, price, price + 2, price - 2, price + 1, 10.0, buy, sell, 1.0
    )


def hours(count: int, *, skip: Sequence[int] = (), no_flow: Sequence[int] = ()) -> list[Bar]:
    return [
        bar(T0 + i * HOUR_MS, buy=None if i in no_flow else 3.0)
        for i in range(count)
        if i not in skip
    ]


def test_aggregate_builds_ohlcv_from_complete_buckets() -> None:
    first, second = aggregate(hours(8), "4h", T0 + 8 * HOUR_MS)
    assert (first.open_ms, first.close_ms) == (T0, T0 + 4 * HOUR_MS)
    assert (first.open, first.high, first.low, first.close) == (100.0, 105.0, 98.0, 104.0)
    assert (first.vol_base, first.buy_base, first.sell_base, first.coverage) == (
        40.0,
        12.0,
        28.0,
        1,
    )
    assert second.open_ms == T0 + 4 * HOUR_MS


def test_aggregate_never_emits_an_unfinished_bucket() -> None:
    assert aggregate(hours(8), "4h", T0 + 8 * HOUR_MS - 1)[-1].close_ms == T0 + 4 * HOUR_MS
    assert aggregate(hours(3), "4h", T0 + 3 * HOUR_MS) == ()


def test_aggregate_reports_missing_bars_and_missing_flow() -> None:
    (short, no_flow) = aggregate(hours(8, skip=(1,), no_flow=(6,)), "4h", T0 + 8 * HOUR_MS)
    assert (short.coverage, short.vol_base, short.buy_base) == (0.75, 30.0, 9.0)
    assert (no_flow.coverage, no_flow.vol_base) == (1.0, 40.0)
    assert (no_flow.buy_base, no_flow.sell_base) == (None, None), "缺一条买卖量整桶就是缺，不补 0"


def test_aggregate_weeks_start_on_monday() -> None:
    days = [bar(T0 + d * DAY_MS, DAY_MS) for d in range(12)]
    first, second = aggregate(days, "1w", T0 + 12 * DAY_MS)
    assert (first.open_ms, first.coverage) == (T0 - 4 * DAY_MS, 3 / 7)
    assert (second.open_ms, second.coverage) == (T0 + 3 * DAY_MS, 1.0)


def test_aggregate_edges() -> None:
    assert aggregate([], "1d", T0) == ()
    assert aggregate(hours(2), "1h", T0 + 2 * HOUR_MS) == tuple(hours(2))
    with pytest.raises(ValueError, match="15m"):
        aggregate(hours(2), "15m", T0 + 2 * HOUR_MS)


@pytest.fixture
def reader(store: ResearchStore) -> ResearchReader:
    store.series.upsert_bars("binance", "perp", "BTC", "1h", hours(24 * 16, skip=(30, 31, 100)))
    quarter = TF_MS["15m"]
    store.series.upsert_bars(
        "binance", "perp", "BTC", "15m", [bar(T0 + i * quarter, quarter) for i in range(8)]
    )
    return ResearchReader(store.series, "BTC")


def test_stored_timeframes_are_read_directly(reader: ResearchReader) -> None:
    quarters = reader.bars("binance", "perp", "15m", T0 + HOUR_MS, T0 + 2 * HOUR_MS)
    assert [b.close_ms for b in quarters] == [T0 + HOUR_MS + i * TF_MS["15m"] for i in range(1, 5)]
    assert [b.open_ms for b in reader.bars("binance", "perp", "1h", T0, T0 + 2 * HOUR_MS)] == [
        T0, T0 + HOUR_MS,
    ]  # fmt: skip


@pytest.mark.parametrize("tf", ["4h", "1d", "1w"])
@pytest.mark.parametrize("offset_h", [0, 1, 23])
def test_aggregated_windows_match_a_filter_over_everything(
    reader: ResearchReader, tf: Tf, offset_h: int
) -> None:
    """任意窗口的结果 = 全量聚合后按收盘时刻筛，窗口起点不齐时首桶也必须完整。"""
    start, end = T0 + (24 * 3 + offset_h) * HOUR_MS, T0 + (24 * 13 + offset_h) * HOUR_MS
    everything = reader.bars("binance", "perp", tf, 0, T0 + 100 * DAY_MS)
    expected = tuple(b for b in everything if start < b.close_ms <= end)
    got = reader.bars("binance", "perp", tf, start, end)
    assert got == expected
    assert all(b.open_ms == bucket_open(b.open_ms, tf) for b in got)


def test_absent_series_and_empty_windows(reader: ResearchReader) -> None:
    assert reader.symbol == "BTC"
    assert reader.bars("okx", "perp", "4h", 0, T0 * 2) == ()
    assert reader.bars("binance", "perp", "1d", T0 + 5, T0 + 5) == ()
    assert reader.points("opt.gex_usd", 0, T0) == ()
    assert reader.points("dvol", T0, T0) == ()


def test_unregistered_metric_is_a_programming_error(reader: ResearchReader) -> None:
    with pytest.raises(ValueError, match="oi_base"):
        reader.points("oi_base", 0, T0)


def test_strict_asof_accepts_the_reader_and_blocks_the_future(
    store: ResearchStore, reader: ResearchReader
) -> None:
    asof = AsOf(reader, T0 + 5 * HOUR_MS, strict=True)
    assert [b.close_ms for b in asof.bars("binance", "perp", "4h", T0, T0 + 5 * HOUR_MS)] == [
        T0 + 4 * HOUR_MS
    ]
    with pytest.raises(LookaheadError):
        asof.bars("binance", "perp", "4h", T0, T0 + 6 * HOUR_MS)
    late = Point(T0, T0 + 30 * HOUR_MS, 1.0, None)
    store.series.upsert_points("stable_cap_usd", "BTC", [late])
    assert asof.points("stable_cap_usd", 0, T0 + 5 * HOUR_MS) == (), "日末才可得的值当天看不到"


@pytest.mark.parametrize("tf", ["15m", "1h", "4h", "1d", "1w"])
def test_future_data_never_changes_the_past(
    store: ResearchStore, reader: ResearchReader, tf: Tf
) -> None:
    """投毒：截止时刻之后追加极端数据，截止时刻之前的读数逐值不变。"""
    asof_ms = T0 + 8 * DAY_MS + 7 * HOUR_MS
    before = AsOf(reader, asof_ms, strict=True).bars("binance", "perp", tf, 0, asof_ms)
    poison = [
        Bar(asof_ms + i * HOUR_MS, asof_ms + (i + 1) * HOUR_MS, 1e9, 1e9, 1.0, 1e9, 1e9, 0, 1e9, 1)
        for i in range(48)
    ]
    store.series.upsert_bars("binance", "perp", "BTC", "1h", poison)
    after = AsOf(reader, asof_ms, strict=True).bars("binance", "perp", tf, 0, asof_ms)
    assert before == after
