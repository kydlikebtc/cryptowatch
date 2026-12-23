"""测试支持：可推进的时钟、发码 / 登录 / 签名推送的小工具、流式 ASGI 客户端。

只给测试与本地联调用，生产代码不许导入本模块。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from common.signing import sign
from contract import PriceTick, canonical_json
from relay import admin_ops
from relay.config import Settings
from relay.models import SubscriptionCode
from relay.prices import PRICE_BLOCK
from relay.runtime import Runtime

PEPPER = "unit-test-pepper-not-a-real-secret"
INGEST_SECRET = "unit-test-ingest-secret-not-real"  # noqa: S105
BASE_URL = "https://relay.test"
START_MS = 1_800_000_000_000
DAY_MS = 86_400_000
_FIXTURE_SUBDIR = Path("tests") / "fixtures" / "contract"
PRICE_PATH = "/ingest/price"

SettingsFactory = Callable[..., Settings]
ClientFactory = Callable[..., httpx.AsyncClient]


def fixture_dir() -> Path:
    """仓库根的契约样例目录（从本文件向上找）。"""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / _FIXTURE_SUBDIR
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(f"找不到 {_FIXTURE_SUBDIR}")


class MutableClock:
    """测试时钟：可原地推进（生产代码只依赖 `now_ms()`）。"""

    def __init__(self, ms: int = START_MS) -> None:
        self._ms = ms

    def now_ms(self) -> int:
        return self._ms

    def advance(self, *, s: float = 0, ms: int = 0) -> None:
        self._ms += int(s * 1000) + ms


@dataclass(frozen=True)
class IssuedCode:
    plaintext: str
    record: SubscriptionCode


def issue_code(
    runtime: Runtime, *, label: str = "测试用户", days: int = 30, devices: int = 3
) -> IssuedCode:
    created = admin_ops.create_codes(
        runtime.db,
        runtime.settings,
        runtime.clock,
        label=label,
        days=days,
        devices=devices,
        count=1,
        note=None,
    )
    return IssuedCode(created[0].plaintext, created[0].record)


async def login(client: httpx.AsyncClient, code: str) -> httpx.Response:
    return await client.post("/api/auth/login", json={"code": code})


def fixture_bytes(name: str) -> bytes:
    return (fixture_dir() / f"{name}.envelope.json").read_bytes()


def signed_headers(
    block: str, body: bytes, now_ms: int, *, secret: str = INGEST_SECRET, skew_s: int = 0
) -> dict[str, str]:
    ts_s = now_ms // 1000 + skew_s
    return {
        "X-Timestamp": str(ts_s),
        "X-Signature": sign(secret, ts_s, block, body),
        "Content-Type": "application/json",
    }


async def push_block(
    ingest_client: httpx.AsyncClient, clock: MutableClock, name: str, body: bytes | None = None
) -> httpx.Response:
    payload = fixture_bytes(name) if body is None else body
    return await ingest_client.post(
        f"/ingest/blocks/{name}",
        content=payload,
        headers=signed_headers(name, payload, clock.now_ms()),
    )


def price_body(symbol: str = "BTC", price: float = 97_412.5, ts_ms: int = START_MS) -> bytes:
    """一条实时价的规范 JSON（与发布器 `publish_price` 的请求体一致）。"""
    return canonical_json(PriceTick(symbol=symbol, price=price, ts_ms=ts_ms)).encode("utf-8")


async def push_price(
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    body: bytes | None = None,
    *,
    skew_s: int = 0,
) -> httpx.Response:
    """带签名推一条实时价；不给 body 时用「当前时刻」的样例价。"""
    payload = price_body(ts_ms=clock.now_ms()) if body is None else body
    return await ingest_client.post(
        PRICE_PATH,
        content=payload,
        headers=signed_headers(PRICE_BLOCK, payload, clock.now_ms(), skew_s=skew_s),
    )


class AsgiStream:
    def __init__(
        self,
        app: Any,
        path: str,
        headers: dict[str, str] | None = None,
        *,
        query: str = "",
    ) -> None:
        self._app = app
        self._scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode("latin-1"),
            "root_path": "",
            "headers": [
                (k.lower().encode("latin-1"), v.encode("latin-1"))
                for k, v in {"host": "relay.test", **(headers or {})}.items()
            ],
            "client": ("203.0.113.10", 50000),
            "server": ("relay.test", 443),
        }
        self._disconnect = asyncio.Event()
        self._request_sent = False
        self._messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.status: int | None = None
        self.headers: dict[str, str] = {}

    async def _receive(self) -> dict[str, Any]:
        if not self._request_sent:
            self._request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._disconnect.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        await self._messages.put(message)

    async def __aenter__(self) -> AsgiStream:
        self._task = asyncio.create_task(self._app(self._scope, self._receive, self._send))
        start = await asyncio.wait_for(self._messages.get(), timeout=5)
        if start["type"] != "http.response.start":
            raise AssertionError(f"意外的首条 ASGI 消息: {start}")
        self.status = start["status"]
        self.headers = {k.decode(): v.decode() for k, v in start["headers"]}
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.disconnect()

    async def next_chunk(self, wait_s: float = 5) -> bytes | None:
        """下一段响应体；流正常结束返回 None。"""
        message = await asyncio.wait_for(self._messages.get(), timeout=wait_s)
        if message["type"] != "http.response.body":
            raise AssertionError(f"意外的 ASGI 消息: {message}")
        if not message.get("more_body", False) and not message.get("body"):
            return None
        return bytes(message["body"])

    async def next_event(self, wait_s: float = 5) -> dict[str, str]:
        """下一条 SSE 事件（跳过注释），解析成 {field: value}。"""
        while True:
            chunk = await self.next_chunk(wait_s)
            if chunk is None:
                raise AssertionError("流提前结束")
            fields = dict(
                line.split(": ", 1) for line in chunk.decode().strip().split("\n") if ": " in line
            )
            fields.pop("", None)
            if "event" in fields:
                return fields

    async def disconnect(self) -> None:
        self._disconnect.set()
        if self._task is not None:
            await asyncio.wait_for(self._task, timeout=5)
            self._task = None
