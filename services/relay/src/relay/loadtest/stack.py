"""临时起一套中继：临时目录、随机端口、随机密钥、事先造好的会话；离开时停掉进程、删掉目录。"""

from __future__ import annotations

import asyncio
import json
import os
import resource
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.logging import get_logger
from relay.credentials import hash_token, new_session_token
from relay.db import Database

__all__ = ["HOST", "MAX_CONNECTIONS", "LoadTestError", "Stack", "log_levels", "running_stack"]

_log = get_logger(__name__)

HOST: Final = "127.0.0.1"
MAX_CONNECTIONS: Final = 20_000
"""本机一个客户端地址的临时端口有限，再多就连不上了。"""
_DEVICES_PER_CODE: Final = 3
_SPARE_FILES: Final = 512
_START_TIMEOUT_S: Final = 30.0
_STOP_TIMEOUT_S: Final = 40.0
"""比中继自己停机的最坏情况长（见 `relay.serve`），到点才强杀。"""
_POLL_S: Final = 0.1
_DAY_MS: Final = 86_400_000
_ENV_PREFIX: Final = "RELAY_"


class LoadTestError(Exception):
    """压测没法继续（已写明原因）。"""


@dataclass(frozen=True, slots=True)
class Stack:
    process: subprocess.Popen[bytes]
    public_port: int
    ingest_port: int
    ingest_secret: str
    tokens: tuple[str, ...]
    log_file: Path

    def ensure_alive(self) -> None:
        """
        Raises:
            LoadTestError: 中继已经退出。
        """
        code = self.process.poll()
        if code is not None:
            events = "、".join(name for name, _ in log_levels(self.log_file).most_common(5))
            raise LoadTestError(f"被测的中继退出了（退出码 {code}；日志里的告警与错误：{events}）")


def log_levels(log_file: Path) -> Counter[str]:
    """日志里告警及以上的事件各有几条。只取事件名，不带上下文。"""
    found: Counter[str] = Counter()
    for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("level") in {"warning", "error", "critical"}:
            found[str(record.get("event"))] += 1
    return found


def _raise_file_limit(connections: int) -> None:
    """每条连接在两个进程里各占一个描述符；子进程继承这里设的上限。

    Raises:
        LoadTestError: 系统允许的上限不够。
    """
    needed = connections + _SPARE_FILES
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft >= needed:
        return
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))
    except (ValueError, OSError) as exc:
        raise LoadTestError(f"描述符上限只有 {soft}，至少要 {needed}：先执行 ulimit -n") from exc


def _free_ports(count: int) -> list[int]:
    """同时占住再一起放开，免得拿到重复的端口。"""
    sockets = [socket.socket() for _ in range(count)]
    try:
        for item in sockets:
            item.bind((HOST, 0))
        return [int(item.getsockname()[1]) for item in sockets]
    finally:
        for item in sockets:
            item.close()


def _environment(
    work: Path, public_port: int, ingest_port: int, connections: int, inherited: Mapping[str, str]
) -> dict[str, str]:
    """本机环境里的 `RELAY_*` 一律不带进去：不能碰到真的库、真的密钥与真的告警渠道。"""
    clean = {k: v for k, v in inherited.items() if not k.upper().startswith(_ENV_PREFIX)}
    return {
        **clean,
        "RELAY_DB_URL": f"sqlite:///{work / 'relay.db'}",
        "RELAY_ARCHIVE_DB_URL": f"sqlite:///{work / 'archive.db'}",
        "RELAY_DATA_DIR": str(work / "data"),
        "RELAY_CODE_PEPPER": secrets.token_hex(32),
        "RELAY_INGEST_SECRET": secrets.token_hex(32),
        "RELAY_COOKIE_SECURE": "false",
        "RELAY_PUBLIC_HOST": HOST,
        "RELAY_PUBLIC_PORT": str(public_port),
        "RELAY_INGEST_HOST": HOST,
        "RELAY_INGEST_PORT": str(ingest_port),
        "RELAY_SSE_MAX_SUBSCRIBERS": str(connections),
        "RELAY_OPS_ENABLED": "false",
    }


def _seed_sessions(db_url: str, count: int, now_ms: int) -> tuple[str, ...]:
    """直接写库造会话，每个码 3 台：经登录接口造的话会被限速挡住。"""
    tokens = tuple(new_session_token() for _ in range(count))
    db = Database(db_url)
    try:
        with db.write() as repo:
            for start in range(0, count, _DEVICES_PER_CODE):
                code = repo.create_code(
                    code_hash=secrets.token_hex(32),
                    label="压测",
                    expires_at=now_ms + _DAY_MS,
                    max_devices=_DEVICES_PER_CODE,
                    note=None,
                    now_ms=now_ms,
                )
                for token in tokens[start : start + _DEVICES_PER_CODE]:
                    repo.create_session(
                        code_id=code.id,
                        token_hash=hash_token(token),
                        now_ms=now_ms,
                        user_agent="loadtest",
                        ip=HOST,
                    )
    finally:
        db.close()
    return tokens


async def _wait_until_up(stack: Stack) -> None:
    """
    Raises:
        LoadTestError: 进程退出了，或超时还没开始监听。
    """
    deadline = time.monotonic() + _START_TIMEOUT_S
    for port in (stack.public_port, stack.ingest_port):
        while True:
            stack.ensure_alive()
            try:
                _, writer = await asyncio.open_connection(HOST, port)
            except OSError as exc:
                if time.monotonic() > deadline:
                    raise LoadTestError("被测的中继没有按时开始监听") from exc
                await asyncio.sleep(_POLL_S)
            else:
                writer.close()
                break


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
    try:
        process.wait(_STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _log.warning("loadtest_relay_killed", waited_s=_STOP_TIMEOUT_S)
        process.kill()
        process.wait()


@asynccontextmanager
async def running_stack(connections: int) -> AsyncIterator[Stack]:
    """
    Raises:
        LoadTestError: 描述符上限不够，或中继起不来。
    """
    _raise_file_limit(connections)
    # 路径只在这台机器上有意义，不打日志。
    with tempfile.TemporaryDirectory(prefix="relay-loadtest-") as name:
        work = Path(name)
        public_port, ingest_port = _free_ports(2)
        env = _environment(work, public_port, ingest_port, connections, os.environ)
        tokens = _seed_sessions(env["RELAY_DB_URL"], connections, int(time.time() * 1000))
        log_file = work / "relay.log"
        with log_file.open("wb") as log:
            process = subprocess.Popen(  # noqa: ASYNC220  启动只要一瞬间
                [sys.executable, "-m", "relay", "serve"],
                env=env,
                cwd=work,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        stack = Stack(
            process, public_port, ingest_port, env["RELAY_INGEST_SECRET"], tokens, log_file
        )
        try:
            await _wait_until_up(stack)
            _log.info("loadtest_stack_up", pid=process.pid, sessions=len(tokens))
            yield stack
        finally:
            _stop(process)
            _log.info("loadtest_stack_down", exit_code=process.returncode)
