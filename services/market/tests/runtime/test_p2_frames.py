"""取数层：聚合增量缓存、历史切片（绝不读未来）、线上取数与历史切片在同一时刻给出同样的条。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from market.calc._bars import aggregate_bars, closed_until, from_htf
from market.domain import BarHtf, DvolPoint, OiSnap
from market.domain_p2 import TIMEFRAME_MS, Timeframe
from market.rules.p2 import load_structure_rules
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.aggcache import AggCache
from market.runtime.p2.frames import daily_dvol, oi_window_ms, series_plan
from market.runtime.p2.history import HistoryParams, load_history
from market.runtime.p2.live import LiveFrames, LiveParams
from market.storage.repo import MarketRepo, open_repo

from .p2_fakes import DAY, HOUR, MIN, T0, bar_1m, seed_bars

MINUTES = 2 * 1440
END = T0 + MINUTES * MIN
PARAMS = HistoryParams(end_ms=END + 1, price_fresh_ms=5 * MIN, dvol_stale_ms=26 * HOUR)
TIMEFRAMES: tuple[Timeframe, ...] = ("15m", "1h", "4h", "1d")


@pytest.fixture(scope="module")
def rules() -> StructureRules:
    return load_structure_rules()


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


# ---------------------------------------------------------------- 聚合增量缓存
def test_incremental_aggregation_equals_full_aggregation_at_every_step() -> None:
    bars = [bar_1m("binance", "perp", m) for m in range(700) if m not in range(300, 320)]
    cache = AggCache()
    for count in (1, 14, 15, 16, 61, 240, 241, 299, 420, 680):
        seen = bars[:count]
        for timeframe in TIMEFRAMES:
            until_ms = closed_until(seen, seen[-1].open_ms + 5 * MIN)
            expected = aggregate_bars(seen, timeframe, until_ms=until_ms, min_coverage=0.9)
            got = cache.aggregate(seen, timeframe, until_ms=until_ms, min_coverage=0.9)
            assert got == expected, (count, timeframe)


def test_cache_rebuilds_when_history_changes_under_it() -> None:
    cache = AggCache()
    tail = [bar_1m("binance", "perp", m) for m in range(120, 400)]
    until_ms = tail[-1].open_ms + MIN

    def both(bars: list, until: int) -> tuple:  # type: ignore[type-arg]
        return (
            cache.aggregate(bars, "1h", until_ms=until, min_coverage=0.9),
            aggregate_bars(bars, "1h", until_ms=until, min_coverage=0.9),
        )

    got, expected = both(tail, until_ms)
    assert got == expected
    with_gap_filled = [bar_1m("binance", "perp", m) for m in range(60, 400)]  # 回补往前填了一小时
    got, expected = both(with_gap_filled, until_ms)
    assert got == expected
    assert got[0].open_ms == T0 + HOUR
    trimmed = with_gap_filled[90:]  # 窗口起点后移
    got, expected = both(trimmed, until_ms)
    assert got == expected
    got, expected = both(trimmed, until_ms - 2 * HOUR)  # 时钟回拨：不许沿用「未来」的结果
    assert got == expected
    assert cache.aggregate([], "1h", until_ms=until_ms, min_coverage=0.9) == ()


def test_bucket_that_was_not_closed_last_time_is_recomputed() -> None:
    cache = AggCache()
    bars = [bar_1m("binance", "perp", m) for m in range(130)]
    early = cache.aggregate(bars, "1h", until_ms=T0 + 110 * MIN, min_coverage=0.9)
    assert [b.open_ms for b in early] == [T0]  # 第二个小时到 110 分钟时还没收盘
    later = cache.aggregate(bars, "1h", until_ms=T0 + 130 * MIN, min_coverage=0.9)
    assert [b.open_ms for b in later] == [T0, T0 + HOUR]


# ---------------------------------------------------------------- 序列计划与日度 DVOL
def test_series_plan_covers_every_series_the_calculators_ask_for(rules: StructureRules) -> None:
    plan = series_plan(rules)
    assert plan[("binance", "perp")] == ("15m", "1h", "4h", "1d", "1w")
    assert set(plan[("binance", "spot")]) >= {"1h", "4h"}
    for venue in rules.traps.venues:
        assert rules.traps.timeframe in plan[(venue, "perp")]
    for venue in rules.wave.boosters.volume_venues:
        assert "1h" in plan[(venue, "perp")]
    assert rules.traps.timeframe in plan[(rules.traps.spot_venue, "spot")]
    assert oi_window_ms(rules) > rules.traps.oi_base_days * DAY


def test_daily_dvol_keeps_one_point_per_finished_day() -> None:
    day = T0 // DAY
    points = [
        DvolPoint("BTC", (day - 2) * DAY, 40.0),  # 前三天的日线收盘（打在次日零点）
        DvolPoint("BTC", (day - 1) * DAY, 41.0),  # 前两天的收盘
        DvolPoint("BTC", (day - 1) * DAY + 5 * HOUR, 41.5),  # 昨天的日内点
        DvolPoint("BTC", (day - 1) * DAY + 23 * HOUR, 42.0),  # 昨天最后一个日内点
        DvolPoint("BTC", T0 + HOUR, 99.0),  # 今天还没结束：不计入
    ]
    got = daily_dvol(points, T0 + 2 * HOUR, days=365)
    assert [p.value for p in got] == [40.0, 41.0, 42.0]
    assert daily_dvol(points, T0 + 2 * HOUR, days=1) == (points[3],)


# ---------------------------------------------------------------- 历史切片
def test_history_frame_never_shows_anything_after_its_moment(
    repo: MarketRepo, rules: StructureRules
) -> None:
    seed_bars(repo, MINUTES)
    repo.insert_oi(
        [OiSnap("binance", "BTC", T0 + m * MIN, 1000.0 + m, 1e8) for m in range(0, MINUTES, 30)]
    )
    repo.upsert_dvol([DvolPoint("BTC", T0 + h * HOUR, 40.0 + h) for h in range(0, 48, 6)])
    history = load_history(repo, rules, "BTC", PARAMS)
    assert (history.first_ms, history.last_ms) == (T0, END)

    for minute in (7, 59, 60, 61, 239, 240, 241, 1500, 1501, MINUTES):
        t_ms = T0 + minute * MIN
        frame = history.frame(t_ms)
        raw = repo.bars_1m("binance", "perp", "BTC", 0, t_ms - MIN + 1)  # t 之前已收盘的 1m 条
        for timeframe in TIMEFRAMES:
            got = frame.bars("binance", "perp", timeframe)
            assert all(bar.close_ms <= t_ms for bar in got)
            # 「全量聚合后按收盘时刻切」与「把数据截到 t 再聚合」逐条相同
            assert got == aggregate_bars(
                raw, timeframe, until_ms=closed_until(raw, t_ms), min_coverage=0.9
            ), (minute, timeframe)
        assert frame.price == (raw[-1].close if raw else None)
        assert all(snap.ts_ms <= t_ms for snap in frame.oi("binance"))
        assert frame.dvol is None or frame.dvol.ts_ms <= t_ms
        profile = frame.profile_bars(T0)
        assert all(bar.open_ms + MIN <= t_ms for bar in profile)
        assert {bar.venue for bar in profile} <= set(rules.range.profile_venues)

    assert len(history.frame(END).oi("binance")) == MINUTES // 30
    assert history.frame(T0 + 13 * HOUR).dvol == DvolPoint("BTC", T0 + 12 * HOUR, 52.0)
    assert history.frame(T0 + 90 * HOUR).dvol is None  # 最新点过旧


def test_history_price_goes_missing_when_bars_stop_and_empty_db_has_no_range(
    repo: MarketRepo, rules: StructureRules
) -> None:
    empty = load_history(repo, rules, "BTC", PARAMS)
    assert (empty.first_ms, empty.last_ms) == (None, None)
    assert empty.frame(T0).price is None
    assert empty.frame(T0).bars("binance", "perp", "1h") == ()

    seed_bars(repo, 120)
    history = load_history(repo, rules, "BTC", PARAMS)
    assert history.frame(T0 + 124 * MIN).price is not None  # 4 分钟内仍算新
    assert history.frame(T0 + 126 * MIN).price is None  # 超过 5 分钟没有新条
    # 数据停在 120 分钟：之后再怎么走，最后一个小时桶也不会因为「时间到了」多出来
    assert len(history.frame(T0 + 10 * HOUR).bars("binance", "perp", "1h")) == 2
    assert history.frame(T0).price is None


def test_daily_history_from_the_exchange_fills_days_before_the_1m_coverage(
    repo: MarketRepo, rules: StructureRules
) -> None:
    seed_bars(repo, MINUTES)
    day = TIMEFRAME_MS["1d"]
    htf = [
        BarHtf("binance", "perp", "BTC", "1d", T0 - 3 * day + i * day, 90.0, 99.0, 80.0, 95.0, 7.0)
        for i in range(6)  # 前三天只有日线；后三天与 1m 覆盖重叠（最后一根在未来）
    ]
    repo.upsert_bars_htf(htf)
    history = load_history(repo, rules, "BTC", PARAMS)

    at_noon = history.frame(T0 + 12 * HOUR).bars("binance", "perp", "1d")
    assert [b.open_ms for b in at_noon] == [T0 - 3 * day, T0 - 2 * day, T0 - day]
    after_two_days = history.frame(END).bars("binance", "perp", "1d")
    assert [b.open_ms for b in after_two_days] == [T0 + (i - 3) * day for i in range(5)]
    assert after_two_days[2] == from_htf(htf)[2]
    assert after_two_days[3].buy_base is not None  # 重叠的日子以 1m 聚合（带买卖量）为准
    assert history.frame(END).bars("bybit", "perp", "4h")[0].buy_base is None
    assert history.frame(END).bars("binance", "perp", "1d") is after_two_days  # 拼接结果有缓存


# ---------------------------------------------------------------- 线上取数
def _live(repo: MarketRepo, rules: StructureRules) -> LiveFrames:
    params = LiveParams(
        perp_start_ms=lambda now_ms: T0 - DAY,
        side_window_days=3,
        htf_limits={"1d": 400, "1w": 200},
        dvol_stale_ms=10 * MIN,
    )
    return LiveFrames(repo, rules, "BTC", BarCache(repo), params)


def test_live_frame_matches_history_frame_at_the_same_moment(
    repo: MarketRepo, rules: StructureRules
) -> None:
    seed_bars(repo, MINUTES)
    day = TIMEFRAME_MS["1d"]
    repo.upsert_bars_htf(
        [BarHtf("binance", "perp", "BTC", "1d", T0 - day, 90.0, 99.0, 80.0, 95.0, 7.0)]
    )
    repo.insert_oi(
        [OiSnap("bybit", "BTC", T0 + m * MIN, 1000.0, 1e8) for m in range(0, MINUTES, 60)]
    )
    history, live = load_history(repo, rules, "BTC", PARAMS), _live(repo, rules)

    for minute in (300, 301, 1440, 2000, MINUTES):  # 线上时间只会往前走
        now_ms = T0 + minute * MIN
        ours, theirs = live.frame(now_ms, 97_000.0), history.frame(now_ms)
        for (venue, market), timeframes in series_plan(rules).items():
            for timeframe in timeframes:
                assert ours.bars(venue, market, timeframe) == theirs.bars(
                    venue, market, timeframe
                ), (minute, venue, market, timeframe)
        assert ours.profile_bars(T0 + HOUR) == theirs.profile_bars(T0 + HOUR)
        assert ours.oi("bybit") == theirs.oi("bybit")
        assert ours.price == 97_000.0


def test_live_dvol_is_dropped_when_stale_and_history_is_read_once_a_day(
    repo: MarketRepo, rules: StructureRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_bars(repo, 60)
    live = _live(repo, rules)
    assert live.frame(T0 + HOUR, None).dvol is None
    repo.upsert_dvol(
        [DvolPoint("BTC", T0 - DAY, 40.0), DvolPoint("BTC", T0, 41.0),
         DvolPoint("BTC", T0 + 55 * MIN, 44.0)]
    )  # fmt: skip
    frame = live.frame(T0 + HOUR, None)
    assert frame.dvol == DvolPoint("BTC", T0 + 55 * MIN, 44.0)
    assert [p.value for p in frame.dvol_history] == [40.0, 41.0]
    assert live.frame(T0 + 2 * HOUR, None).dvol is None  # 最新点已超过时效

    reads: list[int] = []
    original = repo.dvol_points

    def counted(*args: Any) -> Any:
        reads.append(1)
        return original(*args)

    monkeypatch.setattr(repo, "dvol_points", counted)
    live.frame(T0 + 3 * HOUR, None)
    assert reads == []  # 同一天内沿用
    live.frame(T0 + DAY + HOUR, None)
    assert reads == [1]
