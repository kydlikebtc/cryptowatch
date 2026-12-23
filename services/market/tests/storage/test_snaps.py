"""快照 / 订单簿 / 期权链 / DVOL / 稳定币：往返、窗口、只留最近、清理。"""

from __future__ import annotations

from market.domain import (
    Bar1m,
    BookLevel,
    BookSnap,
    DvolPoint,
    FundingSnap,
    OiSnap,
    OptionChain,
    OptionQuote,
    PriceSnap,
    StablecoinCap,
    TradeBucket,
)
from market.storage.repo import MarketRepo

T0 = 1_797_674_400_000
MIN = 60_000


def book(ts_ms: int, bid: float = 99.0) -> BookSnap:
    return BookSnap(
        "binance",
        "spot",
        "BTC",
        ts_ms,
        bids=(BookLevel(bid, 1.5), BookLevel(bid - 1, 2.0)),
        asks=(BookLevel(bid + 2, 0.5),),
        depth_pct=3.0,
        covered_pct=2.4,
    )


def chain(ts_ms: int, index_price: float = 97_000.0) -> OptionChain:
    quotes = (
        OptionQuote(
            "BTC-25DEC26-100000-C", T0 + 86_400_000, 100_000.0, "call", 12.5, 1.0, 55.2, 97_100.0
        ),
        OptionQuote(
            "BTC-25DEC26-100000-P", T0 + 86_400_000, 100_000.0, "put", 3.0, 1.0, None, None
        ),
    )
    return OptionChain("deribit", "BTC", ts_ms, index_price, quotes)


def test_oi_funding_price_roundtrip_with_half_open_window(repo: MarketRepo) -> None:
    oi = [OiSnap("bybit", "BTC", T0 + i * MIN, 100.0 + i, 9.7e6) for i in range(3)]
    funding = [FundingSnap("bybit", "BTC", T0, 0.01, 8.0, T0 + 3_600_000),
               FundingSnap("hyperliquid", "BTC", T0, 0.00125, 1.0)]  # fmt: skip
    prices = [PriceSnap("coinbase", "BTC", T0, spot_price=97_001.0),
              PriceSnap("bybit", "BTC", T0, 97_010.0, 97_000.0, 97_005.0, None)]  # fmt: skip
    assert repo.insert_oi(oi) == 3
    assert repo.insert_oi(oi[:1]) == 1  # 幂等
    assert repo.insert_funding(funding) == 2
    assert repo.insert_prices(prices) == 2

    assert repo.oi_snaps("bybit", "BTC", T0, T0 + 2 * MIN) == tuple(oi[:2])
    assert repo.oi_snaps("okx", "BTC", 0, T0 * 2) == ()
    assert repo.funding_snaps("bybit", "BTC", T0, T0 + 1) == (funding[0],)
    hl = repo.funding_snaps("hyperliquid", "BTC", 0, T0 * 2)
    assert hl == (funding[1],)
    assert hl[0].next_funding_ms is None
    assert hl[0].rate_8h_pct == 0.01
    assert repo.price_snaps("coinbase", "BTC", 0, T0 * 2) == (prices[0],)
    assert repo.price_snaps("bybit", "BTC", 0, T0 * 2) == (prices[1],)


def test_books_come_back_newest_first_and_are_trimmed(repo: MarketRepo) -> None:
    for i in range(5):
        repo.insert_book(book(T0 + i * MIN, bid=99.0 + i))
    repo.insert_book(book(T0 + 4 * MIN, bid=500.0))  # 同一时刻重写
    latest = repo.latest_books("binance", "spot", "BTC", 10)
    assert [b.ts_ms for b in latest] == [T0 + 4 * MIN, T0 + 3 * MIN, T0 + 2 * MIN]  # book_keep=3
    assert latest[0] == book(T0 + 4 * MIN, bid=500.0)
    assert repo.latest_books("binance", "spot", "BTC", 2) == latest[:2]
    assert repo.latest_books("coinbase", "spot", "BTC", 2) == ()
    assert repo.latest_books("binance", "spot", "BTC", 0) == ()


def test_option_chain_keeps_only_the_latest_snapshot(repo: MarketRepo) -> None:
    assert repo.latest_option_chain("BTC") is None
    repo.save_option_chain(chain(T0))
    repo.save_option_chain(chain(T0 + MIN, index_price=98_000.0))
    repo.save_option_chain(chain(T0 - MIN, index_price=1.0))  # 迟到的旧快照不覆盖
    assert repo.latest_option_chain("BTC") == chain(T0 + MIN, index_price=98_000.0)
    assert repo.latest_option_chain("ETH") is None


def test_dvol_and_stablecoin_caps(repo: MarketRepo) -> None:
    assert repo.latest_dvol("BTC") is None
    repo.insert_dvol(DvolPoint("BTC", T0, 48.0))
    repo.insert_dvol(DvolPoint("BTC", T0 + MIN, 49.5))
    repo.insert_dvol(DvolPoint("BTC", T0 + MIN, 50.0))
    assert repo.latest_dvol("BTC") == DvolPoint("BTC", T0 + MIN, 50.0)

    caps = [StablecoinCap(T0 + i * 86_400_000, 3.0e11 + i) for i in range(3)]
    assert repo.upsert_stablecoin_caps(caps) == 3
    assert repo.upsert_stablecoin_caps(caps[1:]) == 2
    assert repo.stablecoin_caps(T0, T0 + 2 * 86_400_000) == tuple(caps[:2])


def test_prune_removes_old_rows_from_every_time_keyed_table(repo: MarketRepo) -> None:
    old, new = T0, T0 + 10 * MIN
    for ts in (old, new):
        repo.upsert_bars_1m([Bar1m("bybit", "perp", "BTC", ts, 1, 1, 1, 1, 1)])
        repo.upsert_trade_buckets([TradeBucket("bybit", "perp", "BTC", ts, 1, 1, 1, True)])
        repo.insert_oi([OiSnap("bybit", "BTC", ts, 1, 1)])
        repo.insert_funding([FundingSnap("bybit", "BTC", ts, 0.01, 8)])
        repo.insert_prices([PriceSnap("bybit", "BTC", ts, 1.0)])
        repo.insert_book(book(ts))
        repo.insert_dvol(DvolPoint("BTC", ts, 50))
        repo.upsert_stablecoin_caps([StablecoinCap(ts, 1)])
    repo.save_option_chain(chain(old))

    assert repo.prune_before(new) == 7  # DVOL 多留一段（一年分位要用），不在这 7 行里
    assert repo.prune_before(new) == 0
    assert len(repo.dvol_points("BTC", 0, new * 2)) == 2
    assert repo.bar_1m_bounds("bybit", "perp", "BTC") == (new, new)
    assert len(repo.oi_snaps("bybit", "BTC", 0, new * 2)) == 1
    assert [b.ts_ms for b in repo.latest_books("binance", "spot", "BTC", 5)] == [new]
    assert repo.latest_option_chain("BTC") is not None  # 最近一次快照不按时间清理
