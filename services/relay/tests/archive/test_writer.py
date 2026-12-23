"""归档写入器：只入队、有界、超限跳过、失败只计数；整点抽稀；关闭时落完积压。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from relay.archive.store import ArchiveError, ArchiveStore, RecordOutcome
from relay.archive.writer import ArchiveWriter, WriterOptions
from relay.blocks import StoredBlock
from relay.testing import START_MS, MutableClock, SettingsFactory

from .archive_sample import DAY_MS, HOUR_MS, MINUTE_MS, WAIT_S, db_path, fill, make_block, rows

MakeWriter = Callable[..., ArchiveWriter]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[ArchiveStore]:
    opened = ArchiveStore(f"sqlite:///{db_path(tmp_path)}")
    yield opened
    opened.close()


@pytest.fixture
def make_writer(
    store: ArchiveStore, make_settings: SettingsFactory, clock: MutableClock
) -> Iterator[MakeWriter]:
    writers: list[ArchiveWriter] = []

    def factory(
        *, max_pending: int = 64, thin_batch: int = 200, **overrides: object
    ) -> ArchiveWriter:
        options = WriterOptions.from_settings(make_settings(**overrides))
        writer = ArchiveWriter(
            store, options, clock, max_pending=max_pending, poll_s=0.01, thin_batch=thin_batch
        )
        writers.append(writer)
        return writer

    yield factory
    for writer in writers:
        writer.close(WAIT_S)


class Gate:
    """替换 `store.record`：先卡住，放行后照常写。"""

    def __init__(self, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self._real = store.record
        monkeypatch.setattr(store, "record", self._record)

    def _record(self, block: StoredBlock, *, schema_version: str, min_gap_ms: int) -> RecordOutcome:
        self.entered.set()
        self.release.wait(WAIT_S)
        return self._real(block, schema_version=schema_version, min_gap_ms=min_gap_ms)


def test_blocks_are_stored_in_the_background(make_writer: MakeWriter, tmp_path: Path) -> None:
    writer = make_writer()
    writer.on_accepted(make_block(at_ms=START_MS))
    writer.on_accepted(make_block(at_ms=START_MS + MINUTE_MS))
    writer.on_accepted(make_block(at_ms=START_MS + 2 * MINUTE_MS, content="b"))
    assert writer.wait_idle(WAIT_S)
    assert rows(db_path(tmp_path)) == [
        (START_MS, START_MS + MINUTE_MS),
        (START_MS + 2 * MINUTE_MS, START_MS + 2 * MINUTE_MS),
    ]
    stats = writer.stats()
    assert (stats["stored"], stats["unchanged"], stats["pending"]) == (2, 1, 0)


def test_default_override_spaces_panorama_only(make_writer: MakeWriter, tmp_path: Path) -> None:
    writer = make_writer()
    for n in range(11):
        writer.on_accepted(make_block("panorama", START_MS + n * MINUTE_MS, f"p{n}"))
        writer.on_accepted(make_block("market", START_MS + n * MINUTE_MS, f"m{n}"))
    assert writer.wait_idle(WAIT_S)
    kept = [t for t, _ in rows(db_path(tmp_path), "panorama")]
    assert kept == [START_MS, START_MS + 5 * MINUTE_MS, START_MS + 10 * MINUTE_MS]
    assert len(rows(db_path(tmp_path), "market")) == 11
    assert writer.stats()["throttled"] == 8


def test_block_filter(make_writer: MakeWriter, tmp_path: Path) -> None:
    writer = make_writer(archive_blocks=("range",))
    writer.on_accepted(make_block("market"))
    writer.on_accepted(make_block("range"))
    assert writer.wait_idle(WAIT_S)
    assert rows(db_path(tmp_path), "market") == []
    assert len(rows(db_path(tmp_path), "range")) == 1


def test_oversized_blocks_are_skipped_and_counted(make_writer: MakeWriter, tmp_path: Path) -> None:
    small = make_block()
    writer = make_writer(archive_max_body_bytes=len(small.body))
    writer.on_accepted(small)
    writer.on_accepted(make_block(at_ms=START_MS + 1, content="x" * 50))
    assert writer.wait_idle(WAIT_S)
    assert [t for t, _ in rows(db_path(tmp_path))] == [START_MS]
    assert writer.stats()["oversized"] == 1


def test_queue_is_bounded(
    make_writer: MakeWriter, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = Gate(store, monkeypatch)
    writer = make_writer(max_pending=3)
    writer.on_accepted(make_block(at_ms=START_MS, content="0"))
    assert gate.entered.wait(WAIT_S)
    started = time.perf_counter()
    for n in range(1, 11):
        writer.on_accepted(make_block(at_ms=START_MS + n, content=str(n)))
    assert time.perf_counter() - started < 0.5
    stats = writer.stats()
    assert (stats["pending"], stats["dropped"]) == (3, 7)
    gate.release.set()
    assert writer.wait_idle(WAIT_S)
    assert [t - START_MS for t, _ in rows(db_path(tmp_path))] == [0, 1, 2, 3]


@pytest.mark.parametrize("error", [ArchiveError("库坏了"), RuntimeError("没料到的错误")])
def test_failures_are_counted_and_do_not_kill_the_thread(
    make_writer: MakeWriter,
    store: ArchiveStore,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: Exception,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> RecordOutcome:
        raise error

    writer = make_writer()
    with monkeypatch.context() as patched:
        patched.setattr(store, "record", fail)
        writer.on_accepted(make_block())
        assert writer.wait_idle(WAIT_S)
    assert writer.stats()["failed"] == 1
    writer.on_accepted(make_block(at_ms=START_MS + 1, content="b"))
    assert writer.wait_idle(WAIT_S)
    assert [t for t, _ in rows(db_path(tmp_path))] == [START_MS + 1]


def test_close_flushes_the_backlog_and_then_refuses(
    make_writer: MakeWriter, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = Gate(store, monkeypatch)
    writer = make_writer()
    for n in range(5):
        writer.on_accepted(make_block(at_ms=START_MS + n, content=str(n)))
    gate.release.set()
    assert writer.close(WAIT_S) is True
    assert writer.close(WAIT_S) is True  # 可重复关闭
    assert len(rows(db_path(tmp_path))) == 5
    writer.on_accepted(make_block(at_ms=START_MS + 9, content="late"))
    assert writer.stats()["dropped"] == 1


def test_close_gives_up_on_a_stuck_store(
    make_writer: MakeWriter, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Gate(store, monkeypatch)
    writer = make_writer()
    writer.on_accepted(make_block())
    assert gate.entered.wait(WAIT_S)
    assert writer.wait_idle(0.01) is False
    assert writer.close(0.05) is False
    gate.release.set()


def _until(check: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.005)
    return False


def test_thinning_runs_at_start_and_then_hourly(
    make_writer: MakeWriter, store: ArchiveStore, clock: MutableClock, tmp_path: Path
) -> None:
    old = START_MS // HOUR_MS * HOUR_MS - 10 * DAY_MS
    fill(store, "market", tuple(old + n * MINUTE_MS for n in range(5)))
    writer = make_writer()
    assert _until(lambda: len(rows(db_path(tmp_path))) == 1)
    assert writer.stats()["thinned"] == 4

    fill(store, "range", tuple(old + n * MINUTE_MS for n in range(5)))
    clock.advance(s=3599)
    time.sleep(0.1)
    assert len(rows(db_path(tmp_path), "range")) == 5  # 不到一小时不跑
    clock.advance(s=1)
    assert _until(lambda: len(rows(db_path(tmp_path), "range")) == 1)


def test_thinning_failure_is_counted_and_writes_go_on(
    make_writer: MakeWriter, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail() -> tuple[str, ...]:
        raise ArchiveError("读不了")

    monkeypatch.setattr(store, "block_names", fail)
    writer = make_writer()
    assert _until(lambda: writer.stats()["thin_failed"] == 1)
    writer.on_accepted(make_block())
    assert writer.wait_idle(WAIT_S)
    assert len(rows(db_path(tmp_path))) == 1


def test_new_blocks_are_stored_between_thinning_steps(
    make_writer: MakeWriter, store: ArchiveStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """积压很多要抽的行时，新块不用等整轮抽稀做完。"""
    old = START_MS - 10 * DAY_MS
    fill(store, "range", tuple(old + n * MINUTE_MS for n in range(10)))
    order: list[str] = []
    paused, resume = threading.Event(), threading.Event()
    real_merge = store.merge

    def merge(*args: object, **kwargs: object) -> int:
        order.append("merge")
        paused.set()
        resume.wait(WAIT_S)
        return real_merge(*args, **kwargs)  # type: ignore[arg-type]

    real_record = store.record

    def note(block: StoredBlock, *, schema_version: str, min_gap_ms: int) -> RecordOutcome:
        order.append("record")
        return real_record(block, schema_version=schema_version, min_gap_ms=min_gap_ms)

    monkeypatch.setattr(store, "merge", merge)
    monkeypatch.setattr(store, "record", note)
    writer = make_writer(thin_batch=1)
    assert paused.wait(WAIT_S)
    writer.on_accepted(make_block())
    resume.set()
    assert writer.wait_idle(WAIT_S)
    assert order[:2] == ["merge", "record"]
    assert len(rows(db_path(tmp_path))) == 1
