"""写入口（规格 5.2）：只接受计算节点带签名的块推送，不对公网开放。

实时价 `POST /ingest/price` 的处理在 `relay.priceingest`，这里只负责挂路由。

校验顺序：来源 IP 白名单 → 块名 → 请求体大小 → 签名与时间窗 → 契约模型与 content_hash
→ 防重放（已接受过的签名不能再次改变块）。通过后先原子落盘、再换内存、最后广播，
并把有变化的块旁路通知给 `runtime.observers`（在后台线程里，不影响写入响应）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from common.logging import get_logger
from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    ContentHashMismatchError,
    ContractError,
    parse_envelope,
)
from relay.blocks import BlockStoreError, StoredBlock
from relay.broadcast import BlockEvent
from relay.hooks import BlockNotifier, RejectionCounterMiddleware
from relay.httpkit import ApiError, install_error_handlers, install_middleware, read_body_limited
from relay.ingestauth import check_signature, check_source_ip
from relay.priceingest import PRICE_PATH, ingest_price
from relay.runtime import Runtime, get_default_runtime

_log = get_logger(__name__)
_MS: Final = 1000


def _parse(name: str, body: bytes, peer: str) -> BlockEnvelope[Any]:
    try:
        return parse_envelope(name, body)
    except ContentHashMismatchError as exc:
        _log.warning("ingest_rejected", reason="hash_mismatch", block=name, peer=peer)
        raise ApiError(422, "hash_mismatch") from exc
    except ContractError as exc:
        _log.warning(
            "ingest_rejected", reason="invalid_envelope", block=name, peer=peer, error=str(exc)
        )
        raise ApiError(422, "invalid_envelope") from exc


async def _store_and_broadcast(runtime: Runtime, block: StoredBlock, signature: str) -> int | None:
    """落盘 + 广播，返回送达了多少个订阅者。

    内容与生成时刻都没变（发布器重试）时什么都不做，返回 None。

    Raises:
        ApiError: 409 replayed——这个签名已经被接受过，而它现在会改变当前的块（旧请求被重放）。
    """
    current = runtime.blocks.get(block.name)
    if (
        current is not None
        and current.content_hash == block.content_hash
        and current.generated_ms == block.generated_ms
    ):
        return None
    now_ms = runtime.clock.now_ms()
    if runtime.replay_guard.seen(signature, now_ms):
        _log.warning(
            "ingest_rejected",
            reason="replayed",
            block=block.name,
            incoming_ms=block.generated_ms,
            current_ms=None if current is None else current.generated_ms,
        )
        raise ApiError(409, "replayed")
    if current is not None and block.generated_ms < current.generated_ms:
        _log.warning(
            "ingest_generated_ms_went_backwards",
            block=block.name,
            previous_ms=current.generated_ms,
            incoming_ms=block.generated_ms,
        )
    try:
        await asyncio.to_thread(runtime.blocks.put, block)
    except BlockStoreError as exc:
        raise ApiError(500, "storage_failed") from exc
    runtime.replay_guard.remember(signature, now_ms)
    event = BlockEvent(block.name, block.content_hash, block.generated_ms)
    return runtime.broadcaster.publish(event)


async def ingest_block(name: str, request: Request) -> JSONResponse:
    started = time.perf_counter()
    runtime: Runtime = request.app.state.runtime
    peer = check_source_ip(request, runtime, name)
    if name not in BLOCK_SPECS:
        _log.warning("ingest_rejected", reason="unknown_block", block=name, peer=peer)
        raise ApiError(404, "unknown_block")
    body = await read_body_limited(request, runtime.settings.ingest_max_body_bytes)
    signature = check_signature(request, runtime, name, body, peer)
    envelope = _parse(name, body, peer)
    block = StoredBlock.from_envelope(envelope, runtime.clock.now_ms())
    delivered = await _store_and_broadcast(runtime, block, signature)
    runtime.ingest_stats.accept(name, runtime.clock.now_ms())
    if delivered is not None:
        notifier: BlockNotifier = request.app.state.block_notifier
        notifier.notify(block)
    # 一次收块只留这一条：落盘与广播各自的明细是 debug，成功的请求也不打访问日志。
    _log.info(
        "ingest_accepted",
        block=name,
        content_hash=block.content_hash,
        generated_ms=block.generated_ms,
        bytes=len(body),
        changed=delivered is not None,
        delivered=delivered or 0,
        elapsed_ms=round((time.perf_counter() - started) * _MS, 1),
    )
    return JSONResponse({"ok": True, "block": name, "content_hash": block.content_hash})


async def healthz() -> dict[str, bool]:
    return {"ok": True}


def create_ingest_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="relay-ingest", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.state.block_notifier = BlockNotifier(runtime.observers)
    install_error_handlers(app)
    install_middleware(
        app, hsts_max_age_s=runtime.settings.hsts_max_age_s, csp=runtime.settings.csp
    )
    app.add_middleware(  # 最外层
        RejectionCounterMiddleware, stats=runtime.ingest_stats, clock=runtime.clock
    )
    app.add_api_route("/ingest/blocks/{name}", ingest_block, methods=["POST"])
    app.add_api_route(PRICE_PATH, ingest_price, methods=["POST"])
    app.add_api_route("/healthz", healthz, methods=["GET"])
    return app


_apps: dict[str, FastAPI] = {}


def __getattr__(name: str) -> FastAPI:
    """惰性的模块级 `app`，与 `relay.public.app` 共用同一个默认运行时。"""
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    runtime = get_default_runtime()
    cached = _apps.get(name)
    if cached is None or cached.state.runtime is not runtime:
        cached = create_ingest_app(runtime)
        _apps[name] = cached
    return cached
