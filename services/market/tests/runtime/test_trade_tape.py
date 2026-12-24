"""逐笔成交的定位与翻页：从哪一笔开始、编号是否连续、翻到哪里为止。"""

from __future__ import annotations

import pytest

from market.runtime.trade_fill_plan import MinuteFlow
from market.runtime.trade_tape import TapeError, TapeReader
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from netkit import CollectorError, HttpRequestError

from .tape_fakes import BASE_ID, SYMBOL, FakeTape

EPOCH = 1_797_600_000_000 - 1_797_600_000_000 % MINUTE_MS
NOW = EPOCH + 2 * DAY_MS
FULL = MinuteFlow(5.0, 5.0, 4)


@pytest.fixture
def tape() -> FakeTape:
    return FakeTape(EPOCH, lambda: NOW)


def _reader(tape: FakeTape, *, page: int = 50, parallel: int = 2) -> TapeReader:
    return TapeReader(tape, SYMBOL, page=page, parallel=parallel)


async def test_every_minute_of_the_window_is_rebuilt(tape: FakeTape) -> None:
    start, end = NOW - 3 * HOUR_MS, NOW - 3 * HOUR_MS + 10 * MINUTE_MS
    got = await _reader(tape).read(start, end)
    assert dict(got.flows) == dict.fromkeys(range(start, end, MINUTE_MS), FULL)
    assert got.trades == 40
    assert (got.first_id, got.last_id) == (tape.id_at(start), tape.id_at(end) - 1)


async def test_finding_the_start_takes_a_handful_of_single_trade_requests(tape: FakeTape) -> None:
    await _reader(tape).read(NOW - 30 * DAY_MS, NOW - 30 * DAY_MS + 10 * MINUTE_MS)
    probes = [call for call in tape.calls if call[1] == 1]
    assert len(probes) <= 14


async def test_trades_slightly_out_of_order_around_the_start_are_not_lost() -> None:
    """编号相邻的两笔时刻可能差几毫秒颠倒：先翻到一笔早于窗口的，不等于窗口里的已经翻完。"""
    start = NOW - HOUR_MS

    class Swapped(FakeTape):
        def ts_of(self, trade_id: int) -> int:
            nudge = {self.id_at(start): -3, self.id_at(start) - 1: 15_003}
            return FakeTape.ts_of(self, trade_id) + nudge.get(trade_id, 0)

    got = await _reader(Swapped(EPOCH, lambda: NOW), page=1, parallel=1).read(
        start, start + 2 * MINUTE_MS
    )
    assert got.flows[start].trades == 4


async def test_adjacent_windows_reuse_what_is_already_known(tape: FakeTape) -> None:
    reader = _reader(tape)
    start = NOW - 20 * DAY_MS
    await reader.read(start, start + 30 * MINUTE_MS)
    tape.calls.clear()
    await reader.read(start - 30 * MINUTE_MS, start)
    assert len([call for call in tape.calls if call[1] == 1]) <= 2


async def test_a_missing_trade_id_breaks_the_tape(tape: FakeTape) -> None:
    start = NOW - HOUR_MS
    tape.missing = frozenset({tape.id_at(start) + 7})
    with pytest.raises(TapeError, match="不连续"):
        await _reader(tape).read(start, start + 10 * MINUTE_MS)


async def test_no_trade_after_the_window_yet_is_not_an_empty_minute(tape: FakeTape) -> None:
    # 交易所停了：窗口之后一笔都没有，证明不了窗口里的已经给全
    with pytest.raises(TapeError, match="还没有更晚的成交"):
        await _reader(tape).read(NOW - 5 * MINUTE_MS, NOW + MINUTE_MS)


async def test_a_window_before_the_first_trade_is_refused(tape: FakeTape) -> None:
    tape.first_id = tape.id_at(NOW - HOUR_MS)
    with pytest.raises(TapeError):
        await _reader(tape).read(NOW - 5 * HOUR_MS, NOW - 5 * HOUR_MS + MINUTE_MS)


async def test_an_empty_exchange_is_refused(tape: FakeTape) -> None:
    tape.first_id = BASE_ID + 10**9
    with pytest.raises(TapeError):
        await _reader(tape).read(NOW - HOUR_MS, NOW - HOUR_MS + MINUTE_MS)


async def test_a_quiet_stretch_does_not_confuse_the_search() -> None:
    """窗口之后有一段没人成交：起始那一笔离窗口末尾很远，也照样能定位。"""

    class Quiet(FakeTape):
        def ts_of(self, trade_id: int) -> int:
            ts = self.epoch_ms + (trade_id - BASE_ID) * 15_000
            return ts if trade_id < BASE_ID else ts + 2 * HOUR_MS

        def id_at(self, ts_ms: int) -> int:
            shifted = ts_ms if ts_ms < self.epoch_ms else ts_ms - 2 * HOUR_MS
            return BASE_ID + (shifted - self.epoch_ms) // 15_000

    tape = Quiet(EPOCH, lambda: NOW)
    got = await _reader(tape).read(EPOCH - 5 * MINUTE_MS, EPOCH + 3 * MINUTE_MS)
    assert got.trades == 20
    assert set(got.flows) == set(range(EPOCH - 5 * MINUTE_MS, EPOCH, MINUTE_MS))


async def test_a_collector_error_passes_through(tape: FakeTape) -> None:
    tape.fail_next = [HttpRequestError("超时", path="/trades", attempts=3)]
    with pytest.raises(CollectorError):
        await _reader(tape).read(NOW - HOUR_MS, NOW - HOUR_MS + MINUTE_MS)


async def test_reading_stops_at_the_page_limit(tape: FakeTape) -> None:
    reader = TapeReader(tape, SYMBOL, page=2, parallel=1, max_pages=3)
    with pytest.raises(TapeError, match="页"):
        await reader.read(NOW - HOUR_MS, NOW - HOUR_MS + 10 * MINUTE_MS)


async def test_the_first_trades_ever_are_reachable() -> None:
    """窗口左端就是历史上的第一笔附近：翻到编号 1 为止也算翻完。"""
    first = FakeTape(NOW - 2 * HOUR_MS + BASE_ID * 15_000, lambda: NOW, first_id=1)
    start = first.ts_of(1) - first.ts_of(1) % MINUTE_MS
    got = await _reader(first).read(start, start + 3 * MINUTE_MS)
    assert got.first_id == 1
