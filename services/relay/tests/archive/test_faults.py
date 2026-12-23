"""故障注入：归档写不进或很慢时，写入口与公开读取的响应都不受影响。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import cast

import httpx
import pytest

from contract import build_envelope, dump_envelope, parse_core_envelope
from relay.archive import ArchiveHandle, build
from relay.archive.store import ArchiveStore, RecordOutcome
from relay.archive.writer import ArchiveWriter
from relay.hooks import BlockNotifier, BlockObserver
from relay.ingest import create_ingest_app
from relay.runtime import Runtime, build_runtime
from relay.testing import MutableClock, SettingsFactory, fixture_bytes, signed_headers

from .archive_sample import WAIT_S, db_path, make_block, rows, write_locked

PUSHES = 150
SLOW_S = 0.2


def _bodies() -> list[bytes]:
    env = parse_core_envelope(fixture_bytes("core"))
    return [
        dump_envelope(
            build_envelope(
                "core",
                env.payload.model_copy(update={"notices": (f"第 {n} 份",)}),
                generated_ms=env.generated_ms + n * 1000,
                cadence_s=env.cadence_s,
            )
        )
        for n in range(PUSHES)
    ]


@asynccontextmanager
async def _ingest(
    runtime: Runtime, observers: tuple[BlockObserver, ...]
) -> AsyncIterator[tuple[httpx.AsyncClient, BlockNotifier]]:
    app = create_ingest_app(replace(runtime, observers=observers))
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://ingest.test") as client:
        yield client, app.state.block_notifier


async def _push_all(client: httpx.AsyncClient, clock: MutableClock) -> list[tuple[int, bytes]]:
    replies = []
    for body in _bodies():
        headers = signed_headers("core", body, clock.now_ms())
        response = await client.post("/ingest/blocks/core", content=body, headers=headers)
        replies.append((response.status_code, response.content))
    return replies


type Breaker = Callable[[Path, pytest.MonkeyPatch], str]


def _unwritable(root: Path, _patch: pytest.MonkeyPatch) -> str:
    (root / "file").write_text("占住这个名字", encoding="utf-8")
    return f"sqlite:///{root / 'file' / 'archive.db'}"


def _corrupt(root: Path, _patch: pytest.MonkeyPatch) -> str:
    (root / "broken.db").write_bytes(b"this is not a sqlite database file at all" * 100)
    return f"sqlite:///{root / 'broken.db'}"


def _read_only(root: Path, _patch: pytest.MonkeyPatch) -> str:
    folder = root / "ro"
    folder.mkdir()
    folder.chmod(0o500)
    return f"sqlite:///{folder / 'archive.db'}"


def _slow(root: Path, patch: pytest.MonkeyPatch) -> str:
    real = ArchiveStore.record

    def crawl(
        self: ArchiveStore, block: object, *, schema_version: str, min_gap_ms: int
    ) -> RecordOutcome:
        time.sleep(SLOW_S)
        return real(self, block, schema_version=schema_version, min_gap_ms=min_gap_ms)  # type: ignore[arg-type]

    patch.setattr(ArchiveStore, "record", crawl)
    return f"sqlite:///{root / 'slow.db'}"


def _writer(handle: ArchiveHandle) -> ArchiveWriter:
    return cast(ArchiveWriter, handle.observer)


@pytest.mark.parametrize("breaker", [_unwritable, _corrupt, _read_only, _slow])
async def test_ingest_is_unaffected(
    breaker: Breaker,
    make_settings: SettingsFactory,
    clock: MutableClock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if breaker is _read_only and os.geteuid() == 0:
        pytest.skip("root 不受目录权限限制")
    healthy = build_runtime(make_settings(data_dir=tmp_path / "a"), clock)
    faulty = build_runtime(
        make_settings(data_dir=tmp_path / "b", archive_db_url=breaker(tmp_path, monkeypatch)),
        clock,
    )
    handle = build(faulty.settings, clock=clock)
    try:
        async with _ingest(healthy, ()) as (client, _):
            expected = await _push_all(client, clock)
        async with _ingest(faulty, (handle.observer,)) as (client, notifier):
            started = time.perf_counter()
            actual = await _push_all(client, clock)
            elapsed = time.perf_counter() - started
            assert await asyncio.to_thread(notifier.wait_idle, WAIT_S)
        assert [status for status, _ in actual] == [200] * PUSHES
        assert actual == expected
        # 逐份等归档的话，「很慢」这一项至少要 PUSHES × SLOW_S = 30 秒。
        assert elapsed < PUSHES * SLOW_S / 4
        latest = faulty.blocks.get("core")
        assert latest is not None
        assert latest.body == _bodies()[-1]  # 用户照常读到最新一份
        stats = _writer(handle).stats()
        assert stats["failed"] + stats["dropped"] > 0
    finally:
        _writer(handle).close(0.05)
        monkeypatch.undo()
        handle.close()
        healthy.close()
        faulty.close()


async def test_a_locked_archive_only_costs_archive_rows(
    make_settings: SettingsFactory, runtime: Runtime, clock: MutableClock, tmp_path: Path
) -> None:
    """真实的数据库锁：别的进程占着写锁，写入口照收；锁放开后恢复归档。"""
    settings = make_settings(archive_db_url=f"sqlite:///{db_path(tmp_path)}")
    handle = build(settings, clock=clock)
    try:
        handle.observer.on_accepted(make_block("market"))
        assert handle.wait_idle(WAIT_S)
        async with _ingest(runtime, (handle.observer,)) as (client, notifier):
            with write_locked(db_path(tmp_path)):
                replies = await _push_all(client, clock)
                assert await asyncio.to_thread(notifier.wait_idle, WAIT_S)
                assert _writer(handle).stats()["dropped"] > 0  # 队列有界，多的直接丢
            assert {status for status, _ in replies} == {200}
            assert await asyncio.to_thread(handle.wait_idle, WAIT_S)
        assert 0 < len(rows(db_path(tmp_path), "core")) < PUSHES
    finally:
        handle.close()


def test_build_never_fails_because_of_the_archive_file(
    make_settings: SettingsFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """归档库坏了，中继也要能启动。"""
    handle = build(make_settings(archive_db_url=_unwritable(tmp_path, monkeypatch)))
    handle.observer.on_accepted(make_block())
    assert handle.wait_idle(WAIT_S)
    assert _writer(handle).stats()["failed"] == 1
    handle.close()


@pytest.mark.parametrize(
    "order",
    ["import relay.archive, relay.public", "import relay.public, relay.archive"],
)
def test_no_import_cycle(order: str) -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", f"{order}; relay.archive.build"], capture_output=True, check=False
    )
    assert done.returncode == 0, done.stderr.decode()
