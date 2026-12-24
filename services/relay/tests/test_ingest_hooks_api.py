"""写入口的旁路通知与计数：没有观察者时一切照旧，观察者再坏也碰不到写入响应。"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from contract import build_envelope, dump_envelope, parse_core_envelope
from relay.blocks import BlockStoreError, StoredBlock
from relay.hooks import BlockNotifier, BlockObserver
from relay.ingest import create_ingest_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    price_body,
    push_block,
    push_price,
    signed_headers,
)

WAIT_S = 5


class Recorder:
    def __init__(self) -> None:
        self.blocks: list[StoredBlock] = []

    def on_accepted(self, block: StoredBlock) -> None:
        self.blocks.append(block)


class Exploding:
    def on_accepted(self, block: StoredBlock) -> None:
        raise RuntimeError(f"观察者坏了: {block.name}")


class Stuck:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def on_accepted(self, block: StoredBlock) -> None:
        self.entered.set()
        self.release.wait(WAIT_S)


@asynccontextmanager
async def _client(runtime: Runtime) -> AsyncIterator[tuple[httpx.AsyncClient, BlockNotifier]]:
    app = create_ingest_app(runtime)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://ingest.test") as client:
        yield client, app.state.block_notifier


def _accepted(runtime: Runtime) -> dict[str, int]:
    return dict(runtime.ingest_stats.summary(runtime.clock.now_ms()).accepted)


def _rejected(runtime: Runtime) -> dict[tuple[int, str], int]:
    return dict(runtime.ingest_stats.summary(runtime.clock.now_ms()).rejected)


async def _settled(notifier: BlockNotifier) -> bool:
    return await asyncio.to_thread(notifier.wait_idle, WAIT_S)


def _core(note: str, *, shift_ms: int) -> bytes:
    env = parse_core_envelope(fixture_bytes("core"))
    payload = env.payload.model_copy(update={"notices": (*env.payload.notices, note)})
    return dump_envelope(
        build_envelope(
            "core", payload, generated_ms=env.generated_ms + shift_ms, cadence_s=env.cadence_s
        )
    )


@pytest.fixture
def stuck() -> Iterator[Stuck]:
    observer = Stuck()
    yield observer
    observer.release.set()


# ---------------------------------------------------------------- Runtime 的两个新字段


def test_runtime_defaults(runtime: Runtime) -> None:
    assert runtime.observers == ()
    empty = runtime.ingest_stats.summary(runtime.clock.now_ms())
    assert (empty.accepted, empty.rejected) == ((), ())
    assert isinstance(hash(runtime), int)  # 加了可变计数之后仍可哈希


def test_runtimes_do_not_share_stats_but_replaced_ones_do(
    runtime: Runtime, make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> None:
    other = build_runtime(make_settings(db_url=f"sqlite:///{tmp_path / 'b.db'}"), clock)
    try:
        assert other.ingest_stats is not runtime.ingest_stats
    finally:
        other.close()
    # 装配时用 dataclasses.replace 挂观察者：管理应用拿着旧的 runtime 也读到同一份计数。
    wired = replace(runtime, observers=(Recorder(),))
    assert wired.ingest_stats is runtime.ingest_stats
    assert wired.db is runtime.db


# ---------------------------------------------------------------- 通知


async def test_observers_get_the_stored_block_after_acceptance(
    runtime: Runtime, clock: MutableClock
) -> None:
    first, second = Recorder(), Recorder()
    async with _client(replace(runtime, observers=(first, second))) as (client, notifier):
        assert (await push_block(client, clock, "core")).status_code == 200
        assert (await push_block(client, clock, "squeeze")).status_code == 200
        assert await _settled(notifier)
    assert [b.name for b in first.blocks] == ["core", "squeeze"]
    assert first.blocks == second.blocks
    assert first.blocks[0] is runtime.blocks.get("core")


async def test_only_changes_are_announced(runtime: Runtime, clock: MutableClock) -> None:
    """原样重发没有落盘也没有广播，不通知；被拒的更不通知。"""
    seen = Recorder()
    async with _client(replace(runtime, observers=(seen,))) as (client, notifier):
        for _ in range(3):
            assert (await push_block(client, clock, "core")).status_code == 200
        assert (await push_block(client, clock, "core", b"{}")).status_code == 422
        assert (await push_price(client, clock)).status_code == 200
        assert await _settled(notifier)
    assert len(seen.blocks) == 1


async def test_storage_failure_is_not_announced(
    runtime: Runtime, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_block: StoredBlock) -> None:
        raise BlockStoreError("磁盘满了")

    monkeypatch.setattr(runtime.blocks, "put", fail)
    seen = Recorder()
    async with _client(replace(runtime, observers=(seen,))) as (client, notifier):
        assert (await push_block(client, clock, "core")).status_code == 500
        assert await _settled(notifier)
    assert seen.blocks == []
    assert _rejected(runtime) == {(500, "storage_failed"): 1}
    assert _accepted(runtime) == {}


async def test_stuck_observer_never_delays_responses(
    runtime: Runtime, clock: MutableClock, stuck: Stuck
) -> None:
    async with _client(replace(runtime, observers=(stuck,))) as (client, notifier):
        first = await asyncio.wait_for(push_block(client, clock, "core"), WAIT_S)
        assert first.status_code == 200
        assert await asyncio.to_thread(stuck.entered.wait, WAIT_S)
        # 观察者还卡着：后续写入、健康检查、公开侧读到的内容都不受影响。
        for i in range(3):
            body = _core(f"第 {i} 份", shift_ms=(i + 1) * 60_000)
            resp = await asyncio.wait_for(push_block(client, clock, "core", body), WAIT_S)
            assert resp.status_code == 200
            stored = runtime.blocks.get("core")
            assert stored is not None
            assert stored.body == body
        assert (await client.get("/healthz")).status_code == 200
        assert not stuck.release.is_set()
        assert not notifier.wait_idle(0)
        stuck.release.set()
        assert await _settled(notifier)


# ------------------------------------------------ 回归：有没有观察者，响应都一模一样


async def _exercise(runtime: Runtime, clock: MutableClock) -> list[tuple[int, str, bytes]]:
    """把写入口的各条分支走一遍，返回（状态码, 响应头, 响应体）。"""
    core = fixture_bytes("core")
    wrong = signed_headers("core", core, clock.now_ms(), secret="wrong")
    async with _client(runtime) as (client, _notifier):
        responses = [
            await push_block(client, clock, "core"),
            await push_block(client, clock, "core"),
            await push_block(client, clock, "core", _core("新内容", shift_ms=60_000)),
            await push_block(client, clock, "core"),
            await client.post("/ingest/blocks/core", content=core, headers=wrong),
            await push_block(client, clock, "core", b"not json"),
            await push_block(client, clock, "nope", core),
            await push_block(client, clock, "core", b"x" * 200_001),
            await push_price(client, clock),
            await push_price(client, clock, price_body(ts_ms=clock.now_ms() + 3_600_000)),
            await client.get("/ingest/blocks/core"),
            await client.get("/healthz"),
        ]
    return [(r.status_code, str(sorted(r.headers.items())), r.content) for r in responses]


_EXPECTED_STATUSES = [200, 200, 200, 409, 401, 422, 404, 413, 200, 422, 405, 200]


async def _run_variant(
    make_settings: SettingsFactory, root: Path, observers: Sequence[BlockObserver]
) -> tuple[list[tuple[int, str, bytes]], Runtime]:
    settings = make_settings(
        db_url=f"sqlite:///{root}.db", data_dir=root, ingest_max_body_bytes=200_000
    )
    clock = MutableClock()
    base = build_runtime(settings, clock)
    try:
        runtime = replace(base, observers=tuple(observers)) if observers else base
        return await _exercise(runtime, clock), base
    finally:
        base.close()


async def test_responses_are_identical_with_and_without_observers(
    make_settings: SettingsFactory, tmp_path: Path, stuck: Stuck
) -> None:
    plain, plain_runtime = await _run_variant(make_settings, tmp_path / "plain", ())
    hostile, hostile_runtime = await _run_variant(
        make_settings, tmp_path / "hostile", (Exploding(), stuck)
    )
    assert [status for status, _, _ in plain] == _EXPECTED_STATUSES
    assert hostile == plain
    assert (tmp_path / "hostile/blocks/core.json").read_bytes() == (
        tmp_path / "plain/blocks/core.json"
    ).read_bytes()
    assert _accepted(hostile_runtime) == _accepted(plain_runtime)
    assert _rejected(hostile_runtime) == _rejected(plain_runtime)


async def test_counters(make_settings: SettingsFactory, tmp_path: Path) -> None:
    _, runtime = await _run_variant(make_settings, tmp_path / "count", ())
    # 按请求计：原样重发也是一次被接受的写入；
    # 实时价记在 price 名下，这样比例的分子分母是同一批请求。
    assert _accepted(runtime) == {"core": 3, "price": 1}
    assert _rejected(runtime) == {
        (409, "replayed"): 1,
        (401, "bad_signature"): 1,
        (422, "invalid_envelope"): 1,
        (404, "unknown_block"): 1,
        (413, "payload_too_large"): 1,
        (422, "invalid_price"): 1,
        (405, "method_not_allowed"): 1,
    }


async def test_unhandled_error_is_counted_as_internal(
    runtime: Runtime, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_block: StoredBlock) -> None:
        raise RuntimeError("意料之外")

    monkeypatch.setattr(runtime.blocks, "put", boom)
    async with _client(runtime) as (client, _notifier):
        resp = await push_block(client, clock, "core")
    assert (resp.status_code, resp.json()) == (500, {"error": "internal"})
    assert "strict-transport-security" in resp.headers
    assert _rejected(runtime) == {(500, "internal"): 1}


async def test_ip_not_allowed_is_counted(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    runtime = build_runtime(make_settings(ingest_allow_ips="10.9.9.9"), clock)
    try:
        async with _client(runtime) as (client, _notifier):
            assert (await push_block(client, clock, "core")).status_code == 403
        assert _rejected(runtime) == {(403, "ip_not_allowed"): 1}
    finally:
        runtime.close()
