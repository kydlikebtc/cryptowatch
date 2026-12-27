"""常驻服务自己给空着的同期基准补算：补哪些、几次停手、失败怎么办、随服务起停。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from contract import Exchange, SqueezeRules
from squeeze import __main__ as cli
from squeeze import autofill as mod
from squeeze.autofill import MAX_TRIES, RETRY_S, AutoFiller, running_alongside
from squeeze.config import load_settings
from squeeze.domain import Kline, MarketRow
from squeeze.storage import (
    Benchmark,
    OutcomeValues,
    RoundPrices,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    StorageError,
    create_db_engine,
)
from squeeze.testing import FakeCollector, inst_id_for, make_market, make_scenario

M15 = 900_000
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
T = 1_800_000_000_000 // DAY_MS * DAY_MS
NOW = T + DAY_MS
INTERVAL_S = 21_600.0
MAX_AGE_MS = 10 * DAY_MS
MEMBERS = tuple(inst_id_for("binance", f"M{i}") for i in range(12))


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'a.db'}"))
    yield repo
    repo.close()


def _gap(repo: SqueezeRepo, exchange: Exchange = "binance", *, at_ms: int = T) -> None:
    """一条信号的 4h 窗口已回填、基准空着。"""
    run_id = repo.save_run(RunRecord(at_ms, at_ms, "v0.3", 1, 1, 1, 1, ()))
    inst_id = inst_id_for(exchange, "M0")
    draft = SignalDraft(exchange, "M0", inst_id, "STEALTH", 50, 1.0, at_ms, "{}")
    (signal_id,) = repo.insert_signals(run_id, [draft])
    repo.save_outcome(signal_id, 4, OutcomeValues(1.0, 2.0, -1.0, at_ms, Benchmark()))


def _keep(repo: SqueezeRepo, at_ms: int = T, *, members: Sequence[str] = MEMBERS) -> None:
    prices = {**dict.fromkeys(members, 1.0), "BTCUSDT": 100.0}
    repo.archive.save_prices(RoundPrices("binance", at_ms, prices, tuple(members)))


class _Exchange(FakeCollector):
    """记下关没关。"""

    closed = 0

    async def aclose(self) -> None:
        self.closed += 1


def _exchange(name: Exchange = "binance", *, bars: bool = True, **extra: Any) -> _Exchange:
    btc = "BTCUSDT" if name == "binance" else "BTC-USDT-SWAP"
    ids = [btc, *(inst_id_for(name, f"M{i}") for i in range(12))]
    day = tuple(Kline(T + i * M15, 1.0, 1.0, 1.0, 1.0, 1e6) for i in range(-100, 96))
    return _Exchange(
        name=name,
        universe=(
            MarketRow(name, "BTC", btc, 1.0, 0.0, 1.0),
            *(make_market(name, f"M{i}") for i in range(12)),
        ),
        klines=dict.fromkeys(ids, day) if bars else {},
        **extra,
    )


class _Built:
    """假的采集器工厂：每次补算新建一套，记下建过几次。"""

    def __init__(self, *exchanges: _Exchange) -> None:
        self.exchanges = exchanges or (_exchange(),)
        self.times = 0

    def __call__(self) -> tuple[_Exchange, ...]:
        self.times += 1
        return self.exchanges


async def _no_wait(_seconds: float) -> None:
    return None


def _filler(
    repo: SqueezeRepo, rules: SqueezeRules, build: _Built, *, now_ms: int = NOW, **extra: Any
) -> AutoFiller:
    options = {
        "max_age_ms": MAX_AGE_MS,
        "interval_s": INTERVAL_S,
        "first_delay_s": 1.0,
        "sleep": _no_wait,
        **extra,
    }
    return AutoFiller(repo, rules.prefilter, FixedClock(now_ms), build=build, **options)


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [
        {**vars(r)["ctx"], "level": r.levelname} for r in caplog.records if r.getMessage() == name
    ]


# ---------------------------------------------------------------- 一次补算


async def test_empty_benchmarks_are_filled(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _gap(repo)
    _keep(repo)
    build = _Built()
    assert await _filler(repo, rules, build).fill_once() is True
    assert repo.archive.benchmark_gaps() == ()
    assert (build.times, build.exchanges[0].closed) == (1, 1)
    (started,) = _events(caplog, "autofill_started")
    assert (started["gaps"], started["exchanges"]) == (1, ["binance"])


async def test_nothing_to_fill_means_no_requests(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    build = _Built()
    assert await _filler(repo, rules, build).fill_once() is True
    assert build.times == 0


async def test_old_signals_are_left_to_the_command(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """太久以前的只能近似重建名单，要不要补由人定；恰好在界限上的还补。"""
    _gap(repo)
    build = _Built()
    assert await _filler(repo, rules, build, now_ms=T + MAX_AGE_MS + 1).fill_once() is True
    assert build.times == 0
    await _filler(repo, rules, build, now_ms=T + MAX_AGE_MS).fill_once()
    assert build.times == 1


async def test_windows_that_can_never_be_filled_cost_nothing(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """触发时同所不足 10 个的，等权收益本来就不给；BTC 已经有了，没有可补的。"""
    run_id = repo.save_run(RunRecord(T, T, "v0.3", 1, 1, 1, 1, ()))
    draft = SignalDraft("binance", "M0", "M0USDT", "STEALTH", 50, 1.0, T, "{}")
    (signal_id,) = repo.insert_signals(run_id, [draft])
    known = Benchmark(btc_ret_pct=1.0)
    repo.save_outcome(signal_id, 4, OutcomeValues(1.0, 2.0, -1.0, T, known))
    _keep(repo, members=MEMBERS[:3])
    build = _Built()
    assert await _filler(repo, rules, build).fill_once() is True
    assert build.times == 0


async def test_only_the_windows_in_reach_are_asked_for(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """太老的与补得上的混在一起时，只为补得上的那一个取数。"""
    _gap(repo, at_ms=T - MAX_AGE_MS)
    _gap(repo)
    _keep(repo)
    build = _Built()
    await _filler(repo, rules, build).fill_once()
    asked = [arg for name, arg in build.exchanges[0].calls if name == "fetch_klines_15m"]
    assert {span[1] for span in asked} == {T}  # type: ignore[index]
    assert [g.triggered_ms for g in repo.archive.benchmark_gaps()] == [T - MAX_AGE_MS]


async def test_it_stops_trying_what_never_comes(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """取数正常、K 线里就是没有这一段：试满次数停手，说一次。"""
    caplog.set_level(logging.INFO)
    _gap(repo)
    _keep(repo)
    build = _Built(_exchange(bars=False))
    filler = _filler(repo, rules, build)
    for _ in range(MAX_TRIES + 2):
        assert await filler.fill_once() is True
    assert build.times == MAX_TRIES
    (gave_up,) = _events(caplog, "autofill_gave_up")
    assert (gave_up["count"], gave_up["tries"]) == (1, MAX_TRIES)
    assert "make squeeze-benchfill" in gave_up["hint"]


async def test_an_unreachable_exchange_does_not_use_up_tries(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _gap(repo)
    _keep(repo)
    down = _exchange(fail=frozenset({"fetch_universe"}))
    build = _Built(down)
    filler = _filler(repo, rules, build)
    for _ in range(MAX_TRIES + 2):
        assert await filler.fill_once() is False
    down.fail = frozenset()
    assert await filler.fill_once() is True
    assert repo.archive.benchmark_gaps() == ()


async def test_a_broken_snapshot_is_treated_as_missing(
    repo: SqueezeRepo, rules: SqueezeRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """留存损坏时按没有留存处理：名单从 K 线重建，照样补上。"""
    _gap(repo)

    def broken(*_: object) -> None:
        raise ValueError("留存内容损坏")

    monkeypatch.setattr(repo.archive, "prices_near", broken)
    await _filler(repo, rules, _Built()).fill_once()
    assert repo.archive.benchmark_gaps() == ()


# ---------------------------------------------------------------- 循环


class _Naps:
    """记下每次等多久；够 `limit` 次就结束循环。"""

    def __init__(self, limit: int) -> None:
        self.taken: list[float] = []
        self._limit = limit

    async def __call__(self, seconds: float) -> None:
        self.taken.append(seconds)
        if len(self.taken) >= self._limit:
            raise asyncio.CancelledError


async def _loop(filler: AutoFiller) -> None:
    with pytest.raises(asyncio.CancelledError):
        await filler.run()


async def test_the_loop_waits_a_whole_interval_after_success(
    repo: SqueezeRepo, rules: SqueezeRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "POLL_S", INTERVAL_S)
    naps = _Naps(3)
    await _loop(_filler(repo, rules, _Built(), sleep=naps))
    assert naps.taken == [1.0, INTERVAL_S, INTERVAL_S]


@pytest.mark.parametrize(("interval_s", "retry_s"), [(INTERVAL_S, RETRY_S), (60.0, 60.0)])
async def test_failures_are_retried_sooner_and_never_end_the_loop(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    interval_s: float,
    retry_s: float,
) -> None:
    monkeypatch.setattr(mod, "POLL_S", INTERVAL_S)
    _gap(repo)
    naps = _Naps(3)

    def build() -> tuple[_Exchange, ...]:
        raise StorageError("磁盘满了")

    filler = _filler(repo, rules, build, sleep=naps, interval_s=interval_s)  # type: ignore[arg-type]
    await _loop(filler)
    assert naps.taken == [1.0, retry_s, retry_s]
    assert [e["level"] for e in _events(caplog, "autofill_failed")] == ["ERROR", "ERROR"]


class _WallClock:
    """等待时跟着走的时钟；第 `asleep_at` 次等待时电脑睡了 `slept_s` 秒（负数 = 时钟往回拨）。"""

    def __init__(self, asleep_at: int, slept_s: float) -> None:
        self.now = NOW
        self.naps: list[float] = []
        self._asleep = (asleep_at, slept_s)

    def now_ms(self) -> int:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        extra = self._asleep[1] if len(self.naps) == self._asleep[0] else 0.0
        self.now += int((seconds + extra) * 1000)


@pytest.mark.parametrize(
    ("slept_s", "awake_s"),
    [(0.0, 3600.0), (1800.0, 1800.0), (30_000.0, 300.0), (-7200.0, 3600.0)],
    ids=["awake", "short_sleep", "slept_past_it", "clock_set_back"],
)
async def test_time_asleep_counts(
    repo: SqueezeRepo, rules: SqueezeRules, slept_s: float, awake_s: float
) -> None:
    """间隔按墙上时钟算：睡过头的醒来几分钟内就看；时钟被往回拨也不会多等。"""
    clock = _WallClock(asleep_at=2, slept_s=slept_s)
    looks: list[float] = []

    class _Counting(AutoFiller):
        async def fill_once(self) -> bool:
            looks.append(sum(clock.naps))
            if len(looks) == 2:
                raise asyncio.CancelledError
            return True

    filler = _Counting(
        repo, rules.prefilter, clock, build=_Built(), sleep=clock.sleep,
        max_age_ms=MAX_AGE_MS, interval_s=3600.0, first_delay_s=60.0,
    )  # fmt: skip
    await _loop(filler)
    assert looks == [60.0, 60.0 + awake_s]


async def test_collectors_are_closed_when_stopped_midway(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _gap(repo)
    asked = asyncio.Event()

    class _Hanging(_Exchange):
        async def fetch_universe(self) -> list[MarketRow]:
            asked.set()
            await asyncio.Event().wait()
            return []

    hanging = _Hanging(name="binance")
    running = asyncio.create_task(_filler(repo, rules, _Built(hanging)).run())
    await asyncio.wait_for(asked.wait(), timeout=5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert hanging.closed == 1


# ---------------------------------------------------------------- 随服务起停


async def test_it_runs_alongside_and_ends_with_the_service() -> None:
    state: list[str] = []

    class _Job:
        async def run(self) -> None:
            state.append("started")
            try:
                await asyncio.Event().wait()
            finally:
                state.append("ended")

    async with running_alongside(_Job()):
        await asyncio.sleep(0)
        assert state == ["started"]
    assert state == ["started", "ended"]


async def test_a_job_that_ignores_the_stop_does_not_hold_it_up(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(mod, "STOP_GRACE_S", 0.01)
    release = asyncio.Event()

    class _Stubborn:
        async def run(self) -> None:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

    async with running_alongside(_Stubborn()):
        await asyncio.sleep(0)
    assert len(_events(caplog, "autofill_abandoned")) == 1
    release.set()


async def test_switched_off_means_no_task() -> None:
    before = asyncio.all_tasks()
    async with running_alongside(None):
        assert asyncio.all_tasks() == before


# ---------------------------------------------------------------- 接在 `python -m squeeze run` 里


@pytest.mark.parametrize(
    ("interval_s", "give_up_h", "age_days"),
    [(21_600, 48, 1), (0, 48, 1), (21_600, 168, 11)],
    ids=["on", "off", "prices_kept_longer"],
)
async def test_the_service_fills_while_it_scans(
    repo: SqueezeRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    respx_mock: respx.MockRouter,
    interval_s: int,
    give_up_h: int,
    age_days: int,
) -> None:
    """常驻服务起来后在扫描之外自己补上；间隔设 0 就一直空着。

    回填期限放宽后，每轮价格留得更久，也就能补更早的信号。
    """
    now_ms = T + age_days * DAY_MS
    monkeypatch.setenv("SQUEEZE_BACKFILL_GIVE_UP_H", str(give_up_h))
    monkeypatch.setenv("RELAY_INGEST_SECRET", "autofill-test-secret")
    monkeypatch.setenv("RELAY_INGEST_URL", "http://relay.test")
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{tmp_path / 'a.db'}")
    monkeypatch.setenv("SQUEEZE_BENCHFILL_INTERVAL_S", str(interval_s))
    monkeypatch.chdir(tmp_path)
    respx_mock.route(host="relay.test").mock(return_value=httpx.Response(204))
    _gap(repo)
    _keep(repo)
    build = _Built()
    monkeypatch.setattr(mod, "FIRST_DELAY_S", 0.0)
    monkeypatch.setattr(mod, "build_gentle_collectors", build)
    scans = make_scenario(now_ms)
    monkeypatch.setattr(cli, "build_collectors", lambda clock: scans)
    stop = asyncio.Event()

    serving = cli.serve(load_settings(), forever=True, clock=FixedClock(now_ms), stop=stop)
    task = asyncio.create_task(serving)
    for _ in range(500):  # 补上就停；关掉时没有可等的，看上一小会儿
        await asyncio.sleep(0.01)
        if not repo.archive.benchmark_gaps() or (interval_s == 0 and scans[0].calls):
            break
    stop.set()
    assert await asyncio.wait_for(task, timeout=10) == cli.EXIT_OK
    assert build.times == (1 if interval_s else 0)
    assert len(repo.archive.benchmark_gaps()) == (0 if interval_s else 1)
