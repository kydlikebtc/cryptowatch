"""行情库读取器：窗口换算、只给已收盘的、覆盖度、高周期 K 线兜底、各点序列的可得时刻。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from market.calc._bars import aggregate_bars
from market.domain import BarHtf, DvolPoint, FundingSnap, HtfInterval, OiSnap, StablecoinCap
from market.domain_p2 import LiqBucket, Timeframe
from market.p4.reader import QQQ_SYMBOL, MarketReader, ReaderParams
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.asof import AsOf, LookaheadError
from quant.series import TF_MS, SeriesReader, Tf

from .helpers import DAY, HOUR, MIN, SYMBOL, T0, bar, bars, point

PARAMS = ReaderParams(own_min_coverage=0.9, basis_step_ms=5 * MIN, stable_delay_ms=6 * HOUR)
MakeReader = Callable[[int], MarketReader]


@pytest.fixture
def at(repo: MarketRepo, store: P4Store) -> MakeReader:
    return lambda now_ms: MarketReader(repo, store, SYMBOL, now_ms, PARAMS)


def htf(open_ms: int, interval: HtfInterval, close: float, symbol: str = SYMBOL) -> BarHtf:
    return BarHtf("binance", "perp", symbol, interval, open_ms, close, close, close, close, 9.0)


# ---------------------------------------------------------------- K 线
def test_window_is_open_closed_on_close_time(repo: MarketRepo, at: MakeReader) -> None:
    repo.upsert_bars_1m(bars(T0, 4 * 60))
    reader: SeriesReader = at(T0 + 4 * HOUR)
    got = reader.bars("binance", "perp", "1h", T0 + HOUR, T0 + 3 * HOUR)
    assert [b.close_ms for b in got] == [T0 + 2 * HOUR, T0 + 3 * HOUR]
    # 窗口左端落在桶中间：那个桶收盘在窗口里，要完整给出
    got = reader.bars("binance", "perp", "1h", T0 + HOUR + 1, T0 + 2 * HOUR)
    assert [(b.open_ms, b.coverage) for b in got] == [(T0 + HOUR, 1.0)]
    assert reader.bars("binance", "perp", "1h", T0 + HOUR, T0 + HOUR) == ()
    assert reader.bars("okx", "perp", "1h", T0, T0 + HOUR) == ()


@pytest.mark.parametrize("tf", ["15m", "1h", "4h", "1d"])
def test_aggregation_matches_the_p2_engine(repo: MarketRepo, at: MakeReader, tf: Timeframe) -> None:
    raw = [b for b in bars(T0, 2 * DAY // MIN) if b.open_ms % (97 * MIN)]  # 每 97 分钟缺一根
    repo.upsert_bars_1m(raw)
    now = T0 + 2 * DAY
    got = at(now).bars("binance", "perp", tf, T0, now)
    want = aggregate_bars(raw, tf, until_ms=now, min_coverage=0.01)
    assert len(got) == len(want) > 0
    for mine, theirs in zip(got, want, strict=True):
        assert (mine.open_ms, mine.close_ms) == (theirs.open_ms, theirs.close_ms)
        assert (mine.open, mine.high, mine.low, mine.close) == (
            theirs.open, theirs.high, theirs.low, theirs.close,
        )  # fmt: skip
        assert mine.vol_base == pytest.approx(theirs.vol_base)
        assert mine.net_base == pytest.approx(theirs.net_base)
        assert mine.coverage == pytest.approx(theirs.minutes * MIN / TF_MS[tf])


def test_open_bucket_and_future_are_never_returned(repo: MarketRepo, at: MakeReader) -> None:
    repo.upsert_bars_1m(bars(T0, 100))
    reader = at(T0 + 100 * MIN)
    assert [b.open_ms for b in reader.bars("binance", "perp", "1h", T0, T0 + DAY)] == [T0]
    fifteen = reader.bars("binance", "perp", "15m", T0, T0 + DAY)
    assert fifteen[-1].close_ms == T0 + 90 * MIN


def test_a_missing_side_volume_blanks_the_whole_bucket(repo: MarketRepo, at: MakeReader) -> None:
    raw = bars(T0, 120)
    raw[70] = replace(raw[70], buy_base=None, sell_base=None)
    repo.upsert_bars_1m(raw)
    first, second = at(T0 + 2 * HOUR).bars("binance", "perp", "1h", T0, T0 + 2 * HOUR)
    assert first.net_base == pytest.approx(60 * 0.5)
    assert second.buy_base is second.sell_base is None


def test_htf_bars_fill_what_own_bars_do_not_cover(repo: MarketRepo, at: MakeReader) -> None:
    # 第 1 天只有后半天的 1m；第 2 天完整；第 0 天只有场所日线
    repo.upsert_bars_1m([*bars(T0 + DAY + 12 * HOUR, 720), *bars(T0 + 2 * DAY, 1440)])
    repo.upsert_bars_htf([htf(T0 + d * DAY, "1d", 7.0 + d) for d in range(4)])
    now = T0 + 3 * DAY + HOUR  # 第 3 天的日线还没收盘
    got = at(now).bars("binance", "perp", "1d", T0 - DAY, now)
    assert [(b.open_ms, b.coverage) for b in got] == [
        (T0, 1.0), (T0 + DAY, 1.0), (T0 + 2 * DAY, 1.0),
    ]  # fmt: skip
    assert (got[0].close, got[1].close) == (7.0, 8.0)
    assert got[1].buy_base is None
    assert got[2].buy_base is not None  # 自有条带买卖量，优先
    assert got[2].close != 9.0


def test_partial_own_bar_survives_when_there_is_nothing_better(
    repo: MarketRepo, at: MakeReader
) -> None:
    repo.upsert_bars_1m(bars(T0 + 30 * MIN, 30))
    (got,) = at(T0 + HOUR).bars("binance", "perp", "1h", T0, T0 + HOUR)
    assert got.coverage == 0.5


def test_weekly_bars_start_on_monday(repo: MarketRepo, at: MakeReader) -> None:
    monday = T0 - 4 * DAY  # 2026-12-14
    repo.upsert_bars_htf([htf(monday, "1w", 5.0)])
    (got,) = at(monday + 7 * DAY).bars("binance", "perp", "1w", monday, monday + 7 * DAY)
    assert (got.open_ms, got.close_ms) == (monday, monday + 7 * DAY)


def test_other_symbols_in_the_htf_table_are_invisible(repo: MarketRepo, at: MakeReader) -> None:
    repo.upsert_bars_htf([htf(T0, "1d", 600.0, QQQ_SYMBOL), htf(T0, "1h", 600.0, QQQ_SYMBOL)])
    reader = at(T0 + DAY)
    assert reader.bars("binance", "perp", "1d", T0 - 1, T0 + DAY) == ()
    (got,) = reader.points("qqq_px:binance", T0, T0 + DAY)
    assert (got.ts_ms, got.avail_ms, got.value) == (T0, T0 + HOUR, 600.0)
    assert reader.points("qqq_px:bybit", T0, T0 + DAY) == ()


def test_unknown_series_is_a_programming_error(at: MakeReader) -> None:
    with pytest.raises(ValueError, match="nyse"):
        at(T0).bars("nyse", "perp", "1h", 0, T0)
    with pytest.raises(KeyError):
        at(T0).points("oi_base", 0, T0)


# ---------------------------------------------------------------- 点序列
def test_snapshots_are_available_when_taken(repo: MarketRepo, at: MakeReader) -> None:
    repo.insert_oi([OiSnap("bybit", SYMBOL, T0 + i * MIN, 10.0 + i, 1.0) for i in range(3)])
    repo.insert_funding([FundingSnap("okx", SYMBOL, T0 + MIN, 0.01, 4.0)])
    repo.upsert_dvol([DvolPoint(SYMBOL, T0 + MIN, 50.0)])
    reader = at(T0 + HOUR)
    window = (T0, T0 + MIN)
    assert [(p.ts_ms, p.avail_ms, p.value) for p in reader.points("oi_base:bybit", *window)] == [
        (T0 + MIN, T0 + MIN, 11.0)
    ]
    assert [p.value for p in reader.points("funding_8h_pct:okx", *window)] == [0.02]
    assert [p.value for p in reader.points("dvol", *window)] == [50.0]
    assert reader.points("dvol", T0 + MIN, T0 + MIN) == ()


def test_basis_pairs_sampled_closes(repo: MarketRepo, at: MakeReader) -> None:
    mark = [bar(T0 + i * MIN, 101.0, market="mark", vol=0.0, buy=None) for i in range(11)]
    spot = [bar(T0 + i * MIN, 100.0, market="spot") for i in range(11) if i != 5]
    repo.upsert_bars_1m([*mark, *spot])
    got = at(T0 + HOUR).points("basis_pct:binance", T0, T0 + 11 * MIN)
    assert [(p.ts_ms - T0, p.avail_ms - T0) for p in got] == [(0, MIN), (10 * MIN, 11 * MIN)]
    assert got[0].value == pytest.approx(1.0)
    # 右端钳到 10 分钟：第 10 分钟那根要到第 11 分钟才收盘
    assert len(at(T0 + HOUR).points("basis_pct:binance", T0, T0 + 10 * MIN)) == 1


def test_stable_caps_become_available_after_the_day_plus_delay(
    repo: MarketRepo, at: MakeReader
) -> None:
    repo.upsert_stablecoin_caps([StablecoinCap(T0, 1e11), StablecoinCap(T0 + DAY, 2e11)])
    reader = at(T0 + 10 * DAY)
    (got,) = reader.points("stable_cap_usd", T0, T0 + 30 * HOUR)
    assert (got.ts_ms, got.avail_ms, got.value) == (T0, T0 + 30 * HOUR, 1e11)
    assert reader.points("stable_cap_usd", T0, T0 + 30 * HOUR - 1) == ()


def test_liquidations_keep_real_zeros_and_drop_incomplete_minutes(
    repo: MarketRepo, at: MakeReader
) -> None:
    def liq(i: int, long_usd: float, *, complete: bool = True, venue: str = "binance") -> LiqBucket:
        return LiqBucket(venue, SYMBOL, T0 + i * MIN, long_usd, 5.0, 1, complete, True)  # type: ignore[arg-type]

    repo.upsert_liq_buckets(
        [liq(0, 0.0), liq(1, 3.0, complete=False), liq(2, 4.0), liq(2, 9.0, venue="bybit")]
    )
    reader = at(T0 + HOUR)
    got = reader.points("liq_long_usd:binance", T0, T0 + 3 * MIN)
    assert [(p.ts_ms - T0, p.avail_ms - T0, p.value) for p in got] == [
        (0, MIN, 0.0), (2 * MIN, 3 * MIN, 4.0),
    ]  # fmt: skip
    assert [p.value for p in reader.points("liq_short_usd:bybit", T0, T0 + DAY)] == [5.0]


def test_minute_series_are_read_once_a_day_and_cut_exactly(
    repo: MarketRepo, at: MakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """跨日窗口按日分块拼起来，与逐点按左开右闭筛出来的一致；同一天只问一次库。"""
    day = T0 // DAY * DAY
    minutes = [day + i * 7 * MIN for i in range(3 * DAY // (7 * MIN))] + [day + DAY, day + 2 * DAY]
    repo.insert_oi([OiSnap("okx", SYMBOL, at_ms, at_ms / MIN, 1.0) for at_ms in minutes])
    repo.upsert_liq_buckets(
        [LiqBucket("bybit", SYMBOL, at_ms, 1.0, 2.0, 1, True, True) for at_ms in minutes]
    )
    asked: list[tuple[str, int]] = []
    for name in ("oi_snaps", "liq_buckets"):
        real = getattr(repo, name)

        def counted(*args: object, name: str = name, real: Any = real) -> Any:
            asked.append((name, int(args[-2])))  # type: ignore[call-overload]
            return real(*args)

        monkeypatch.setattr(repo, name, counted)
    reader = at(day + 10 * DAY)
    edges = (day, day + 1, day + MIN, day + DAY - MIN, day + DAY, day + DAY + 1, day + 3 * DAY)
    for start in edges:
        for end in edges:
            oi = [p.ts_ms for p in reader.points("oi_base:okx", start, end)]
            assert oi == sorted({ms for ms in minutes if start < ms <= end})
            for side in ("long", "short"):
                liq = reader.points(f"liq_{side}_usd:bybit", start, end)
                assert [p.ts_ms for p in liq] == sorted(
                    {m for m in minutes if start < m + MIN <= end}
                )
    assert len(asked) == len(set(asked)) == 2 * 3  # 两类各三天


def test_a_window_reaching_back_for_years_is_read_whole(
    repo: MarketRepo, at: MakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗口从很早开始时不一天天去问库，结果照旧。"""
    repo.insert_oi([OiSnap("okx", SYMBOL, T0, 5.0, 1.0)])
    calls: list[int] = []
    real = repo.oi_snaps
    monkeypatch.setattr(repo, "oi_snaps", lambda *args: calls.append(1) or real(*args))  # type: ignore[func-returns-value]
    assert [p.value for p in at(T0 + DAY).points("oi_base:okx", 0, T0 + DAY)] == [5.0]
    assert len(calls) == 1


def test_a_cached_day_never_shows_what_comes_later(repo: MarketRepo, at: MakeReader) -> None:
    """整天读进缓存，但「现在」与窗口右端之后的点照样不给。"""
    repo.insert_oi([OiSnap("okx", SYMBOL, T0 + i * HOUR, float(i), 1.0) for i in range(4)])
    reader = at(T0 + 2 * HOUR)
    assert [p.value for p in reader.points("oi_base:okx", T0, T0 + DAY)] == [1.0, 2.0]
    assert [p.value for p in reader.points("oi_base:okx", T0, T0 + HOUR)] == [1.0]


def test_recorded_series_come_from_the_p4_table(store: P4Store, at: MakeReader) -> None:
    store.insert_points({"opt.gex_usd": [point(T0, 1.0), point(T0 + HOUR, 2.0)]})
    assert [p.value for p in at(T0 + MIN).points("opt.gex_usd", 0, T0 + DAY)] == [1.0]


# ---------------------------------------------------------------- 截断重算
@pytest.mark.parametrize("tf", ["15m", "1h", "4h"])
def test_later_data_never_changes_an_earlier_view(repo: MarketRepo, at: MakeReader, tf: Tf) -> None:
    """只有 t 之前数据的库，与后来又写进一天数据的库，钳到 t 读出来必须一样。"""
    t = T0 + 9 * HOUR
    repo.upsert_bars_1m(bars(T0, 9 * 60))
    repo.insert_oi([OiSnap("bybit", SYMBOL, T0 + i * HOUR, float(i), 1.0) for i in range(10)])
    early = AsOf(at(t), t, strict=True)
    before = early.bars("binance", "perp", tf, T0, t), early.points("oi_base:bybit", T0, t)

    repo.upsert_bars_1m(bars(t, 24 * 60, base=1.0))
    repo.insert_oi([OiSnap("bybit", SYMBOL, t + HOUR, 99.0, 1.0)])
    late = AsOf(at(t + DAY), t, strict=True)
    after = late.bars("binance", "perp", tf, T0, t), late.points("oi_base:bybit", T0, t)

    assert before == after
    assert before[0]
    assert before[1]
    with pytest.raises(LookaheadError):
        late.bars("binance", "perp", tf, T0, t + 1)


def test_params_are_validated() -> None:
    for name, bad in (("own_min_coverage", 0), ("basis_step_ms", 30_000), ("stable_delay_ms", -1)):
        with pytest.raises(ValueError, match=name):
            replace(PARAMS, **{name: bad})
