"""真实进程：`python -m relay serve` 起三个端口，带着打开的事件流收到 SIGTERM 后收尾再退出。

要绑定 127.0.0.1 的 20000–20099 端口；环境不允许监听时自动跳过。
"""

from __future__ import annotations

import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from relay.serve import SHUTDOWN_GRACE_S
from relay.testing import INGEST_SECRET, PEPPER, fixture_bytes, signed_headers

HOST = "127.0.0.1"
PORTS = range(20_000, 20_100)
ADMIN_TOKEN = "unit-test-admin-token-not-a-real-one"
START_TIMEOUT_S = 20
STOP_TIMEOUT_S = 15


@dataclass(frozen=True)
class Stack:
    process: subprocess.Popen[bytes]
    env: dict[str, str]
    bases: tuple[str, ...]  # 公开、写入口、管理
    archive_file: Path
    log_file: Path


def _free_ports(count: int) -> list[int]:
    found: list[int] = []
    for port in PORTS:
        with socket.socket() as s:
            try:
                s.bind((HOST, port))
            except PermissionError as exc:  # 沙箱禁止绑定本地端口
                pytest.skip(f"本机不允许绑定端口: {exc}")
            except OSError:
                continue
        found.append(port)
        if len(found) == count:
            return found
    pytest.skip(f"{PORTS} 里没有足够的空闲端口")


def _env(work: Path, public: int, ingest: int, admin: int) -> dict[str, str]:
    inherited = {k: v for k, v in os.environ.items() if not k.upper().startswith("RELAY_")}
    return {
        **inherited,
        "RELAY_DB_URL": f"sqlite:///{work / 'relay.db'}",
        "RELAY_ARCHIVE_DB_URL": f"sqlite:///{work / 'archive.db'}",
        "RELAY_DATA_DIR": str(work / "data"),
        "RELAY_CODE_PEPPER": PEPPER,
        "RELAY_INGEST_SECRET": INGEST_SECRET,
        "RELAY_ADMIN_TOKEN": ADMIN_TOKEN,
        "RELAY_COOKIE_SECURE": "false",
        "RELAY_PUBLIC_HOST": HOST,
        "RELAY_PUBLIC_PORT": str(public),
        "RELAY_INGEST_PORT": str(ingest),
        "RELAY_ADMIN_PORT": str(admin),
    }


def _is_up(url: str) -> bool:
    try:
        httpx.get(url, trust_env=False, timeout=1)
    except httpx.HTTPError:
        return False
    return True


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    public, ingest, admin = _free_ports(3)
    env = _env(tmp_path, public, ingest, admin)
    log_file = tmp_path / "relay.log"
    with log_file.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "relay", "serve"], env=env, cwd=tmp_path, stdout=log, stderr=log
        )
    bases = tuple(f"http://{HOST}:{port}" for port in (public, ingest, admin))
    try:
        deadline = time.monotonic() + START_TIMEOUT_S
        while not all(_is_up(f"{base}/healthz") for base in bases):
            assert process.poll() is None, log_file.read_text()
            assert time.monotonic() < deadline, log_file.read_text()
            time.sleep(0.1)
        yield Stack(process, env, bases, tmp_path / "archive.db", log_file)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(5)


def _issue_code(stack: Stack) -> str:
    options = ("--label", "测试", "--days", "1", "--devices", "1")
    created = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "relay", "admin", "codes", "create", *options],
        env=stack.env,
        capture_output=True,
        text=True,
        check=True,
    )
    return created.stdout.strip()


def test_sigterm_with_an_open_stream_still_finishes_the_archive(stack: Stack) -> None:
    body = fixture_bytes("core")
    public, ingest, admin = stack.bases
    with httpx.Client(trust_env=False, timeout=10) as client:
        for base in (public, ingest):
            assert client.get(f"{base}/admin/api/codes").status_code == 404
        assert client.get(f"{admin}/admin/api/codes").status_code == 401

        login = client.post(f"{public}/api/auth/login", json={"code": _issue_code(stack)})
        assert login.status_code == 204
        with client.stream("GET", f"{public}/api/stream") as events:
            chunks = events.iter_raw()  # 要一直拿着：生成器被回收会顺带断开连接
            assert next(chunks).startswith(b": connected")
            headers = signed_headers("core", body, int(time.time() * 1000))
            pushed = client.post(f"{ingest}/ingest/blocks/core", content=body, headers=headers)
            assert pushed.status_code == 200, pushed.text
            asked = time.monotonic()
            stack.process.send_signal(signal.SIGTERM)
            assert b"event: " in b"".join(chunks)  # 服务端正常收尾，而不是突然断线
            assert stack.process.wait(STOP_TIMEOUT_S) == -signal.SIGTERM, stack.log_file.read_text()
            assert time.monotonic() - asked >= SHUTDOWN_GRACE_S  # 事件流确实一直开到了上限

    with closing(sqlite3.connect(stack.archive_file)) as conn:
        assert conn.execute("SELECT block FROM block_history").fetchall() == [("core",)]
    log = stack.log_file.read_text()
    order = [log.index(e) for e in ("serve_cleaning_up", "admin_closed", "archive_closed")]
    assert order == sorted(order)
    assert log.index("serve_stopped") > order[-1]
    assert log.count("response_cut_at_shutdown") == 1
    assert "Traceback" not in log
