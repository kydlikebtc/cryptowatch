"""留存库：价格、打分输入、同期基准的读写与过期清理；只读打开。"""

from __future__ import annotations

import math
import sqlite3
import zlib
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from squeeze.storage import (
    ArchiveReport,
    Benchmark,
    OutcomeValues,
    RoundPrices,
    RunRecord,
    ScoreInputs,
    SignalDraft,
    SqueezeRepo,
    StorageError,
    create_db_engine,
    open_read_only,
)
from squeeze.storage.archive import pack, unpack

NOW = 1_800_000_000_000
MIN = 60_000


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "squeeze.db"


@pytest.fixture
def repo(db: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{db}"))
    yield repo
    repo.close()


def _prices(at_ms: int, price: float = 1.0) -> RoundPrices:
    return RoundPrices("binance", at_ms, {"BTCUSDT": price, "AUSDT": 0.1 + 0.2}, ("AUSDT",))


def _inputs(at_ms: int, payload: bytes = b"x") -> ScoreInputs:
    return ScoreInputs("binance", at_ms, "v0.3", 1, payload)


def _count(db: Path, table: str) -> int:
    with closing(sqlite3.connect(db)) as raw:
        return int(raw.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608


# ---------------------------------------------------------------- 压缩格式


def test_packing_keeps_every_bit_of_a_float() -> None:
    values = [0.1 + 0.2, 1e-12, 123456789.123456, 5e-324, -0.0]
    assert unpack(pack({"v": values}))["v"] == values
    assert math.copysign(1, unpack(pack({"v": [-0.0]}))["v"][0]) == -1


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_unrepresentable_numbers_are_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="JSON"):
        pack({"v": bad})


@pytest.mark.parametrize("payload", [b"", b"not zlib", pack({"a": 1})[:-3]])
def test_broken_content_is_reported(payload: bytes) -> None:
    with pytest.raises(ValueError, match="损坏"):
        unpack(payload)


def test_only_objects_are_accepted() -> None:
    with pytest.raises(ValueError, match="不是对象"):
        unpack(zlib.compress(b"[1]"))


# ---------------------------------------------------------------- 价格


def test_prices_round_trip_and_overwrite(repo: SqueezeRepo) -> None:
    repo.archive.save_prices(_prices(NOW))
    repo.archive.save_prices(_prices(NOW, 2.0))  # 同一轮重复写：覆盖，不报错
    found = repo.archive.prices_near("binance", NOW, 0)
    assert found == _prices(NOW, 2.0)
    assert repo.archive.prices_near("okx", NOW, MIN) is None


def test_nearest_snapshot_within_tolerance(repo: SqueezeRepo) -> None:
    for offset in (-20, -4, 4, 9):
        repo.archive.save_prices(_prices(NOW + offset * MIN))

    def near(at_ms: int, tolerance_ms: int) -> int | None:
        found = repo.archive.prices_near("binance", at_ms, tolerance_ms)
        return None if found is None else (found.at_ms - NOW) // MIN

    assert near(NOW, 15 * MIN) == -4  # 一样近取较早的
    assert near(NOW, 4 * MIN) == -4  # 恰好在容差上算数
    assert near(NOW, 4 * MIN - 1) is None
    assert near(NOW + 7 * MIN, 15 * MIN) == 9
    assert near(NOW - 40 * MIN, 20 * MIN) == -20


# ---------------------------------------------------------------- 打分输入


def test_inputs_are_read_back_in_order(repo: SqueezeRepo) -> None:
    assert repo.archive.last_inputs_ms("binance") is None
    for at_ms in (NOW + 2, NOW, NOW + 1):
        repo.archive.save_inputs(_inputs(at_ms))
    repo.archive.save_inputs(ScoreInputs("okx", NOW, "v0.3", 2, b"y"))
    assert repo.archive.last_inputs_ms("binance") == NOW + 2
    assert [(s.at_ms - NOW, s.exchange) for s in repo.archive.inputs_since(NOW)] == [
        (0, "binance"),
        (0, "okx"),
        (1, "binance"),
        (2, "binance"),
    ]
    assert repo.archive.inputs_times(NOW + 1) == (NOW + 1, NOW + 2)


def test_rows_cleaned_up_while_reading_are_skipped(repo: SqueezeRepo) -> None:
    for at_ms in (NOW, NOW + 1):
        repo.archive.save_inputs(_inputs(at_ms))
    reading = repo.archive.inputs_since(0)
    assert next(reading).at_ms == NOW
    repo.archive.prune(inputs_before_ms=NOW + 2, prices_before_ms=0)
    assert list(reading) == []


# ---------------------------------------------------------------- 同期基准


def _outcome(repo: SqueezeRepo, *windows: tuple[int, Benchmark]) -> int:
    run_id = repo.save_run(RunRecord(NOW, NOW, "v0.1", 1, 1, 1, 1, ()))
    draft = SignalDraft("binance", "A", "AUSDT", "STEALTH", 50, 1.0, NOW, "{}")
    (signal_id,) = repo.insert_signals(run_id, [draft])
    for window_h, bench in windows:
        repo.save_outcome(signal_id, window_h, OutcomeValues(1.0, 2.0, -1.0, NOW, bench))
    return signal_id


def test_benchmarks_are_stored_with_the_outcome(repo: SqueezeRepo) -> None:
    whole, bare = Benchmark(0.0, -0.5, 150), Benchmark()
    _outcome(repo, (4, whole), (24, bare))
    (signal,) = repo.recent_signals(1)
    stored = {w: o.benchmark for w, o in signal.outcomes}
    assert stored == {4: whole, 24: bare}  # 0.0 与「没有」分得开
    assert [g.window_h for g in repo.archive.benchmark_gaps()] == [24]


def test_filling_never_overwrites(repo: SqueezeRepo) -> None:
    signal_id = _outcome(repo, (4, Benchmark(btc_ret_pct=1.5)), (24, Benchmark()))
    fill = repo.archive.fill_benchmark
    assert fill(signal_id, 4, Benchmark(9.9, 2.5, 100)) is True
    assert fill(signal_id, 4, Benchmark(9.9, 9.9, 9)) is False  # 重复执行什么都不变
    assert fill(signal_id, 24, Benchmark()) is False
    assert fill(signal_id, 48, Benchmark(1.0, 1.0, 10)) is False  # 没有这条归因
    (signal,) = repo.recent_signals(1)
    assert {w: o.benchmark for w, o in signal.outcomes} == {
        4: Benchmark(1.5, 2.5, 100),
        24: Benchmark(),
    }


def test_failed_benchmark_write_is_reported(repo: SqueezeRepo, db: Path) -> None:
    signal_id = _outcome(repo, (4, Benchmark()))
    with closing(sqlite3.connect(db)) as raw:
        raw.execute("DROP TABLE signal_outcomes")
    with pytest.raises(StorageError, match="同期基准"):
        repo.archive.fill_benchmark(signal_id, 4, Benchmark(1.0, 1.0, 10))


# ---------------------------------------------------------------- 过期清理


def test_expired_archive_is_cleaned_up(repo: SqueezeRepo) -> None:
    """价格过了短保留期只留与打分输入同刻的；打分输入过期时两样一起走，恰好在界线上的都留。"""
    for minute in range(10):
        repo.archive.save_prices(_prices(NOW + minute * MIN))
    for minute in (0, 3, 6, 9):
        repo.archive.save_inputs(_inputs(NOW + minute * MIN))
    report = repo.archive.prune(inputs_before_ms=NOW + 3 * MIN, prices_before_ms=NOW + 8 * MIN)
    assert report == ArchiveReport(inputs=1, prices=6)
    assert [t - NOW for t in repo.archive.inputs_times(0)] == [3 * MIN, 6 * MIN, 9 * MIN]
    left = [m for m in range(10) if repo.archive.prices_near("binance", NOW + m * MIN, 0)]
    assert left == [3, 6, 8, 9]
    again = repo.archive.prune(inputs_before_ms=NOW + 3 * MIN, prices_before_ms=NOW + 8 * MIN)
    assert again == ArchiveReport()


def test_pairing_is_per_exchange(repo: SqueezeRepo) -> None:
    repo.archive.save_prices(_prices(NOW))
    repo.archive.save_inputs(ScoreInputs("okx", NOW, "v0.3", 1, b"x"))
    assert repo.archive.prune(inputs_before_ms=0, prices_before_ms=NOW + 1).prices == 1


def test_failed_cleanup_is_reported(repo: SqueezeRepo, db: Path) -> None:
    with closing(sqlite3.connect(db)) as raw:
        raw.execute("DROP TABLE score_inputs")
    with pytest.raises(StorageError, match="留存清理失败"):
        repo.archive.prune(inputs_before_ms=NOW, prices_before_ms=NOW)


# ---------------------------------------------------------------- 只读打开


def test_read_only_access_next_to_a_running_service(repo: SqueezeRepo, db: Path) -> None:
    repo.archive.save_prices(_prices(NOW))
    reader = SqueezeRepo(open_read_only(f"sqlite:///{db}"))
    try:
        assert reader.archive.prices_near("binance", NOW, 0) == _prices(NOW)
        with pytest.raises(OperationalError, match="readonly"):
            reader.archive.save_prices(_prices(NOW + 1))
        repo.archive.save_prices(_prices(NOW + 2))  # 服务照常写
        assert reader.archive.prices_near("binance", NOW + 2, 0) is not None
    finally:
        reader.close()
    assert _count(db, "round_prices") == 2


def test_read_only_refuses_what_it_cannot_use(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(StorageError, match="不存在"):
        open_read_only(f"sqlite:///{missing}")
    assert not missing.exists()
    with pytest.raises(StorageError, match="只支持 SQLite"):
        open_read_only("sqlite://")
    with pytest.raises(StorageError, match="地址无效"):
        open_read_only("not a url")
    old = tmp_path / "old.db"
    with closing(sqlite3.connect(old)) as raw:
        raw.execute("PRAGMA user_version = 2")
    with pytest.raises(StorageError, match="表结构版本是 2"):
        open_read_only(f"sqlite:///{old}")
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"this is not a database at all" * 50)
    with pytest.raises(StorageError, match="打不开"):
        open_read_only(f"sqlite:///{junk}")
