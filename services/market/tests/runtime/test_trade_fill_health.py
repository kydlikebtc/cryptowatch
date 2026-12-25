"""成交回补的健康：哪些情况算「数据源不可用」、何时恢复、最近一次正常记到哪一刻。

中继拿 `last_ok_ms` 离现在多久判断中断，所以除了 `ok`，这个时刻也要对。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from market.domain import SourceHealth, TradeBucket
from market.domain_p6 import TradeFillBatch
from market.runtime.testing import ManualClock
from market.runtime.trade_fill import StepResult, TradeFiller
from market.runtime.trade_fill_plan import FillPolicy, Window
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from market.storage.repo import MarketRepo, open_repo
from netkit import HttpRequestError

from .tape_fakes import SIZE, SYMBOL, FakeTape, bar, live_bucket

EPOCH = 1_797_600_000_000 - 1_797_600_000_000 % MINUTE_MS
NOW = EPOCH + 2 * DAY_MS + 30_000
END = NOW - NOW % MINUTE_MS
POLICY = FillPolicy(days=1, page=50)
RETRY_MS = round(POLICY.retry_h * HOUR_MS)
VOL = 4 * SIZE
BUY = 6.0
"""每分钟主动买 6、主动卖 4：两侧差得够多，方向弄反时必然与实时桶对不上。"""
FILLED, REJECTED = StepResult.FILLED, StepResult.REJECTED
IDLE, FAILED = StepResult.IDLE, StepResult.FAILED


def _ago(minute: int) -> int:
    return END - minute * MINUTE_MS


def _size(trade_id: int) -> float:
    """假接口里偶数编号是主动买、奇数是主动卖，每分钟各 2 笔。"""
    return BUY / 2 if trade_id % 2 == 0 else (VOL - BUY) / 2


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW)


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


@pytest.fixture
def tape(clock: ManualClock) -> FakeTape:
    return FakeTape(EPOCH, clock.now_ms, size_of=_size)


@pytest.fixture
def filler(tape: FakeTape, repo: MarketRepo, clock: ManualClock) -> TradeFiller:
    return TradeFiller(tape, repo, SYMBOL, clock, POLICY)


def _live(*spans: range, buy: float = BUY) -> list[TradeBucket]:
    """这几段（多少分钟前）的实时完整桶。"""
    return [live_bucket(_ago(m), buy=buy, sell=VOL - buy) for span in spans for m in span]


def _segment(
    repo: MarketRepo, gaps: range, *, live: bool = True, vol: float = VOL, buy: float = BUY
) -> None:
    """`gaps`（多少分钟前）缺买卖量，K 线成交量为 `vol`；`live` 为真时两侧各有 3 个实时桶可比。"""
    repo.upsert_bars_1m([bar(_ago(m), vol) for m in gaps])
    if live:
        sides = (range(gaps.start - 3, gaps.start), range(gaps.stop, gaps.stop + 3))
        repo.upsert_bars_1m([bar(_ago(m)) for side in sides for m in side])
        repo.upsert_trade_buckets(_live(*sides, buy=buy))


def _ids(tape: FakeTape, *spans: range) -> frozenset[int]:
    """这几段（多少分钟前）的成交编号。"""
    return frozenset(
        i
        for span in spans
        for i in range(tape.id_at(_ago(span.stop)), tape.id_at(_ago(span.start)))
    )


def _distort(tape: FakeTape, *spans: range) -> None:
    """这几段（多少分钟前）的成交接口返回的量偏大两成。"""
    wrong = _ids(tape, *spans)
    tape.size_of = lambda i: _size(i) * (1.2 if i in wrong else 1.0)


async def _steps(filler: TradeFiller, count: int) -> list[StepResult]:
    return [await filler.step() for _ in range(count)]


async def _fail(filler: TradeFiller, tape: FakeTape, times: int) -> None:
    for _ in range(times):
        tape.fail_next = [HttpRequestError("超时", path="/trades", attempts=3)]
        assert await filler.step() is FAILED


def _only(health: tuple[SourceHealth, ...]) -> SourceHealth:
    [entry] = health
    assert entry.source == "market.trade_fill"
    assert not entry.ok
    return entry


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


def _batches(repo: MarketRepo) -> tuple[TradeFillBatch, ...]:
    return repo.fill_batches("coinbase", "spot", SYMBOL, 0, END)


# ------------------------------------------------------------ 只与 K 线对不上
@pytest.mark.parametrize("live", [True, False], ids=["与实时桶一致", "附近没有实时桶"])
async def test_a_batch_that_only_disagrees_with_the_bars_is_not_an_outage(
    filler: TradeFiller, repo: MarketRepo, clock: ManualClock,
    caplog: pytest.LogCaptureFixture, live: bool,
) -> None:  # fmt: skip
    """成交取全了，过半分钟的 K 线偏：整段不写、留日志与批次记录，到点重试再被拒也一样。"""
    _segment(repo, range(60, 63))
    _segment(repo, range(200, 205), live=live, vol=VOL * 1.05)  # 连两侧各 2 分钟：9 分钟里 5 分钟
    with caplog.at_level(logging.INFO):
        for results in ([FILLED, REJECTED, IDLE], [REJECTED, IDLE], [REJECTED, IDLE]):
            for expected in results:
                assert await filler.step() is expected
                assert filler.health() == ()
            clock.advance(RETRY_MS)
    assert [b.status for b in _batches(repo)] == ["rejected", "done"]
    rejected = _logged(caplog, "trade_fill_rejected")
    assert [(item["live_ok"], item["volume_dev_pct"]) for item in rejected] == [
        (True, 4.761905)
    ] * 3
    assert _logged(caplog, "trade_fill_health_changed") == []


# ------------------------------------------------------------ 与实时桶对不上
async def test_disagreeing_with_the_live_buckets_is_reported_until_it_is_settled(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """取数或解析可能有错：一直报到弄清为止，中途不闪回正常，「最近一次正常」停在出问题之前。"""
    assert await filler.step() is IDLE
    clock.advance(MINUTE_MS)
    _segment(repo, range(60, 63))
    _distort(tape, range(56, 68))
    with caplog.at_level(logging.INFO):
        assert await _steps(filler, 2) == [REJECTED, IDLE]
        first = _only(filler.health())
        assert first.last_ok_ms == NOW
        assert "实时成交流" in (first.error or "")
        clock.advance(RETRY_MS)
        assert await _steps(filler, 2) == [REJECTED, IDLE]
        assert _only(filler.health()) == first
        tape.size_of = _size
        clock.advance(RETRY_MS)
        assert await filler.step() is FILLED
    assert filler.health() == ()
    assert [item["live_ok"] for item in _logged(caplog, "trade_fill_rejected")] == [False, False]
    down, up = _logged(caplog, "trade_fill_health_changed")
    assert (down["ok"], down["step"], down["last_ok_ms"]) == (False, "REJECTED", NOW)
    assert down["live_mismatches"] == [(_ago(62), _ago(59))]
    assert (up["ok"], up["step"], up["live_mismatches"]) == (True, "FILLED", [])


async def test_batches_without_live_neighbours_do_not_settle_a_live_mismatch(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """别的段附近没有实时桶可比，写成与否都说明不了买卖方向对不对：照旧报，时刻也不往前推。"""
    assert await filler.step() is IDLE
    clock.advance(MINUTE_MS)
    _segment(repo, range(60, 63))
    _segment(repo, range(200, 203), live=False, vol=VOL * 1.05)
    _segment(repo, range(300, 303), live=False)
    _distort(tape, range(56, 68))
    assert await _steps(filler, 4) == [REJECTED, REJECTED, FILLED, IDLE]
    assert _only(filler.health()).last_ok_ms == NOW


async def test_a_segment_that_never_agrees_does_not_flap_once_the_source_is_proven(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """后来有一批与实时桶对上了：数据源是好的，只是那一段自己有问题，到点重试再被拒也不重报。"""
    _segment(repo, range(400, 403))
    _segment(repo, range(500, 505), vol=VOL * 1.05)
    _segment(repo, range(600, 603))
    _distort(tape, range(396, 408))
    assert await filler.step() is REJECTED
    assert not _only(filler.health()).ok
    with caplog.at_level(logging.INFO):
        assert await filler.step() is REJECTED  # 只与 K 线对不上，与实时桶是一致的
        assert filler.health() == ()
        assert await _steps(filler, 2) == [FILLED, IDLE]
        clock.advance(RETRY_MS)
        for expected in (REJECTED, REJECTED, IDLE):
            assert await filler.step() is expected
            assert filler.health() == ()
    down, up = _logged(caplog, "trade_fill_health_changed")
    assert (down["ok"], down["isolated"]) == (False, [])
    assert (up["ok"], up["isolated"]) == (True, [(_ago(402), _ago(399))])
    assert [(i["live_ok"], i["reported"]) for i in _logged(caplog, "trade_fill_rejected")] == [
        (False, 1), (True, 0), (False, 0), (True, 0),
    ]  # fmt: skip
    # 换了别的段也对不上：是新的问题，照样报
    _segment(repo, range(60, 63))
    _distort(tape, range(56, 68), range(396, 408))
    assert await filler.step() is REJECTED
    assert "1 段" in (_only(filler.health()).error or "")


async def test_a_retry_that_only_disagrees_with_the_bars_ends_the_report(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """同一段重试时与实时桶对上了，只剩 K 线偏：按新结论算，不再报。"""
    _segment(repo, range(60, 65), vol=VOL * 1.05)
    _distort(tape, range(56, 70))
    assert await filler.step() is REJECTED
    assert not _only(filler.health()).ok
    tape.size_of = _size
    clock.advance(RETRY_MS)
    assert await filler.step() is REJECTED
    assert filler.health() == ()


async def test_the_report_ends_once_nothing_is_missing(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    _segment(repo, range(60, 63))
    _distort(tape, range(56, 68))
    assert await filler.step() is REJECTED
    assert not _only(filler.health()).ok
    repo.upsert_trade_buckets(_live(range(60, 63)))
    assert await filler.step() is IDLE
    assert filler.health() == ()


async def test_the_report_ends_when_the_segment_leaves_the_range(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """那一段滑出回补天数：范围里还有只与 K 线对不上的段，也不妨碍恢复。"""
    _segment(repo, range(60, 63), live=False, vol=VOL * 1.05)
    _segment(repo, range(1400, 1403))
    _distort(tape, range(1396, 1408))
    assert await _steps(filler, 3) == [REJECTED, REJECTED, IDLE]
    assert not _only(filler.health()).ok
    clock.advance(HOUR_MS)
    assert await filler.step() is IDLE
    assert filler.health() == ()


async def test_one_of_two_segments_leaving_keeps_the_report(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    _segment(repo, range(60, 63))
    _segment(repo, range(1400, 1403))
    _distort(tape, range(56, 68), range(1396, 1408))
    assert await _steps(filler, 2) == [REJECTED, REJECTED]
    assert "2 段" in (_only(filler.health()).error or "")
    clock.advance(HOUR_MS)
    assert await filler.step() is IDLE
    assert "1 段" in (_only(filler.health()).error or "")


async def _isolate(filler: TradeFiller, repo: MarketRepo, tape: FakeTape) -> None:
    """60–62 分钟前那一段与实时桶对不上，随后另一段对上了：它不再报。"""
    _segment(repo, range(60, 63))
    _segment(repo, range(400, 403))
    _distort(tape, range(56, 68))
    assert await filler.step() is REJECTED
    assert not _only(filler.health()).ok
    assert await _steps(filler, 2) == [FILLED, IDLE]
    assert filler.health() == ()


async def test_a_retry_that_takes_in_a_settled_segment_keeps_the_new_report(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """新的一段紧挨着已经不再报的那一段：照常报；两段并成一批重试再被拒，仍然报。"""
    await _isolate(filler, repo, tape)
    clock.advance(MINUTE_MS)
    repo.upsert_trade_buckets([replace(b, complete=False) for b in _live(range(58, 60))])
    assert await _steps(filler, 2) == [REJECTED, IDLE]
    down = _only(filler.health())
    assert "1 段共 2 分钟" in (down.error or "")
    clock.advance(RETRY_MS)
    assert await _steps(filler, 2) == [REJECTED, IDLE]
    again = _only(filler.health())
    assert "1 段共 5 分钟" in (again.error or "")
    assert again.last_ok_ms == down.last_ok_ms == NOW
    assert [b.end_ms - b.start_ms for b in _batches(repo) if b.status == "rejected"] == [
        5 * MINUTE_MS,
        2 * MINUTE_MS,
    ]


async def test_two_settled_segments_retried_together_stay_quiet(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """两段先后都弄清了只是自身有问题，到点并成一批重试：里面没有新的分钟，不重报。"""
    await _isolate(filler, repo, tape)
    repo.upsert_trade_buckets([replace(b, complete=False) for b in _live(range(63, 65))])
    _segment(repo, range(500, 503))
    _distort(tape, range(56, 70))
    assert await filler.step() is REJECTED
    assert not _only(filler.health()).ok
    assert await _steps(filler, 2) == [FILLED, IDLE]
    clock.advance(RETRY_MS)
    assert await _steps(filler, 2) == [REJECTED, IDLE]
    assert Window(_ago(64), _ago(59)) in [Window(b.start_ms, b.end_ms) for b in _batches(repo)]
    assert filler.health() == ()


async def test_agreeing_with_evenly_split_minutes_proves_nothing(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """买卖方向整个弄反：碰上两侧几乎相等的一段照样比得过，不能因此认定数据源是好的。"""
    assert await filler.step() is IDLE
    clock.advance(MINUTE_MS)
    _segment(repo, range(60, 63))
    _segment(repo, range(200, 203), buy=5.01)
    even = _ids(tape, range(196, 208))
    tape.size_of = lambda i: SIZE if i in even else _size(i + 1)
    assert await _steps(filler, 3) == [REJECTED, FILLED, IDLE]
    assert _only(filler.health()).last_ok_ms == NOW
    clock.advance(RETRY_MS)
    assert await _steps(filler, 2) == [REJECTED, IDLE]
    assert _only(filler.health()).last_ok_ms == NOW


async def test_a_settled_segment_that_breaks_again_after_being_filled_is_reported(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """不再报的那一段补上之后就了结了；同一处再缺、再对不上，是新的问题。"""
    await _isolate(filler, repo, tape)
    repo.upsert_trade_buckets(_live(range(60, 63)))
    assert await filler.step() is IDLE
    repo.upsert_trade_buckets([replace(b, complete=False) for b in _live(range(60, 63))])
    clock.advance(RETRY_MS)
    assert await filler.step() is REJECTED
    assert "1 段共 3 分钟" in (_only(filler.health()).error or "")


async def test_a_partly_filled_segment_is_still_reported(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    """开头那分钟补上了、其余还缺：接着报，直到一分钟都不缺。"""
    _segment(repo, range(60, 63))
    _distort(tape, range(56, 68))
    assert await _steps(filler, 2) == [REJECTED, IDLE]
    repo.upsert_trade_buckets(_live(range(62, 63)))
    assert await filler.step() is IDLE
    assert "1 段共 2 分钟" in (_only(filler.health()).error or "")
    repo.upsert_trade_buckets(_live(range(60, 62)))
    assert await filler.step() is IDLE
    assert filler.health() == ()


# ------------------------------------------------------------ 请求失败
async def test_repeated_failures_are_reported_after_a_bar_rejection(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """拒收不进健康，不等于请求失败也不报；中断从最后一次走通算起，坏与好各记一条日志。"""
    _segment(repo, range(60, 63), live=False, vol=VOL * 1.05)
    _segment(repo, range(200, 203))
    assert await filler.step() is REJECTED
    clock.advance(MINUTE_MS)
    with caplog.at_level(logging.INFO):
        await _fail(filler, tape, POLICY.alarm_failures - 1)
        assert filler.health() == ()
        assert _logged(caplog, "trade_fill_health_changed") == []
        await _fail(filler, tape, 1)
        down = _only(filler.health())
        assert down.last_ok_ms == NOW
        assert "连续失败 3 次" in (down.error or "")
        await _fail(filler, tape, 1)
        assert await filler.step() is FILLED
    assert filler.health() == ()
    changes = _logged(caplog, "trade_fill_health_changed")
    assert [(item["ok"], item["step"]) for item in changes] == [(False, "FAILED"), (True, "FILLED")]
    assert changes[0]["problem"] == down.error


async def test_a_rejection_between_failures_restarts_the_count(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """拒收说明那一段的成交取全了，请求是通的：失败次数从头数，之后再连着失败仍照常报。"""
    _segment(repo, range(60, 63), live=False, vol=VOL * 1.05)
    _segment(repo, range(200, 203))
    await _fail(filler, tape, 2)
    clock.advance(MINUTE_MS)
    assert await filler.step() is REJECTED
    clock.advance(MINUTE_MS)
    await _fail(filler, tape, 2)
    assert filler.health() == ()
    await _fail(filler, tape, 1)
    assert _only(filler.health()).last_ok_ms == NOW + MINUTE_MS


async def test_failing_while_a_live_mismatch_is_open(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """两样同时有：先说请求失败；请求通了，没弄清的那一段接着报。"""
    assert await filler.step() is IDLE
    clock.advance(MINUTE_MS)
    _segment(repo, range(60, 63))
    _distort(tape, range(56, 68))
    assert await filler.step() is REJECTED
    clock.advance(RETRY_MS)
    await _fail(filler, tape, 2)
    assert "实时成交流" in (_only(filler.health()).error or "")
    await _fail(filler, tape, 1)
    assert "连续失败" in (_only(filler.health()).error or "")
    assert await filler.step() is REJECTED
    again = _only(filler.health())
    assert "实时成交流" in (again.error or "")
    assert again.last_ok_ms == NOW


async def test_idle_hours_do_not_count_as_an_outage(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """补完之后没有要取的：闲着的几小时不算中断，头一次连续失败从最近一次查看算起。"""
    _segment(repo, range(60, 63))
    assert await _steps(filler, 2) == [FILLED, IDLE]
    clock.advance(RETRY_MS)
    assert await filler.step() is IDLE
    clock.advance(MINUTE_MS)
    _segment(repo, range(100, 103))
    await _fail(filler, tape, POLICY.alarm_failures)
    assert _only(filler.health()).last_ok_ms == NOW + RETRY_MS


async def test_a_stretch_set_aside_is_not_a_success(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    """成交编号缺了一截，那一段没取全：不算一次正常。"""
    _segment(repo, range(60, 63))
    _segment(repo, range(200, 203))
    tape.missing = frozenset({tape.id_at(_ago(61))})
    assert await filler.step() is StepResult.SKIPPED
    await _fail(filler, tape, POLICY.alarm_failures)
    assert _only(filler.health()).last_ok_ms is None
