"""同期基准：BTC 与同所等权；取不到留空，不写 0。"""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path

import pytest

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze.attribution import BackfillConfig, backfill
from squeeze.benchmarks import END_TOLERANCE_MS, SnapshotBenchmarks, measure_benchmark
from squeeze.domain import Kline
from squeeze.scan import run_scan
from squeeze.storage import (
    NO_BENCHMARK,
    Benchmark,
    RoundPrices,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    create_db_engine,
)
from squeeze.storage.archive import pack
from squeeze.testing import FakeCollector, make_klines, make_market, make_scenario, mark_observed

T0 = 1_800_000_000_000
HOUR_MS = 3_600_000
M15 = 900_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
PEERS = tuple(f"P{i}USDT" for i in range(10))


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'b.db'}"))
    yield repo
    repo.close()


def _flat(names: Sequence[str], price: float = 1.0) -> dict[str, float]:
    return dict.fromkeys(names, price)


# ---------------------------------------------------------------- 纯计算


def test_equal_weight_of_the_members() -> None:
    start = {**_flat(PEERS, 2.0), "BTCUSDT": 100.0, "OUTSIDE": 1.0}
    end = {**_flat(PEERS, 2.2), "P0USDT": 4.0, "BTCUSDT": 101.0, "OUTSIDE": 9.0}
    found = measure_benchmark("binance", PEERS, start, end)
    # 一个翻倍、九个涨 10%：(100 + 9×10) ÷ 10；名单之外的不算
    assert found == Benchmark(btc_ret_pct=1.0, peers_ret_pct=19.0, peers_n=10)


def test_each_exchange_has_its_own_btc() -> None:
    prices = {"BTCUSDT": 100.0, "BTC-USDT-SWAP": 100.0}
    end = {"BTCUSDT": 110.0, "BTC-USDT-SWAP": 90.0}
    assert measure_benchmark("binance", (), prices, end).btc_ret_pct == 10.0
    assert measure_benchmark("okx", (), prices, end).btc_ret_pct == -10.0


@pytest.mark.parametrize(
    ("members", "alive", "given"),
    [
        (9, 9, False),  # 成员太少
        (10, 10, True),
        (10, 9, False),  # 剩下的也不能少于 10 个
        (20, 16, True),  # 恰好八成
        (20, 15, False),  # 不到八成：没了的那些多半跌得狠
    ],
)
def test_too_few_members_give_nothing(members: int, alive: int, given: bool) -> None:
    names = [f"M{i}" for i in range(members)]
    found = measure_benchmark("okx", names, _flat(names), _flat(names[:alive], 1.1))
    assert (found.peers_ret_pct is not None) is given
    assert found.peers_n == (alive if given else None)
    assert found.btc_ret_pct is None


def test_bad_prices_are_not_used() -> None:
    names = [f"M{i}" for i in range(12)]
    start = {**_flat(names), "M0": 0.0, "BTC-USDT-SWAP": 0.0}
    end = {**_flat(names), "M1": 0.0, "BTC-USDT-SWAP": 1.0}
    assert measure_benchmark("okx", names, start, end) == Benchmark(None, 0.0, 10)


# ---------------------------------------------------------------- 用留存的价格


def _keep(
    repo: SqueezeRepo, at_ms: int, prices: Mapping[str, float], scanned: Sequence[str] = PEERS
) -> None:
    repo.archive.save_prices(RoundPrices("binance", at_ms, prices, tuple(scanned)))


def test_end_price_is_the_nearest_round(repo: SqueezeRepo) -> None:
    end = T0 + 4 * HOUR_MS
    _keep(repo, T0, {"BTCUSDT": 100.0})
    _keep(repo, end - 6 * 60_000, {"BTCUSDT": 110.0})
    _keep(repo, end + 4 * 60_000, {"BTCUSDT": 120.0})
    assert SnapshotBenchmarks(repo.archive).of("binance", T0, 4).btc_ret_pct == 20.0


@pytest.mark.parametrize(("late_ms", "given"), [(END_TOLERANCE_MS, True), (900_001, False)])
def test_no_round_close_to_the_end(repo: SqueezeRepo, late_ms: int, given: bool) -> None:
    _keep(repo, T0, {"BTCUSDT": 100.0})
    _keep(repo, T0 + 4 * HOUR_MS + late_ms, {"BTCUSDT": 110.0})
    found = SnapshotBenchmarks(repo.archive).of("binance", T0, 4)
    assert (found.btc_ret_pct is not None) is given


def test_start_must_be_the_very_round(repo: SqueezeRepo) -> None:
    """起点差一分钟就不是触发价那一次请求了。"""
    _keep(repo, T0 + 60_000, {"BTCUSDT": 100.0})
    _keep(repo, T0 + 4 * HOUR_MS, {"BTCUSDT": 110.0})
    assert SnapshotBenchmarks(repo.archive).of("binance", T0, 4) == NO_BENCHMARK


def test_members_are_fixed_at_the_trigger(repo: SqueezeRepo) -> None:
    """窗口末端才入围的（往往正是涨起来的）不算进去，否则就是用了未来的信息。"""
    late = tuple(f"L{i}USDT" for i in range(10))
    _keep(repo, T0, _flat((*PEERS, *late)), scanned=PEERS)
    end = {**_flat(PEERS, 1.01), **_flat(late, 5.0)}
    _keep(repo, T0 + 4 * HOUR_MS, end, scanned=late)
    found = SnapshotBenchmarks(repo.archive).of("binance", T0, 4)
    assert (found.peers_ret_pct, found.peers_n) == (1.0, 10)


@pytest.mark.parametrize("payload", [b"\0", pack({"prices": {}}), pack({"scanned": []})])
def test_broken_snapshot_leaves_the_benchmark_empty(
    repo: SqueezeRepo, tmp_path: Path, caplog: pytest.LogCaptureFixture, payload: bytes
) -> None:
    _keep(repo, T0, {"BTCUSDT": 100.0})
    with closing(sqlite3.connect(tmp_path / "b.db")) as raw, raw:
        raw.execute("UPDATE round_prices SET payload = ?", (payload,))
    assert SnapshotBenchmarks(repo.archive).of("binance", T0, 4) == NO_BENCHMARK
    assert "benchmark_snapshot_broken" in {r.getMessage() for r in caplog.records}


# ---------------------------------------------------------------- 随归因一起回填


async def test_backfill_records_the_benchmark(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    run_id = repo.save_run(RunRecord(T0, T0, "v0.3", 1, 1, 1, 1, ()))
    draft = SignalDraft("binance", "P0", "P0USDT", "STEALTH", 50, 1.0, T0, "{}")
    repo.insert_signals(run_id, [draft])
    _keep(repo, T0, {**_flat(PEERS), "BTCUSDT": 100.0})
    _keep(repo, T0 + 4 * HOUR_MS, {**_flat(PEERS, 1.02), "BTCUSDT": 99.0})
    klines = {"P0USDT": make_klines(T0, [1.05] * 24 * 4)}
    collector = FakeCollector(name="binance", klines=klines)
    now = T0 + 24 * HOUR_MS + M15
    await backfill(repo, {"binance": collector}, rules.signals, now_ms=now, cfg=CFG)
    (signal,) = repo.recent_signals(1)
    h4, h24 = signal.outcome(4), signal.outcome(24)
    assert h4 is not None
    assert h24 is not None
    assert h4.benchmark == Benchmark(-1.0, 2.0, 10)
    assert h24.benchmark == NO_BENCHMARK  # 那一刻没有留存：收益照填
    assert (h4.ret_pct, h24.ret_pct) == (5.0, 5.0)
    assert len(collector.calls) == 1  # 基准不多发请求


async def test_scanning_leaves_what_the_benchmark_needs(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """从扫描到归因走一整遍：第一轮出信号，四小时后那一轮给出收益与同期 BTC。"""
    mark_observed(repo, T0 - 600_000)

    async def scan(at_ms: int, btc: float, klines: Mapping[str, Sequence[Kline]]) -> None:
        binance, okx = make_scenario(at_ms)
        universe = (*binance.universe, make_market("binance", "BTC", price=btc, vol_24h_usd=1.0))
        binance = dataclasses.replace(binance, universe=universe, klines=klines)
        await run_scan([binance, okx], repo, rules, FixedClock(at_ms), CFG)

    await scan(T0, 100.0, {})
    await scan(T0 + 4 * HOUR_MS, 103.0, {})
    await scan(T0 + 4 * HOUR_MS + M15, 777.0, {"HOTUSDT": make_klines(T0, [1.1] * 17)})
    hot = next(s for s in repo.recent_signals(10) if (s.exchange, s.sym) == ("binance", "HOT"))
    h4 = hot.outcome(4)
    assert h4 is not None
    assert (h4.ret_pct, h4.benchmark) == (10.0, Benchmark(btc_ret_pct=3.0))  # 同所合约太少，留空


def test_missing_snapshot_is_logged(repo: SqueezeRepo, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    bench = SnapshotBenchmarks(repo.archive)
    assert bench.of("binance", T0, 4) == bench.of("binance", T0, 4) == NO_BENCHMARK
    (event,) = [r for r in caplog.records if r.getMessage() == "benchmark_snapshot_missing"]
    assert vars(event)["ctx"]["has_start"] is False
