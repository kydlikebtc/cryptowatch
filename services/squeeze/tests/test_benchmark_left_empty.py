"""常驻服务回填时基准空着的窗口：只数 `squeeze.benchfill` 补得上的，每轮合成一条提示。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from contract import Exchange, SqueezeRules
from netkit import ExchangeApiError
from squeeze.attribution import BackfillConfig, BackfillReport, backfill
from squeeze.benchfill import benchfill
from squeeze.domain import Kline, MarketRow
from squeeze.storage import (
    Benchmark,
    RoundPrices,
    RunRecord,
    SignalDraft,
    SqueezeRepo,
    StorageError,
    create_db_engine,
)
from squeeze.testing import FakeCollector, inst_id_for, make_market

M15 = 900_000
HOUR_MS = 3_600_000
T0 = 1_800_000_000_000
DUE_4H = T0 + 4 * HOUR_MS + M15
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
BTC: Mapping[Exchange, str] = {"binance": "BTCUSDT", "okx": "BTC-USDT-SWAP"}


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'e.db'}"))
    yield repo
    repo.close()


def _peers(count: int, exchange: Exchange = "binance") -> tuple[str, ...]:
    return tuple(inst_id_for(exchange, f"P{i}") for i in range(count))


def _signal(repo: SqueezeRepo, exchange: Exchange = "binance", at_ms: int = T0) -> None:
    run_id = repo.save_run(RunRecord(at_ms, at_ms, "v0.3", 1, 1, 1, 1, ()))
    inst_id = inst_id_for(exchange, "P0")
    repo.insert_signals(
        run_id, [SignalDraft(exchange, "P0", inst_id, "STEALTH", 50, 1.0, at_ms, "{}")]
    )


def _keep(
    repo: SqueezeRepo,
    at_ms: int,
    *,
    exchange: Exchange = "binance",
    scanned: int = 10,
    alive: int | None = None,
    btc: bool = True,
) -> None:
    """留存一轮：触发时 `scanned` 个成员，其中 `alive` 个此刻还有价格。"""
    names = _peers(scanned, exchange)
    prices = dict.fromkeys(names[: scanned if alive is None else alive], 1.0)
    if btc:
        prices[BTC[exchange]] = 100.0
    repo.archive.save_prices(RoundPrices(exchange, at_ms, prices, names))


def _collector(exchange: Exchange = "binance", *, listed: int = 12) -> FakeCollector:
    """现在还挂着 `listed` 个合约与 BTC 的交易所，触发前一天到之后三天的 K 线都齐。"""
    bars = tuple(
        Kline(T0 + i * M15, 1.0, 1.0, 1.0, 1.0, 1e6) for i in range(-24 * 4 - 4, 3 * 24 * 4)
    )
    btc = BTC[exchange]
    return FakeCollector(
        name=exchange,
        universe=(
            MarketRow(exchange, "BTC", btc, 1.0, 0.0, 1.0),
            *(make_market(exchange, f"P{i}") for i in range(listed)),
        ),
        klines=dict.fromkeys((btc, *_peers(listed, exchange)), bars),
    )


def _logged(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [
        {**vars(r)["ctx"], "level": r.levelname} for r in caplog.records if r.getMessage() == event
    ]


async def _backfill(
    repo: SqueezeRepo, rules: SqueezeRules, now_ms: int, *collectors: FakeCollector
) -> BackfillReport:
    by_name = {c.name: c for c in collectors or (_collector(),)}
    return await backfill(repo, by_name, rules.signals, now_ms=now_ms, cfg=CFG)


async def test_windows_that_ended_while_the_service_was_down_are_counted(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """五个窗口的终点没有留存、一个有：计五个，整轮只提示一次，不算作这一轮的错误。"""
    caplog.set_level(logging.INFO)
    second = T0 + 50 * 60_000  # 不在 15 分钟整点上；最晚的终点由它的 24h 窗口决定，向下取整
    _signal(repo)
    _signal(repo, at_ms=second)
    _signal(repo, "okx")
    for exchange, at_ms in (("binance", T0), ("binance", second), ("okx", T0)):
        _keep(repo, at_ms, exchange=exchange)  # type: ignore[arg-type]
    _keep(repo, T0 + 24 * HOUR_MS)
    now = second + 24 * HOUR_MS + M15  # 三条信号的 4h 与 24h 都到期；只有第一条的 24h 有终点
    report = await _backfill(repo, rules, now, _collector(), _collector("okx"))
    assert (report.filled, report.benchmarks_left_empty, report.errors) == (6, 5, ())
    (note,) = _logged(caplog, "benchmark_left_empty")
    assert note["level"] == "INFO"  # 之后会自动补，不用人管
    assert note["count"] == 5
    assert note["first_end_ms"] == T0 + 4 * HOUR_MS
    assert note["last_end_ms"] == T0 + 24 * HOUR_MS + 45 * 60_000
    assert "SQUEEZE_BENCHFILL_INTERVAL_S" in note["hint"]
    (done,) = _logged(caplog, "backfill_done")
    assert done["benchmarks_left_empty"] == 5
    assert {e["level"] for e in _logged(caplog, "benchmark_snapshot_missing")} == {"INFO"}

    # 已经写入的窗口下一轮不再处理，也就不再提示
    again = await _backfill(repo, rules, now + 600_000, _collector(), _collector("okx"))
    assert again.benchmarks_left_empty == 0
    assert len(_logged(caplog, "benchmark_left_empty")) == 1


class _InterruptedCollector(FakeCollector):
    """答复之前先报到；`error` 为 None 时一直不答复，否则抛出它。"""

    entered: asyncio.Event
    error: Exception | None = None

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        self.entered.set()
        if self.error is not None:
            raise self.error
        await asyncio.Event().wait()
        return []


@pytest.mark.parametrize("stopped", [True, False], ids=["stopped", "db_failed"])
async def test_an_interrupted_round_still_tells_what_it_left_empty(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    stopped: bool,
) -> None:
    """已写入的窗口下一轮不再处理：停服务或写库失败打断这一轮时，也要当场提示。"""
    caplog.set_level(logging.INFO)
    _signal(repo)
    _signal(repo, "okx")
    _keep(repo, T0)
    okx = _InterruptedCollector(name="okx")
    okx.entered = asyncio.Event()

    def broken_db(*_: object, **__: object) -> bool:
        raise StorageError("磁盘满了")

    if not stopped:  # okx 答复没有这个合约，而放弃标记写不进去
        okx.error = ExchangeApiError("Instrument ID doesn't exist", path="/", code="51001")
        monkeypatch.setattr(repo, "mark_given_up", broken_db)
    past_4h_deadline = DUE_4H + int(CFG.give_up_h) * HOUR_MS + 1
    running = asyncio.create_task(_backfill(repo, rules, past_4h_deadline, _collector(), okx))
    await asyncio.wait_for(okx.entered.wait(), timeout=5)
    if stopped:
        running.cancel()
    with pytest.raises(asyncio.CancelledError if stopped else StorageError):
        await running
    gaps = repo.archive.benchmark_gaps()
    assert {(g.exchange, g.window_h) for g in gaps} == {("binance", w) for w in (4, 24, 48)}
    (note,) = _logged(caplog, "benchmark_left_empty")
    assert note["count"] == len(gaps)
    assert note["last_end_ms"] == T0 + 48 * HOUR_MS


async def test_nothing_is_said_when_every_benchmark_was_found(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _signal(repo)
    _keep(repo, T0)
    _keep(repo, T0 + 4 * HOUR_MS)
    report = await _backfill(repo, rules, DUE_4H)
    assert (report.filled, report.benchmarks_left_empty) == (1, 0)
    assert _logged(caplog, "benchmark_left_empty") == []
    assert _logged(caplog, "backfill_done")[0]["benchmarks_left_empty"] == 0


async def test_windows_without_a_result_are_not_counted(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """K 线没齐、这一轮没写结果的窗口还会再试，基准到那时才算。"""
    _signal(repo)
    report = await _backfill(repo, rules, DUE_4H, FakeCollector(name="binance"))
    assert (report.skipped, report.benchmarks_left_empty) == (1, 0)
    assert _logged(caplog, "benchmark_left_empty") == []


def _break(db: Path, at_ms: int) -> None:
    with closing(sqlite3.connect(db)) as raw, raw:
        raw.execute("UPDATE round_prices SET payload = ? WHERE at_ms = ?", (b"\0", at_ms))


_PER_WINDOW = ("benchmark_snapshot_missing", "benchmark_measured")
"""每个窗口恰好记其中一条。"""
_START: Mapping[str, Any] = {"at_ms": T0}
_END: Mapping[str, Any] = {"at_ms": T0 + 4 * HOUR_MS}


@pytest.mark.parametrize(
    ("rounds", "broken", "listed", "fillable"),
    [
        pytest.param([_START], None, 12, True, id="no_end"),
        pytest.param([_END], None, 12, True, id="no_start"),
        pytest.param([], None, 12, True, id="neither_end"),
        pytest.param([_START, _END], T0, 12, True, id="broken_start"),
        pytest.param([_START, _END], T0 + 4 * HOUR_MS, 12, True, id="broken_end"),
        pytest.param([_START, {**_END, "btc": False}], None, 12, True, id="end_without_btc"),
        pytest.param([{**_START, "scanned": 9}], None, 12, True, id="few_members_but_btc"),
        pytest.param([{**_START, "btc": False}], None, 12, True, id="no_btc_but_members"),
        pytest.param([{**_START, "scanned": 0}, _END], None, 12, True, id="no_member_list"),
        pytest.param([{**_START, "scanned": 9}, _END], None, 12, False, id="too_few_members"),
        pytest.param(
            [{**_START, "scanned": 9, "btc": False}],
            None,
            12,
            False,
            id="too_few_members_and_no_btc",
        ),
        pytest.param([_START, {**_END, "alive": 7}], None, 7, False, id="members_delisted"),
    ],
)
async def test_counted_exactly_when_benchfill_can_help(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    rounds: Sequence[Mapping[str, Any]],
    broken: int | None,
    listed: int,
    fillable: bool,
) -> None:
    """计入的，补算时真能补上；设计上就不给的不计，免得提示了却补不上。逐条日志与计数一致。"""
    caplog.set_level(logging.INFO)
    _signal(repo)
    for kept in rounds:
        _keep(repo, **kept)
    if broken is not None:
        _break(tmp_path / "e.db", broken)
    collector = _collector(listed=listed)
    report = await _backfill(repo, rules, DUE_4H, collector)
    assert (report.filled, report.benchmarks_left_empty) == (1, int(fillable))
    assert len(_logged(caplog, "benchmark_left_empty")) == int(fillable)
    (window,) = (e for name in _PER_WINDOW for e in _logged(caplog, name))
    assert (window["window_h"], window["can_benchfill"]) == (4, fillable)

    def benchmark() -> Benchmark:
        outcome = repo.recent_signals(1)[0].outcome(4)
        assert outcome is not None
        return outcome.benchmark

    before = benchmark()
    assert before.btc_ret_pct is None or before.peers_ret_pct is None
    await benchfill(repo, [collector], rules.prefilter)
    assert (benchmark() != before) is fillable
