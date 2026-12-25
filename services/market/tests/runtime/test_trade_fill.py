"""成交回补任务：补缺、比对拒收、限流退避、中断续跑、不覆盖实时桶。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Iterator
from typing import Any

import pytest
from sqlalchemy import text

from market.config import Settings
from market.domain import Bar1m, MarketKind, TradeBucket
from market.runtime.bucket_audit import audit_buckets
from market.runtime.sources import Sources
from market.runtime.testing import FakeSpotVenue, ManualClock
from market.runtime.trade_fill import StepResult, TradeFiller, build_trade_filler
from market.runtime.trade_fill_plan import FillPolicy
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo
from netkit import CollectorError, HttpRequestError, RateLimitedError

from .tape_fakes import SIZE, SYMBOL, FakeTape, bar, live_bucket, minutes

EPOCH = 1_797_600_000_000 - 1_797_600_000_000 % MINUTE_MS
NOW = EPOCH + 2 * DAY_MS + 30_000
END = NOW - NOW % MINUTE_MS
POLICY = FillPolicy(days=1, page=50)


def _ago(minute: int) -> int:
    return END - minute * MINUTE_MS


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
    return FakeTape(EPOCH, clock.now_ms)


@pytest.fixture
def filler(tape: FakeTape, repo: MarketRepo, clock: ManualClock) -> TradeFiller:
    return TradeFiller(tape, repo, SYMBOL, clock, POLICY)


def _seed(repo: MarketRepo, oldest: int, newest: int, *, gaps: Iterable[int]) -> None:
    """写入 `[oldest, newest)` 分钟前的 K 线；`gaps` 之外的分钟都有完整的实时桶。"""
    span = minutes(_ago(oldest), _ago(newest))
    repo.upsert_bars_1m([bar(t) for t in span])
    missing = {_ago(m) for m in gaps}
    repo.upsert_trade_buckets([live_bucket(t) for t in span if t not in missing])


def _buckets(repo: MarketRepo) -> dict[int, tuple[float, float, int, bool]]:
    with repo._db._engine.connect() as conn:
        rows = conn.execute(
            text("SELECT open_ms, buy_base, sell_base, trades, complete FROM trade_buckets")
        )
        return {r[0]: (r[1], r[2], r[3], bool(r[4])) for r in rows}


def _gaps(repo: MarketRepo) -> tuple[int, ...]:
    return repo.flow_gap_minutes("coinbase", "spot", SYMBOL, _ago(5000), END)


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records if r.getMessage() == event]  # type: ignore[attr-defined]


async def test_a_gap_is_filled_with_complete_buckets(
    filler: TradeFiller, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    assert _gaps(repo) == ()
    assert _buckets(repo)[_ago(60)] == (2 * SIZE, 2 * SIZE, 4, True)
    [batch] = repo.fill_batches("coinbase", "spot", SYMBOL, 0, END)
    assert (batch.status, batch.written, batch.trades) == ("done", 7, 28)
    assert (batch.overlap_minutes, batch.overlap_dev_pct, batch.volume_dev_pct) == (4, 0.0, 0.0)
    [done] = _logged(caplog, "trade_fill_done")
    assert (done["written"], done["gap_minutes_left"]) == (7, 0)
    assert done["requests"] > 0
    assert await filler.step() is StepResult.IDLE


async def test_incomplete_buckets_are_replaced_and_complete_ones_are_untouched(
    filler: TradeFiller, repo: MarketRepo
) -> None:
    _seed(repo, 120, 5, gaps=range(0))
    odd = live_bucket(_ago(61), buy=5.02, sell=4.98)  # 比成交接口差一点点的实时桶
    repo.upsert_trade_buckets(
        [live_bucket(_ago(60), buy=1.0, sell=0.5, complete=False, trades=1), odd]
    )
    assert await filler.step() is StepResult.FILLED
    assert _buckets(repo)[_ago(60)] == (2 * SIZE, 2 * SIZE, 4, True)
    assert _buckets(repo)[_ago(61)] == (5.02, 4.98, 4, True)


async def test_recent_gaps_go_before_old_ones(
    filler: TradeFiller, repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, 1000, 5, gaps=range(700, 760))
    assert await filler.step() is StepResult.FILLED
    assert _ago(700) not in _gaps(repo)
    # 老的还没补完又断了一次：下一批先补新的
    clock.advance(20 * MINUTE_MS)
    fresh = END + 5 * MINUTE_MS
    repo.upsert_bars_1m([bar(t) for t in minutes(END, END + 15 * MINUTE_MS)])
    repo.upsert_trade_buckets(
        [live_bucket(t) for t in minutes(END, END + 15 * MINUTE_MS) if t != fresh]
    )
    assert await filler.step() is StepResult.FILLED
    left = repo.flow_gap_minutes("coinbase", "spot", SYMBOL, _ago(5000), END + 15 * MINUTE_MS)
    assert fresh not in left
    assert _ago(759) in left


async def test_the_last_minutes_are_left_to_the_live_stream(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    repo.upsert_bars_1m([bar(t) for t in minutes(_ago(5), END)])
    assert await filler.step() is StepResult.IDLE
    assert tape.calls == []


async def test_gaps_before_the_configured_days_are_ignored(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    repo.upsert_bars_1m([bar(_ago(1441))])
    assert await filler.step() is StepResult.IDLE
    repo.upsert_bars_1m([bar(_ago(1440))])
    assert await filler.step() is StepResult.FILLED


async def test_a_batch_that_disagrees_with_the_live_buckets_is_refused_whole(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    _seed(repo, 120, 5, gaps=range(60, 67))
    near = range(tape.id_at(_ago(68)), tape.id_at(_ago(66)))
    tape.size_of = lambda i: SIZE * 1.2 if i in near else SIZE
    before = _buckets(repo)
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.REJECTED
    assert _buckets(repo) == before
    [batch] = repo.fill_batches("coinbase", "spot", SYMBOL, 0, END)
    assert (batch.status, batch.written) == ("rejected", 0)
    assert batch.overlap_dev_pct is not None
    assert batch.overlap_dev_pct > 1.0
    assert _logged(caplog, "trade_fill_rejected")[0]["overlap_dev_pct"] == batch.overlap_dev_pct
    assert [h.ok for h in filler.health()] == [False]
    # 歇息期内不再碰；到点重试，数据对上了就写入并恢复健康
    assert await filler.step() is StepResult.IDLE
    tape.size_of = lambda _: SIZE
    clock.advance(round(POLICY.retry_h * HOUR_MS))
    assert await filler.step() is StepResult.FILLED
    assert filler.health() == ()


async def test_a_batch_that_disagrees_with_the_bars_is_refused(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    repo.upsert_bars_1m([bar(t) for t in minutes(_ago(100), _ago(90))])
    tape.size_of = lambda _: SIZE * 1.02
    assert await filler.step() is StepResult.REJECTED
    assert _buckets(repo) == {}


async def test_one_odd_bar_does_not_cost_the_whole_batch(
    filler: TradeFiller, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """交易所有一根 K 线少了大半：成交编号连续，整段照样写入，那一分钟记在日志里。"""
    _seed(repo, 120, 5, gaps=range(60, 80))
    odd = _ago(70)
    repo.upsert_bars_1m([bar(odd, vol=SIZE)])
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    [done] = _logged(caplog, "trade_fill_done")
    assert (done["written"], done["bars_compared"], done["odd_minutes"]) == (20, 24, [odd])
    assert _buckets(repo)[odd] == (2 * SIZE, 2 * SIZE, 4, True)
    assert _gaps(repo) == ()
    [batch] = repo.fill_batches("coinbase", "spot", SYMBOL, _ago(120), _ago(5))
    assert (batch.status, batch.written) == ("done", 20)
    assert batch.volume_dev_pct > 1  # 合计偏差留在记录里
    assert filler.health() == ()


async def test_a_live_minute_the_bar_overstates_is_filled_back(
    filler: TradeFiller, repo: MarketRepo
) -> None:
    """实时收到的其实是全的，被偏大的 K 线误判成漏：重取的成交与它一样，写回完整，不再来回拒收。"""
    _seed(repo, 120, 5, gaps=())
    odd = _ago(60)
    repo.upsert_bars_1m([bar(odd, vol=4 * SIZE * 1.05)])
    assert len(audit_buckets(repo, "coinbase", "spot", SYMBOL, _ago(120), _ago(5))) == 1
    assert _gaps(repo) == (odd,)
    assert await filler.step() is StepResult.FILLED
    assert _buckets(repo)[odd] == (2 * SIZE, 2 * SIZE, 4, True)
    assert audit_buckets(repo, "coinbase", "spot", SYMBOL, _ago(120), _ago(5)) == ()
    assert await filler.step() is StepResult.IDLE


async def test_two_overstated_bars_minutes_apart_settle_after_one_refill(
    filler: TradeFiller, repo: MarketRepo, clock: ManualClock
) -> None:
    """两根偏大的 K 线隔着几分钟：各补一次就了结，不会每小时改标、每 6 小时重补地来回翻。"""
    _seed(repo, 120, 5, gaps=())
    odd = (_ago(63), _ago(60))
    repo.upsert_bars_1m([bar(t, vol=4 * SIZE * 1.05) for t in odd])
    assert len(audit_buckets(repo, "coinbase", "spot", SYMBOL, _ago(120), _ago(5))) == 2
    steps = [await filler.step() for _ in range(3)]
    assert steps == [StepResult.FILLED, StepResult.FILLED, StepResult.IDLE]
    for _ in range(round(POLICY.retry_h) + 1):
        clock.advance(HOUR_MS)
        assert audit_buckets(repo, "coinbase", "spot", SYMBOL, _ago(120), _ago(5)) == ()
        assert not set(odd) & set(_gaps(repo))


class _WithBars(FakeTape):
    """同一个采集器还能取 1m K 线（Coinbase 就是这样）。"""

    fresh_vol = 4 * SIZE
    bars_error: CollectorError | None = None

    @property
    def kline_markets(self) -> frozenset[MarketKind]:
        return frozenset({"spot"})

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        if self.bars_error is not None:
            raise self.bars_error
        return [bar(t, self.fresh_vol) for t in minutes(start_ms, end_ms)]


async def test_stale_bars_are_refreshed_before_judging_the_trades(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """断线期间存下的 K 线过半没写全：重取一次再比，不让它们把好的成交数据否掉。"""
    _seed(repo, 120, 5, gaps=range(60, 80))
    stale = [_ago(m) for m in range(77, 59, -1)]
    repo.upsert_bars_1m([bar(t, 1.0) for t in stale])
    filler = TradeFiller(_WithBars(EPOCH, clock.now_ms), repo, SYMBOL, clock, POLICY)
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    assert _logged(caplog, "trade_fill_bars_rechecked")[0]["changed"] == stale
    assert _logged(caplog, "trade_fill_done")[0]["odd_minutes"] == []
    [fixed] = repo.bars_1m("coinbase", "spot", SYMBOL, _ago(60), _ago(59))
    assert (fixed.vol_base, fixed.buy_base) == (4 * SIZE, 2 * SIZE)


async def test_a_single_stale_bar_is_corrected_too(repo: MarketRepo, clock: ManualClock) -> None:
    """只有一根旧的，合计差不到 1%，不重取也过得了：但那根旧 K 线会一直留在库里。"""
    _seed(repo, 120, 5, gaps=range(60, 80))
    repo.upsert_bars_1m([bar(_ago(70), 4 * SIZE * 0.9)])
    filler = TradeFiller(_WithBars(EPOCH, clock.now_ms), repo, SYMBOL, clock, POLICY)
    assert await filler.step() is StepResult.FILLED
    [fixed] = repo.bars_1m("coinbase", "spot", SYMBOL, _ago(70), _ago(69))
    assert fixed.vol_base == 4 * SIZE
    [batch] = repo.fill_batches("coinbase", "spot", SYMBOL, _ago(120), _ago(5))
    assert batch.volume_dev_pct == 0.0


@pytest.mark.parametrize(
    ("odd", "result"),
    [(range(70, 71), StepResult.FILLED), (range(60, 80), StepResult.FAILED)],
    ids=["已经够格写入", "要靠重取才知道"],
)
async def test_failing_to_refresh_the_bars(
    repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture,
    odd: range, result: StepResult,
) -> None:  # fmt: skip
    """重取 K 线失败：够格写入的批次照写，不白翻一遍；不够格的没法下结论，歇一会儿再试。"""
    _seed(repo, 120, 5, gaps=range(60, 80))
    repo.upsert_bars_1m([bar(_ago(m), 4 * SIZE * 1.1) for m in odd])
    tape = _WithBars(EPOCH, clock.now_ms)
    tape.bars_error = HttpRequestError("超时", path="/candles", attempts=3)
    filler = TradeFiller(tape, repo, SYMBOL, clock, POLICY)
    with caplog.at_level(logging.INFO):
        assert await filler.step() is result
    failed = _logged(caplog, "trade_fill_bars_recheck_failed")
    if result is StepResult.FAILED:
        assert failed == []
        assert _ago(70) in _gaps(repo)
        return
    assert [(item["odd_minutes"], item["error"]) for item in failed] == [
        ([_ago(70)], "HttpRequestError")
    ]
    assert _gaps(repo) == ()


async def test_refreshing_the_bars_does_not_excuse_wrong_trades(
    repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, 120, 5, gaps=(60, 61))
    tape = _WithBars(EPOCH, clock.now_ms, size_of=lambda _: SIZE * 1.05)
    filler = TradeFiller(tape, repo, SYMBOL, clock, POLICY)
    assert await filler.step() is StepResult.REJECTED
    assert _ago(60) not in _buckets(repo)


async def test_a_short_bucket_next_to_the_gap_is_not_a_yardstick_and_gets_filled_next(
    filler: TradeFiller, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """断流前最后一分钟：标着完整，量却只有 K 线的十分之一。改标不完整，下一批补齐。"""
    _seed(repo, 120, 5, gaps=range(60, 67))
    repo.upsert_trade_buckets([live_bucket(_ago(67), buy=1.0, sell=0.0, trades=1)])
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    assert _logged(caplog, "trade_fill_untrusted_live")[0]["minutes"] == [_ago(67)]
    [short] = _logged(caplog, "short_buckets_found")
    assert (short["venue"], short["minutes"], short["short_base"]) == ("coinbase", 1, 9.0)
    assert _buckets(repo)[_ago(67)] == (1.0, 0.0, 1, False)
    assert _gaps(repo) == (_ago(67),)

    assert await filler.step() is StepResult.FILLED
    assert _buckets(repo)[_ago(67)] == (2 * SIZE, 2 * SIZE, 4, True)
    assert await filler.step() is StepResult.IDLE


async def test_a_bucket_larger_than_its_bar_is_only_logged(
    filler: TradeFiller, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """交易所的 K 线自己偏小：重取成交也补不出别的数，改标了只是白补一遍。"""
    _seed(repo, 120, 5, gaps=range(60, 67))
    repo.upsert_trade_buckets([live_bucket(_ago(67), buy=9.0, sell=5.0)])
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    assert _logged(caplog, "trade_fill_untrusted_live")[0]["minutes"] == [_ago(67)]
    assert _logged(caplog, "short_buckets_found") == []
    assert _buckets(repo)[_ago(67)] == (9.0, 5.0, 4, True)


async def test_a_short_bucket_still_open_to_revision_is_not_marked(
    filler: TradeFiller, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """比对的余量会伸进最近几分钟：那里的实时桶还可能修订，先不改标。"""
    _seed(repo, 120, 1, gaps=[6])
    repo.upsert_trade_buckets([live_bucket(_ago(5), buy=1.0, sell=0.0, trades=1)])
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FILLED
    assert _logged(caplog, "trade_fill_untrusted_live")[0]["minutes"] == [_ago(5)]
    assert _buckets(repo)[_ago(5)] == (1.0, 0.0, 1, True)


async def test_a_refilled_minute_is_not_sent_back_by_the_audit(
    filler: TradeFiller, repo: MarketRepo
) -> None:
    """其中一分钟比 K 线少几个百分点：成交是逐笔取全的，偏的是那根 K 线。

    再改标的话，每次核对都会把它打回不完整，几小时后重取一遍，写回的还是同一个数。
    """
    _seed(repo, 120, 5, gaps=range(60, 80))
    odd = _ago(70)
    repo.upsert_bars_1m([bar(odd, vol=4 * SIZE * 1.04)])
    assert await filler.step() is StepResult.FILLED
    assert audit_buckets(repo, "coinbase", "spot", SYMBOL, _ago(120), _ago(5)) == ()
    assert _buckets(repo)[odd] == (2 * SIZE, 2 * SIZE, 4, True)
    assert await filler.step() is StepResult.IDLE


async def test_a_broken_stretch_is_set_aside_and_the_rest_goes_on(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    _seed(repo, 300, 5, gaps=(60, 200, 201, 202))
    tape.missing = frozenset({tape.id_at(_ago(60)) + 1})
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.SKIPPED
    assert _logged(caplog, "trade_fill_skipped")
    assert await filler.step() is StepResult.FILLED  # 接着补更早的那一段
    assert _gaps(repo) == (_ago(60),)
    assert await filler.step() is StepResult.IDLE
    clock.advance(round(POLICY.skip_h * HOUR_MS))
    tape.missing = frozenset()
    assert await filler.step() is StepResult.FILLED
    assert _ago(60) not in _gaps(repo)


async def test_request_failures_back_off_and_reset_on_success(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))
    waits: list[float] = []
    for _ in range(9):
        tape.fail_next = [HttpRequestError("超时", path="/trades", attempts=3)]
        assert await filler.step() is StepResult.FAILED
        waits.append(filler.wait_s(StepResult.FAILED))
    assert waits == [60, 120, 240, 480, 960, 1920, 3600, 3600, 3600]
    assert [h.ok for h in filler.health()] == [False]
    tape.fail_next = []
    assert await filler.step() is StepResult.FILLED
    assert filler.wait_s(StepResult.FILLED) == 0
    assert filler.health() == ()


async def test_an_outage_is_over_once_a_step_goes_through_even_with_nothing_left_to_fill(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    """失败的那几分钟后来由别处补上了：健康要恢复，下次失败的歇息也从头算。"""
    _seed(repo, 120, 5, gaps=range(60, 67))
    for _ in range(3):
        tape.fail_next = [HttpRequestError("超时", path="/trades", attempts=3)]
        assert await filler.step() is StepResult.FAILED
    assert [h.ok for h in filler.health()] == [False]
    repo.upsert_trade_buckets([live_bucket(_ago(m)) for m in range(60, 67)])
    assert await filler.step() is StepResult.IDLE
    assert filler.health() == ()
    _seed(repo, 120, 5, gaps=())
    repo.upsert_trade_buckets([live_bucket(_ago(80), complete=False)])
    tape.fail_next = [HttpRequestError("超时", path="/trades", attempts=3)]
    assert await filler.step() is StepResult.FAILED
    assert filler.wait_s(StepResult.FAILED) == 60


async def test_a_clock_stepping_back_does_not_set_a_stretch_aside_for_long(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    _seed(repo, 600, 5, gaps=range(500, 503))
    tape.missing = frozenset({tape.id_at(_ago(501))})
    assert await filler.step() is StepResult.SKIPPED
    assert await filler.step() is StepResult.IDLE
    tape.missing = frozenset()
    clock.advance(-3 * HOUR_MS)
    assert await filler.step() is StepResult.FILLED


async def test_a_rate_limit_waits_at_least_as_long_as_told(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape, caplog: pytest.LogCaptureFixture
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))
    tape.fail_next = [
        RateLimitedError("限流", path="/trades", attempts=1, status=429, retry_after_s=300.0)
    ]
    with caplog.at_level(logging.INFO):
        assert await filler.step() is StepResult.FAILED
    assert filler.wait_s(StepResult.FAILED) == 300
    assert _logged(caplog, "trade_fill_failed")[0]["error"] == "RateLimitedError"
    assert _buckets(repo).get(_ago(60)) is None


async def test_storage_errors_do_not_escape(
    tape: FakeTape, repo: MarketRepo, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))

    def broken(*_: object) -> int:
        raise StorageError("磁盘满")

    monkeypatch.setattr(repo, "commit_trade_fill", broken)
    filler = TradeFiller(tape, repo, SYMBOL, clock, POLICY)
    assert await filler.step() is StepResult.FAILED


async def test_an_interrupted_run_continues_where_it_stopped(
    repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """补到一半被取消：做完的批次留着，没做完的那批一个桶也没写，重启后只补剩下的。"""
    repo.upsert_bars_1m([bar(t) for t in minutes(_ago(100), _ago(10))])
    first = TradeFiller(tape, repo, SYMBOL, clock, POLICY)
    assert await first.step() is StepResult.FILLED
    assert len(_gaps(repo)) == 60
    running = asyncio.ensure_future(first.step())
    seen = len(tape.calls)
    tape.on_call = lambda n: running.cancel() if n == seen + 3 else None
    with pytest.raises(asyncio.CancelledError):
        await running
    assert len(_gaps(repo)) == 60

    tape.on_call = lambda _: None
    again = TradeFiller(tape, repo, SYMBOL, clock, POLICY)
    assert [await again.step() for _ in range(3)] == [
        StepResult.FILLED, StepResult.FILLED, StepResult.IDLE,
    ]  # fmt: skip
    assert _gaps(repo) == ()
    assert len(repo.fill_batches("coinbase", "spot", SYMBOL, 0, END)) == 3


async def test_a_live_bucket_that_arrives_meanwhile_wins(
    filler: TradeFiller, repo: MarketRepo, tape: FakeTape
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 62))
    late = live_bucket(_ago(60), buy=5.01, sell=4.99)
    tape.on_call = lambda n: repo.upsert_trade_buckets([late]) if n == 2 else None
    assert await filler.step() is StepResult.FILLED
    assert _buckets(repo)[_ago(60)] == (5.01, 4.99, 4, True)


async def test_the_loop_waits_until_ready_and_stops_on_request(
    tape: FakeTape, repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))
    ready, stop = False, asyncio.Event()
    filler = TradeFiller(tape, repo, SYMBOL, clock, POLICY, ready=lambda: ready, poll_s=0.001)
    loop = asyncio.ensure_future(filler.run(stop))
    await asyncio.sleep(0.02)
    assert tape.calls == []
    ready = True
    for _ in range(200):
        await asyncio.sleep(0.005)
        if not _gaps(repo):
            break
    assert _gaps(repo) == ()
    stop.set()
    await asyncio.wait_for(loop, 1)


async def test_an_unexpected_error_does_not_kill_the_loop(
    tape: FakeTape, repo: MarketRepo, clock: ManualClock
) -> None:
    _seed(repo, 120, 5, gaps=range(60, 67))
    stop = asyncio.Event()
    tape.fail_next = [RuntimeError("出乎意料")]  # type: ignore[list-item]
    policy = FillPolicy(days=1, page=50, cooldown_s=0.001, cooldown_max_s=0.001, idle_s=0.001)
    loop = asyncio.ensure_future(TradeFiller(tape, repo, SYMBOL, clock, policy).run(stop))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if not _gaps(repo):
            break
    stop.set()
    await asyncio.wait_for(loop, 1)
    assert _gaps(repo) == ()


# ------------------------------------------------------------ 装配
@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    return Settings()


def _days(settings: Settings, days: int) -> Settings:
    return settings.model_copy(update={"coinbase_backfill_days": days})


class _Coinbase(FakeSpotVenue):
    async def fetch_trades_before(
        self, symbol: str, before_id: int | None, limit: int
    ) -> tuple[Any, ...]:
        raise CollectorError("用不到")


def test_zero_days_turns_it_off(settings: Settings, repo: MarketRepo, clock: ManualClock) -> None:
    sources = Sources(rest=(_Coinbase("coinbase", clock),))
    assert build_trade_filler(_days(settings, 0), sources, repo, clock, None) is None
    assert build_trade_filler(_days(settings, 30), Sources(), repo, clock, None) is None
    assert build_trade_filler(_days(settings, 30), sources, repo, clock, None) is not None


def test_the_shorter_of_configured_days_and_retention_wins(
    settings: Settings, repo: MarketRepo, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    sources = Sources(rest=(_Coinbase("coinbase", clock),))
    with caplog.at_level(logging.INFO):
        long = build_trade_filler(_days(settings, 30), sources, repo, clock, 10 * DAY_MS)
        same = build_trade_filler(_days(settings, 10), sources, repo, clock, 10 * DAY_MS)
    assert long is not None
    assert same is not None
    assert long.policy.days == same.policy.days == 10
    [limited] = _logged(caplog, "trade_fill_days_limited")
    assert (limited["configured_days"], limited["retention_days"]) == (30, 10)


async def test_filled_minutes_are_not_pruned_right_away(
    repo: MarketRepo, tape: FakeTape, clock: ManualClock
) -> None:
    """保留期边上的分钟不补，否则清掉又补、补了又清。"""
    policy = FillPolicy(days=1, retention_ms=DAY_MS, page=50)
    repo.upsert_bars_1m([bar(t) for t in minutes(_ago(1440), _ago(1370))])
    filler = TradeFiller(tape, repo, SYMBOL, clock, policy)
    while await filler.step() is StepResult.FILLED:
        pass
    assert min(_buckets(repo)) == _ago(1380)
    repo.prune_before(NOW - DAY_MS)
    assert await filler.step() is StepResult.IDLE
    assert isinstance(repo.bars_1m("coinbase", "spot", SYMBOL, _ago(1380), _ago(1379))[0].buy_base,
                      float)  # fmt: skip


def test_bucket_type_is_what_the_live_stream_writes() -> None:
    assert live_bucket(0) == TradeBucket("coinbase", "spot", SYMBOL, 0, 5.0, 5.0, 4, True)
