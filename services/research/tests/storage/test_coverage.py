"""覆盖情况：行数、首末、按各序列自己的间隔数缺口。"""

from quant.series import DAY_MS, HOUR_MS, Bar, Point
from research.storage._coverage import Gap, expected_step_ms, gaps_of
from research.storage.engine import ResearchStore

T0 = 1_609_459_200_000


def bar(open_ms: int) -> Bar:
    return Bar(open_ms, open_ms + HOUR_MS, 1.0, 1.0, 1.0, 1.0, 1.0, None, None, 1.0)


def points(*hours: float) -> list[Point]:
    return [Point(int(T0 + h * HOUR_MS), int(T0 + h * HOUR_MS), 1.0, None) for h in hours]


def test_empty_store_has_no_series(store: ResearchStore) -> None:
    assert store.series.coverage("BTC") == ()


def test_bars_and_hourly_points_count_missing_cells(store: ResearchStore) -> None:
    store.series.upsert_bars(
        "bybit", "perp", "BTC", "1h", [bar(T0 + i * HOUR_MS) for i in (0, 1, 4, 6)]
    )
    store.series.upsert_points("oi_base:bybit", "BTC", points(0, 1, 2))
    store.series.upsert_points("oi_base:bybit", "ETH", points(0, 9))
    bars, oi = store.series.coverage("BTC")
    assert (bars.key, bars.rows, bars.first_ms, bars.last_ms) == (
        "bars:bybit:perp:1h", 4, T0, T0 + 6 * HOUR_MS,
    )  # fmt: skip
    assert (bars.missing, bars.largest_gap_ms) == (3, 2 * HOUR_MS)
    assert (oi.key, oi.missing, oi.largest_gap_ms) == ("points:oi_base:bybit", 0, 0)


def test_daily_series_use_a_daily_step(store: ResearchStore) -> None:
    days = [Point(T0 + d * DAY_MS, T0 + (d + 1) * DAY_MS, 1.0, None) for d in (0, 1, 3)]
    store.series.upsert_points("stable_cap_usd", "BTC", days)
    (row,) = store.series.coverage("BTC")
    assert (row.missing, row.largest_gap_ms) == (1, DAY_MS)


def test_funding_infers_the_settlement_interval(store: ResearchStore) -> None:
    """8 小时结算改成 1 小时结算不是缺口；真的少了一次才算。"""
    store.series.upsert_points(
        "funding_8h_pct:hyperliquid", "BTC", points(0, 8, 16, 17, 18, 20, 21)
    )
    (row,) = store.series.coverage("BTC")
    assert (row.missing, row.largest_gap_ms) == (1, HOUR_MS)


def test_series_without_a_known_step_report_none(store: ResearchStore) -> None:
    store.series.upsert_points("p2.range4h.age_rel", "BTC", points(0, 5))
    (row,) = store.series.coverage("BTC")
    assert (row.rows, row.missing, row.largest_gap_ms) == (2, None, None)


def test_expected_steps_follow_the_metric_registry() -> None:
    assert expected_step_ms("bars:binance:spot:15m") == 15 * 60_000
    assert expected_step_ms("points:basis_pct:binance") == 15 * 60_000
    assert expected_step_ms("points:qqq_px:bybit") == HOUR_MS
    assert expected_step_ms("points:onchain.cdd") == DAY_MS
    assert expected_step_ms("points:opt.gex_usd") is None


def test_gap_list_names_the_missing_span(store: ResearchStore) -> None:
    store.series.upsert_bars(
        "bybit", "perp", "BTC", "1h", [bar(T0 + i * HOUR_MS) for i in (0, 3, 5)]
    )
    assert gaps_of(store.engine, "BTC", "bars:bybit:perp:1h") == (
        Gap(T0 + HOUR_MS, T0 + 3 * HOUR_MS, 2),
        Gap(T0 + 4 * HOUR_MS, T0 + 5 * HOUR_MS, 1),
    )
    assert gaps_of(store.engine, "BTC", "points:dvol") == ()
