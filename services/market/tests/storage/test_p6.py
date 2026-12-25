"""P6 新增的读写：小时主动买卖量、成交回补（不覆盖完整桶、同事务记批次）、缺口查询、清理。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from market.domain import Bar1m, TradeBucket
from market.domain_p6 import TakerHour, TradeFillBatch
from market.ports_p6 import BucketAuditStore, TakerHourStore, TradeFillStore
from market.storage import StorageError
from market.storage.repo import MarketRepo

MIN = 60_000
HOUR = 60 * MIN
T0 = 1_797_674_400_000  # 整点


def _bar(i: int, vol: float = 10.0) -> Bar1m:
    return Bar1m("coinbase", "spot", "BTC", T0 + i * MIN, 99.0, 101.0, 98.0, 100.0, vol)


def _bucket(i: int, *, complete: bool = True, buy: float = 6.0, trades: int = 5) -> TradeBucket:
    sell = 4.0 if trades else 0.0
    return TradeBucket("coinbase", "spot", "BTC", T0 + i * MIN, buy, sell, trades, complete)


def _batch(start: int, end: int, *, status: str = "done") -> TradeFillBatch:
    return TradeFillBatch(
        venue="coinbase", market="spot", symbol="BTC", start_ms=T0 + start * MIN,
        end_ms=T0 + end * MIN, status=status, first_trade_id=100, last_trade_id=199, trades=100,  # type: ignore[arg-type]
        written=0, overlap_minutes=2, overlap_dev_pct=0.1, volume_dev_pct=0.0,
        checked_ms=T0 + HOUR, retry_ms=T0 + 2 * HOUR,
    )  # fmt: skip


def _gaps(repo: MarketRepo) -> list[int]:
    found = repo.flow_gap_minutes("coinbase", "spot", "BTC", T0, T0 + HOUR)
    return [(open_ms - T0) // MIN for open_ms in found]


def test_repo_offers_the_new_capabilities(repo: MarketRepo) -> None:
    assert isinstance(repo, TakerHourStore)
    assert isinstance(repo, TradeFillStore)
    assert isinstance(repo, BucketAuditStore)


def test_gap_minutes_are_those_with_a_bar_but_no_usable_flow(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([_bar(0), _bar(1), _bar(2), _bar(3), _bar(4, vol=0.0)])
    repo.upsert_trade_buckets(
        [
            _bucket(0),
            _bucket(1, complete=False),
            _bucket(3, buy=0.0, trades=0),  # 说自己完整却一笔没有，而交易所的 K 线有量
            _bucket(4, buy=0.0, trades=0),  # K 线也没有量：真的没成交
            _bucket(5, complete=False),  # 还没有 K 线
        ]
    )
    assert _gaps(repo) == [1, 2, 3]
    bars = repo.bars_1m("coinbase", "spot", "BTC", T0, T0 + HOUR)
    assert [bar.buy_base for bar in bars] == [6.0, None, None, None, 0.0]


def test_empty_series_has_no_gaps(repo: MarketRepo) -> None:
    assert _gaps(repo) == []


def test_fill_never_overwrites_a_complete_bucket(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([_bar(i) for i in range(4)])
    live = [_bucket(0, buy=1.0), _bucket(1, buy=2.0, complete=False), _bucket(3, buy=0.0, trades=0)]
    repo.upsert_trade_buckets(live)

    written = repo.commit_trade_fill(_batch(0, 4), [_bucket(i, buy=7.0) for i in range(4)])

    assert written == 3  # 0 号分钟已有完整的实时桶
    bars = repo.bars_1m("coinbase", "spot", "BTC", T0, T0 + HOUR)
    assert [bar.buy_base for bar in bars] == [1.0, 7.0, 7.0, 7.0]
    (record,) = repo.fill_batches("coinbase", "spot", "BTC", T0, T0 + HOUR)
    assert record == replace(_batch(0, 4), written=3)  # 记的是实际写入数


def test_repeating_a_fill_changes_nothing(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([_bar(0)])
    assert repo.commit_trade_fill(_batch(0, 1), [_bucket(0, buy=7.0)]) == 1
    assert repo.commit_trade_fill(_batch(0, 1), [_bucket(0, buy=9.0)]) == 0
    assert repo.bars_1m("coinbase", "spot", "BTC", T0, T0 + MIN)[0].buy_base == 7.0


def test_rejected_batch_records_the_reason_without_touching_buckets(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([_bar(0)])
    assert repo.commit_trade_fill(_batch(0, 1, status="rejected"), []) == 0
    assert _gaps(repo) == [0]
    assert repo.fill_batches("coinbase", "spot", "BTC", T0, T0 + MIN)[0].status == "rejected"


def test_fill_and_record_are_one_transaction(
    repo: MarketRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """记录写不进去时桶也不能留下：否则重启后不知道这一段是怎么来的。"""
    from market.storage import p6

    repo.upsert_bars_1m([_bar(0)])

    def broken(*_: object) -> int:
        from sqlalchemy.exc import OperationalError

        raise OperationalError("insert", {}, Exception("disk full"))

    monkeypatch.setattr(p6, "upsert", broken)
    with pytest.raises(StorageError):
        repo.commit_trade_fill(_batch(0, 1), [_bucket(0)])
    monkeypatch.undo()
    assert _gaps(repo) == [0]
    assert repo.fill_batches("coinbase", "spot", "BTC", T0, T0 + HOUR) == ()


def test_batches_are_found_by_overlap(repo: MarketRepo) -> None:
    for start, end in ((0, 10), (10, 20), (20, 30)):
        repo.commit_trade_fill(_batch(start, end), [])
    found = repo.fill_batches("coinbase", "spot", "BTC", T0 + 9 * MIN, T0 + 20 * MIN)
    assert [(b.start_ms - T0) // MIN for b in found] == [0, 10]
    assert repo.fill_batches("okx", "perp", "BTC", T0, T0 + HOUR) == ()


def test_taker_hours_round_trip_and_overwrite(repo: MarketRepo) -> None:
    hours = [TakerHour("okx", "perp", "BTC", T0 + i * HOUR, 10.0 + i, 8.0) for i in range(3)]
    assert repo.upsert_taker_hours(hours) == 3
    assert repo.upsert_taker_hours([replace(hours[1], buy_base=99.0)]) == 1
    found = repo.taker_hours("okx", "perp", "BTC", T0, T0 + 2 * HOUR)
    assert [(h.buy_base, h.net_base) for h in found] == [(10.0, 2.0), (99.0, 91.0)]


def test_new_tables_follow_the_common_retention(repo: MarketRepo) -> None:
    repo.upsert_taker_hours([TakerHour("okx", "perp", "BTC", T0 + i * HOUR, 1, 1) for i in (0, 1)])
    repo.commit_trade_fill(_batch(0, 10), [])
    repo.commit_trade_fill(_batch(50, 70), [])
    assert repo.prune_before(T0 + HOUR) == 2
    assert len(repo.taker_hours("okx", "perp", "BTC", T0, T0 + 9 * HOUR)) == 1
    assert len(repo.fill_batches("coinbase", "spot", "BTC", T0, T0 + 9 * HOUR)) == 1


def _distrust(repo: MarketRepo, start: int = 0, end: int = 60) -> list[tuple[int, float]]:
    found = repo.distrust_short_buckets(
        "coinbase", "spot", "BTC", T0 + start * MIN, T0 + end * MIN, min_share=0.01, min_base=0.0625
    )
    return [((item.open_ms - T0) // MIN, round(item.short_base, 6)) for item in found]


def test_a_complete_bucket_short_of_its_bar_is_marked_incomplete_once(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([_bar(0), _bar(1), _bar(2)])
    repo.upsert_trade_buckets([_bucket(0), _bucket(1, buy=1.0), _bucket(2)])
    assert _distrust(repo) == [(1, 5.0)]
    assert _gaps(repo) == [1]
    assert _distrust(repo) == []  # 重复执行不再有动作
    assert _gaps(repo) == [1]


@pytest.mark.parametrize(
    ("vol", "buy", "short"),
    [
        (12.5, 8.375, False),  # 差 0.125，刚好 1%
        (12.5, 8.374, True),
        (5.0, 0.9375, False),  # 差 0.0625，刚好在下限上（1% 是 0.05）
        (5.0, 0.937, True),
        (10.0, 6.0, False),
        (5.0, 6.0, False),  # 比 K 线多：不是漏了成交
    ],
)
def test_the_threshold_is_exclusive_and_one_sided(
    repo: MarketRepo, vol: float, buy: float, short: bool
) -> None:
    """`_bucket` 的主动卖固定 4.0，所以成交量是 `buy + 4`。"""
    repo.upsert_bars_1m([_bar(0, vol=vol)])
    repo.upsert_trade_buckets([_bucket(0, buy=buy)])
    assert bool(_distrust(repo)) is short


def test_buckets_the_audit_leaves_alone(repo: MarketRepo) -> None:
    own_flow = replace(_bar(4), buy_base=6.0, sell_base=4.0)
    repo.upsert_bars_1m([_bar(0), _bar(1), own_flow, _bar(9)])
    other = replace(_bucket(0, buy=1.0), venue="bybit", market="perp")
    left = [
        _bucket(0, complete=False, buy=1.0),  # 本来就不完整
        _bucket(1, buy=0.0, trades=0),  # 一笔都没有的由读端排除
        _bucket(3, buy=1.0),  # 没有 K 线，无从比起
        _bucket(4, buy=1.0),  # K 线自带买卖量，用不到桶
        _bucket(9, buy=1.0),  # 在范围之外
        other,
    ]
    repo.upsert_trade_buckets(left)
    assert _distrust(repo, end=9) == []
    assert _distrust(repo, start=10) == []


@pytest.mark.parametrize(
    ("status", "written", "found"),
    [
        ("done", 3, []),  # 整段都是逐笔补回来的：比 K 线少也不是漏
        ("done", 2, [(1, 5.0)]),  # 夹着实时流写的桶，分不清是哪一个，照查
        ("rejected", 0, [(1, 5.0)]),
    ],
)
def test_minutes_refilled_trade_by_trade_are_not_audited(
    repo: MarketRepo, status: str, written: int, found: list[tuple[int, float]]
) -> None:
    repo.upsert_bars_1m([_bar(i) for i in range(4)])
    refilled = [_bucket(0), _bucket(1, buy=1.0), _bucket(2)][:written]
    repo.commit_trade_fill(_batch(0, 3, status=status), refilled)
    repo.upsert_trade_buckets([_bucket(1, buy=1.0), _bucket(3, buy=2.0)])
    assert _distrust(repo) == [*found, (3, 4.0)]  # 右端那一分钟不在这一批里
