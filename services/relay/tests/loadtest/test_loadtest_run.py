"""真的起一套临时中继跑一小轮：量得到东西，跑完或中途失败都不留进程与目录。

要绑定本地端口；环境不允许时自动跳过。
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from relay.loadtest import runner, stack
from relay.loadtest.procstat import ProcSample
from relay.loadtest.runner import LoadTestError, Options
from relay.loadtest.wire import FetchPool


@pytest.fixture(autouse=True)
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    try:
        stack._free_ports(1)
    except PermissionError as exc:  # 沙箱禁止绑定本地端口
        pytest.skip(f"本机不允许绑定端口: {exc}")
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    monkeypatch.setattr(runner, "_SETTLE_S", 0.3)
    return folder


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture
def pids(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """记下起过的进程。"""
    seen: list[int] = []
    real = stack._wait_until_up

    async def remember(started: stack.Stack) -> None:
        seen.append(started.process.pid)
        await real(started)

    monkeypatch.setattr(stack, "_wait_until_up", remember)
    return seen


async def test_a_small_run_measures_and_cleans_up(scratch: Path, pids: list[int]) -> None:
    report = await runner.run(Options(levels=(3, 8), hold_s=2.0, fetch=True))
    assert [level.connected for level in report.levels] == [3, 8]
    for level in report.levels:
        assert (level.refused, level.cut) == (0, 0)
        assert level.price.pushes >= 1
        assert level.price.lost == 0
        assert level.blocks.pushes == report.blocks
        assert level.blocks.received == report.blocks * level.target
        assert level.price.latency.p50 is not None
        assert level.api.count >= 1
        assert level.fetch is not None
        assert (level.fetch.latency.count, level.fetch.failed) == (level.blocks.received, 0)
        assert level.fetch.drained
    assert report.log_warnings == ()
    assert len(pids) == 1
    assert _gone(pids[0])
    assert os.listdir(scratch) == []


async def test_cut_connections_memory_and_cpu_end_up_in_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """定上限看的就是这几个数：断了几条、占多少内存、用了几成 CPU。"""
    real = runner._Run.push_price

    async def cutting(self: runner._Run, index: int) -> None:
        if index == 1:
            self._clients[0].close()
            await asyncio.sleep(0.05)
        await real(self, index)

    def half_a_core(_pid: int) -> ProcSample:
        return ProcSample(rss_bytes=200 * 1024 * 1024, cpu_s=time.monotonic() / 2)

    monkeypatch.setattr(runner._Run, "push_price", cutting)
    monkeypatch.setattr(runner, "read_process", half_a_core)
    (level,) = (await runner.run(Options(levels=(4,), hold_s=3.0))).levels
    assert (level.connected, level.cut) == (4, 1)
    after_cut = level.price.pushes - 1
    assert after_cut >= 1
    assert level.price.expected == 4 + 3 * after_cut, "断开之后推的不算它该收到"
    assert level.price.lost == 0
    assert level.rss_mib == 200
    assert level.cpu_pct == pytest.approx(50, rel=0.3)


async def test_a_relay_that_dies_midway_is_reported_and_cleaned_up(
    scratch: Path, pids: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = runner._Run.push_price

    async def killing(self: runner._Run, index: int) -> None:
        if index == 1:
            os.kill(pids[0], signal.SIGKILL)
            await asyncio.sleep(0.2)
        await real(self, index)

    monkeypatch.setattr(runner._Run, "push_price", killing)
    with pytest.raises(LoadTestError, match="退出"):
        await runner.run(Options(levels=(2,), hold_s=5.0))
    assert _gone(pids[0])
    assert os.listdir(scratch) == []


async def test_a_relay_that_cannot_start_is_reported(
    scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = stack._environment

    def broken(*args: object) -> dict[str, str]:
        return {**real(*args), "RELAY_CODE_PEPPER": "short"}  # type: ignore[arg-type]

    monkeypatch.setattr(stack, "_environment", broken)
    with pytest.raises(LoadTestError, match="退出码 2"):
        await runner.run(Options(levels=(2,), hold_s=1.0))
    assert os.listdir(scratch) == []


def _as_a_background_job() -> None:
    """脚本里用 `&` 放到后台的命令，一启动 SIGINT 就是被忽略的。"""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


@pytest.mark.parametrize(
    ("signum", "prepare"),
    [(signal.SIGTERM, None), (signal.SIGINT, None), (signal.SIGINT, _as_a_background_job)],
    ids=["SIGTERM", "Ctrl-C", "后台任务收到 SIGINT"],
)
def test_an_interrupted_run_stops_the_relay_and_removes_the_folder(
    scratch: Path, signum: signal.Signals, prepare: Callable[[], None] | None
) -> None:
    """只给压测端发信号：它要自己去停那套中继，不能靠终端把信号也发给子进程。"""
    process = subprocess.Popen(
        [sys.executable, "-m", "relay.loadtest", "--levels", "2", "--hold-s", "60"],
        env={**os.environ, "TMPDIR": str(scratch)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        preexec_fn=prepare,
    )
    try:
        deadline = time.monotonic() + 30
        while not (up := [log for log in scratch.glob("*/relay.log") if "Uvicorn" in _text(log)]):
            assert process.poll() is None, "压测自己先退出了"
            assert time.monotonic() < deadline, "那套中继没有起来"
            time.sleep(0.05)
        relay_pid = _started_pid(up[0])
        time.sleep(0.5)  # 让它走到加压中途
        process.send_signal(signum)
        output, _ = process.communicate(timeout=60)
    finally:
        process.kill()
        process.wait()
    assert process.returncode == 1
    assert "loadtest_interrupted" in output
    assert "Traceback" not in output
    assert _gone(relay_pid)
    assert os.listdir(scratch) == []


def _text(log: Path) -> str:
    return log.read_text(encoding="utf-8", errors="replace")


def _started_pid(log: Path) -> int:
    found = re.search(r"Started server process \[(\d+)\]", _text(log))
    assert found is not None
    return int(found[1])


async def test_connections_over_the_cap_are_counted_as_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = stack._environment

    def capped(*args: object) -> dict[str, str]:
        return {**real(*args), "RELAY_SSE_MAX_SUBSCRIBERS": "2"}  # type: ignore[arg-type]

    monkeypatch.setattr(stack, "_environment", capped)
    report = await runner.run(Options(levels=(5,), hold_s=1.0))
    assert (report.levels[0].connected, report.levels[0].refused) == (2, 3)


async def _serve_one_request_per_connection(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """每条连接答完一个请求就断开，相当于长连接闲置后被服务端收回。"""
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    writer.close()


async def _serve_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readuntil(b"\r\n\r\n")
    writer.close()


@pytest.mark.parametrize(
    ("handler", "fetched", "failed"),
    [(_serve_one_request_per_connection, 3, 0), (_serve_nothing, 0, 3)],
    ids=["空闲连接被收回时重试", "一直取不到才算失败"],
)
async def test_recycled_connections_are_retried_once(
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]],
    fetched: int,
    failed: int,
) -> None:
    server = await asyncio.start_server(handler, stack.HOST, 0)
    sizes: list[int] = []
    port = server.sockets[0].getsockname()[1]
    pool = FetchPool(stack.HOST, port, size=1, on_fetched=lambda _queued_s, n: sizes.append(n))
    pool.start()
    for _ in range(3):
        pool.submit("/api/blocks/core", "token")
    assert await pool.drain(5)
    await pool.aclose()
    server.close()
    assert (sizes, pool.failed) == ([2] * fetched, failed)
