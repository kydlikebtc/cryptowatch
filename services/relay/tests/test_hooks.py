"""旁路通知器与写入口计数中间件的单元测试。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from relay import hooks
from relay.blocks import StoredBlock
from relay.counters import IngestStats
from relay.hooks import BlockNotifier, RejectionCounterMiddleware
from relay.testing import START_MS, MutableClock

WAIT_S = 5


def _block(name: str = "core", generated_ms: int = 1) -> StoredBlock:
    return StoredBlock(name, "0" * 64, generated_ms, b"{}", generated_ms)


class Recorder:
    def __init__(self, seen: list[tuple[str, str, int]], tag: str = "a") -> None:
        self._seen = seen
        self._tag = tag

    def on_accepted(self, block: StoredBlock) -> None:
        self._seen.append((self._tag, block.name, block.generated_ms))


class Exploding:
    def on_accepted(self, block: StoredBlock) -> None:
        raise RuntimeError(f"观察者坏了: {block.name}")


class Stuck:
    """`on_accepted` 一直卡住，直到测试放行。"""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.seen: list[int] = []

    def on_accepted(self, block: StoredBlock) -> None:
        self.entered.set()
        if not self.release.wait(WAIT_S):
            raise AssertionError("测试没有放行")
        self.seen.append(block.generated_ms)


def _observer_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name == hooks.THREAD_NAME]


# ---------------------------------------------------------------- BlockNotifier


def test_without_observers_nothing_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> threading.Thread:
        raise AssertionError("没有观察者时不该起线程")

    monkeypatch.setattr("relay.hooks.threading.Thread", forbidden)
    notifier = BlockNotifier(())
    notifier.notify(_block())
    assert notifier.wait_idle(0)
    assert notifier.dropped == 0


def test_observers_are_called_in_order_block_by_block() -> None:
    seen: list[tuple[str, str, int]] = []
    notifier = BlockNotifier((Recorder(seen, "a"), Recorder(seen, "b")))
    for ms in range(5):
        notifier.notify(_block("core", ms))
    assert notifier.wait_idle(WAIT_S)
    assert seen == [(tag, "core", ms) for ms in range(5) for tag in ("a", "b")]


def test_failing_observer_does_not_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    seen: list[tuple[str, str, int]] = []
    notifier = BlockNotifier((Exploding(), Recorder(seen)))
    with caplog.at_level(logging.ERROR):
        notifier.notify(_block("core", 1))
        notifier.notify(_block("market", 2))
        assert notifier.wait_idle(WAIT_S)
    assert seen == [("a", "core", 1), ("a", "market", 2)]
    failures = [r for r in caplog.records if r.getMessage() == "block_observer_failed"]
    assert [r.ctx["observer"] for r in failures] == ["Exploding", "Exploding"]  # type: ignore[attr-defined]
    assert failures[0].exc_info is not None


def test_worker_thread_ends_when_the_queue_is_empty_and_comes_back() -> None:
    seen: list[tuple[str, str, int]] = []
    notifier = BlockNotifier((Recorder(seen),))
    for ms in (1, 2):
        notifier.notify(_block("core", ms))
        assert notifier.wait_idle(WAIT_S)
    assert [ms for _, _, ms in seen] == [1, 2]
    for thread in threading.enumerate():
        if thread.name == hooks.THREAD_NAME:
            thread.join(WAIT_S)
    assert _observer_threads() == []


def test_stuck_observer_only_costs_a_bounded_queue(caplog: pytest.LogCaptureFixture) -> None:
    stuck = Stuck()
    notifier = BlockNotifier((stuck,), max_pending=2)
    notifier.notify(_block("core", 0))
    assert stuck.entered.wait(WAIT_S)
    with caplog.at_level(logging.WARNING):
        for ms in range(1, 5):  # 1、2 排队，3、4 被丢弃
            notifier.notify(_block("core", ms))
    assert notifier.dropped == 2
    assert not notifier.wait_idle(0)
    drops = [r for r in caplog.records if r.getMessage() == "block_notify_dropped"]
    assert [r.ctx["dropped_total"] for r in drops] == [1, 2]  # type: ignore[attr-defined]
    stuck.release.set()
    assert notifier.wait_idle(WAIT_S)
    assert stuck.seen == [0, 1, 2]


def test_slow_observer_is_reported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(hooks, "_SLOW_MS", 0)  # 任何耗时都算慢
    notifier = BlockNotifier((Recorder([]),))
    with caplog.at_level(logging.WARNING):
        notifier.notify(_block())
        assert notifier.wait_idle(WAIT_S)
    slow = [r for r in caplog.records if r.getMessage() == "block_observer_slow"]
    assert [r.ctx["observer"] for r in slow] == ["Recorder"]  # type: ignore[attr-defined]


def test_thread_start_failure_is_swallowed_and_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoThread:
        def __init__(self, **_kwargs: object) -> None: ...

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    seen: list[tuple[str, str, int]] = []
    notifier = BlockNotifier((Recorder(seen),))
    with monkeypatch.context() as patched:
        patched.setattr("relay.hooks.threading.Thread", NoThread)
        notifier.notify(_block("core", 1))
    assert seen == []
    notifier.notify(_block("core", 2))  # 下一次通知时把上次没送出去的一起补上
    assert notifier.wait_idle(WAIT_S)
    assert [ms for _, _, ms in seen] == [1, 2]


# ---------------------------------------------------------------- RejectionCounterMiddleware


async def _run(
    stats: IngestStats, messages: list[Message], scope_type: str = "http"
) -> list[Message]:
    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        for message in messages:
            await send(message)

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:  # pragma: no cover - 不会被读
        return {"type": "http.disconnect"}

    app = RejectionCounterMiddleware(inner, stats=stats, clock=MutableClock())
    await app({"type": scope_type}, receive, send)
    return sent


def _response(status: int, *chunks: bytes) -> list[Message]:
    start: Message = {"type": "http.response.start", "status": status, "headers": []}
    last = len(chunks) - 1
    return [
        start,
        *(
            {"type": "http.response.body", "body": chunk, "more_body": i < last}
            for i, chunk in enumerate(chunks)
        ),
    ]


@pytest.mark.parametrize(
    ("status", "chunks", "expected"),
    [
        (200, (b'{"ok":true}',), {}),
        (304, (b"",), {}),
        (401, (b'{"error":"bad_signature"}',), {(401, "bad_signature"): 1}),
        (409, (b'{"error":', b'"replayed"}'), {(409, "replayed"): 1}),
        (500, (b"\xff not json",), {(500, "unknown"): 1}),
        (422, (b"[1]",), {(422, "unknown"): 1}),
        (422, (b'{"error":7}',), {(422, "unknown"): 1}),
        (404, (b"",), {(404, "unknown"): 1}),
    ],
)
async def test_counts_rejections_and_forwards_untouched(
    status: int, chunks: tuple[bytes, ...], expected: dict[tuple[int, str], int]
) -> None:
    stats = IngestStats(started_ms=0)
    messages = _response(status, *chunks)
    assert await _run(stats, messages) == messages
    assert dict(stats.summary(START_MS).rejected) == expected
    assert not stats.summary(START_MS).accepted


async def test_non_http_scopes_pass_through() -> None:
    stats = IngestStats(started_ms=0)
    messages: list[Message] = [{"type": "lifespan.startup.complete"}]
    assert await _run(stats, messages, "lifespan") == messages
    assert not stats.summary(START_MS).rejected


async def test_exceptions_from_the_app_are_not_swallowed() -> None:
    async def broken(_scope: Scope, _receive: Receive, _send: Send) -> None:
        raise RuntimeError("上层处理")

    async def unused(*_args: Any) -> Any:  # pragma: no cover - 不会被调用
        return None

    noop: Callable[..., Any] = unused
    with pytest.raises(RuntimeError, match="上层处理"):
        await RejectionCounterMiddleware(
            broken, stats=IngestStats(started_ms=0), clock=MutableClock()
        )({"type": "http"}, noop, noop)
