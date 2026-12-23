"""成交去重与断线缺口：录制的两段会话 + 构造的断线场景。"""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from chain.collectors.hl.parse_ws import parse_trades
from chain.collectors.hl.trade_feed import TradeFeed
from chain.domain import HlTrade, StreamGap

from .hl_replay import load_ws, raw_trade


def _trades(*pairs: tuple[int, int]) -> tuple[HlTrade, ...]:
    return parse_trades([raw_trade(tid, ts_ms) for tid, ts_ms in pairs], "BTC").trades


def _session(name: str) -> list[tuple[HlTrade, ...]]:
    rows = [row["msg"]["data"] for row in load_ws(name) if row["msg"]["channel"] == "trades"]
    return [parse_trades(data, "BTC").trades for data in rows]


def _tids(items: Iterable[HlTrade]) -> list[int]:
    return [item.tid for item in items]


def test_first_connection_never_reports_a_gap() -> None:
    feed = TradeFeed("BTC")
    assert feed.on_online(1_000) is None
    assert _tids(feed.on_trades(_trades((1, 500), (2, 900)))) == [1, 2]
    assert (feed.gaps, feed.late) == (0, 0)


def test_recorded_reconnect_reports_the_outage_then_fills_from_the_snapshot() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    first = [trade for batch in _session("trades_session1") for trade in feed.on_trades(batch)]
    feed.on_offline()
    online_ms = first[-1].ts_ms + 3_000
    assert feed.on_online(online_ms) == StreamGap("BTC", first[-1].ts_ms, online_ms)
    second = [trade for batch in _session("trades_session2") for trade in feed.on_trades(batch)]
    keys = [(trade.ts_ms, trade.tid) for trade in (*first, *second)]
    assert len(keys) == len(set(keys)) == 103  # 两段合起来的不重复笔数
    assert [ts_ms for ts_ms, _ in keys] == sorted(ts_ms for ts_ms, _ in keys)
    assert (feed.duplicates, feed.gaps) == (28, 1)


@pytest.mark.parametrize(
    ("snapshot", "bridged", "overlap"),
    [
        (((2, 200), (3, 300)), True, 1),  # 有见过的成交
        (((8, 90), (9, 210)), True, 0),  # 快照最早一笔早于断线前最后一笔
        (((8, 300), (9, 310)), False, 0),  # 快照也够不着，中间可能漏了
    ],
)
def test_snapshot_coverage_is_logged_for_diagnosis(
    caplog: pytest.LogCaptureFixture,
    snapshot: tuple[tuple[int, int], ...],
    bridged: bool,
    overlap: int,
) -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    feed.on_trades(_trades((1, 100), (2, 200)))
    feed.on_offline()
    with caplog.at_level("INFO"):
        assert feed.on_online(400) == StreamGap("BTC", 200, 400)  # 接不接得上都报
        feed.on_trades(_trades(*snapshot))
        feed.on_trades(_trades((20, 500)))
    resumed = [vars(r)["ctx"] for r in caplog.records if r.message == "hl_trades_resumed"]
    assert [(ctx["bridged"], ctx["overlap"]) for ctx in resumed] == [(bridged, overlap)]


def test_no_trades_before_the_outage_uses_the_first_online_time() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(100)
    feed.on_offline()
    assert feed.on_online(500) == StreamGap("BTC", 100, 500)


def test_gap_never_ends_before_it_starts() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    feed.on_trades(_trades((1, 900)))
    feed.on_offline()
    assert feed.on_online(850) == StreamGap("BTC", 900, 900)  # 本机时钟比交易所慢


def test_never_online_means_no_gap() -> None:
    feed = TradeFeed("BTC")
    feed.on_offline()
    assert feed.on_online(900) is None
    assert feed.gaps == 0


def test_repeated_online_without_an_outage_is_not_a_gap() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    assert feed.on_online(10) is None


def test_repeated_outages_all_start_at_the_last_trade() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    feed.on_trades(_trades((1, 100)))
    gaps = []
    for at_ms in (200, 300):
        feed.on_offline()
        gaps.append(feed.on_online(at_ms))
    assert gaps == [StreamGap("BTC", 100, 200), StreamGap("BTC", 100, 300)]


def test_late_and_duplicate_trades() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    feed.on_trades(_trades((1, 100), (2, 200)))
    assert _tids(feed.on_trades(_trades((3, 150), (2, 200)))) == [3]  # 迟到照发，重复不发
    assert (feed.late, feed.duplicates, feed.emitted) == (1, 1, 3)
    assert _tids(feed.on_trades(_trades((2, 300)))) == [2]  # tid 相同但时刻不同是另一笔
    assert feed.on_trades(()) == ()


def test_memory_of_seen_trades_is_bounded() -> None:
    feed = TradeFeed("BTC")
    feed.on_online(0)
    feed.on_trades(_trades(*((i, i) for i in range(1, 20_100))))
    assert _tids(feed.on_trades(_trades((1, 1), (20_099, 20_099)))) == [1]
