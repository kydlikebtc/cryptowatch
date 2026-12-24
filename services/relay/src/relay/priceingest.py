"""实时价写入口 `POST /ingest/price`（P1 规格第 4 节）。

与块推送共用同一套来源校验（IP 白名单 → 请求体大小 → HMAC 签名与时间窗，block 名固定 `price`），
请求体按契约的 `PriceTick` 校验。价格只进内存、不落盘；防重放用单独的、按时间窗清理的缓存，
不占块的防重放名额。除签名去重外，行情时刻比当前最新价更早的一律忽略，重放无法把价格改回旧值。
"""

from __future__ import annotations

from typing import Final

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from common.logging import get_logger
from contract import PriceTick
from relay.httpkit import ApiError, read_body_limited
from relay.ingestauth import check_signature, check_source_ip
from relay.prices import PRICE_BLOCK, PriceBoardFullError, PriceUpdate
from relay.runtime import Runtime

__all__ = ["PRICE_PATH", "ingest_price"]

_log = get_logger(__name__)

PRICE_PATH: Final = "/ingest/price"
_MS: Final = 1000


def _parse(body: bytes, peer: str) -> PriceTick:
    try:
        return PriceTick.model_validate_json(body)
    except ValidationError as exc:
        _log.warning(
            "price_rejected",
            reason="invalid_price",
            peer=peer,
            body_bytes=len(body),
            errors=[
                {"loc": list(e["loc"]), "type": e["type"]}
                for e in exc.errors(include_input=False, include_url=False, include_context=False)
            ],
        )
        raise ApiError(422, "invalid_price") from exc


def _check_not_future(tick: PriceTick, runtime: Runtime, now_ms: int, peer: str) -> None:
    """行情时刻不能超前本机时钟一个时间窗以上：否则它会一直挡住之后所有「更早」的真实价格。"""
    ahead_ms = tick.ts_ms - now_ms
    if ahead_ms > runtime.settings.ingest_window_s * _MS:
        _log.warning(
            "price_rejected",
            reason="ts_in_future",
            peer=peer,
            symbol=tick.symbol,
            ts_ms=tick.ts_ms,
            ahead_ms=ahead_ms,
        )
        raise ApiError(422, "invalid_price")


def _apply(runtime: Runtime, tick: PriceTick, signature: str, now_ms: int, peer: str) -> bool:
    """去重、登记签名、更新内存、广播。返回最新价是否变了。

    Raises:
        ApiError: 409 replayed（用过的签名又来了，且它不是当前最新价的原样重发）；
            422 symbol_limit（标的数量超限）。
    """
    if runtime.prices.get(tick.symbol) == tick:
        return False  # 原样重发：什么都不做
    if runtime.price_replay_guard.seen(signature, now_ms):
        _log.warning(
            "price_rejected", reason="replayed", peer=peer, symbol=tick.symbol, ts_ms=tick.ts_ms
        )
        raise ApiError(409, "replayed")
    try:
        update = runtime.prices.offer(tick)
    except PriceBoardFullError as exc:
        _log.warning(
            "price_rejected",
            reason="symbol_limit",
            peer=peer,
            symbol=tick.symbol,
            max_symbols=runtime.settings.price_max_symbols,
        )
        raise ApiError(422, "symbol_limit") from exc
    runtime.price_replay_guard.remember(signature, now_ms)
    if update is not PriceUpdate.ACCEPTED:
        current = runtime.prices.get(tick.symbol)
        _log.info(
            "price_ignored",
            reason=update.value,
            symbol=tick.symbol,
            ts_ms=tick.ts_ms,
            current_ts_ms=None if current is None else current.ts_ms,
        )
        return False
    delivered = runtime.broadcaster.publish_price(tick)
    _log.debug(
        "price_accepted",
        symbol=tick.symbol,
        price=tick.price,
        ts_ms=tick.ts_ms,
        lag_ms=now_ms - tick.ts_ms,
        delivered=delivered,
    )
    return True


def _log_summary(runtime: Runtime, tick: PriceTick, now_ms: int) -> None:
    accepted = runtime.prices.take_summary(
        now_ms=now_ms, interval_ms=runtime.settings.price_log_interval_s * _MS
    )
    if accepted is None:
        return
    _log.info(
        "price_ingest_summary",
        accepted=accepted,
        symbols=len(runtime.prices),
        last_symbol=tick.symbol,
        last_ts_ms=tick.ts_ms,
        lag_ms=now_ms - tick.ts_ms,
        replay_cache=len(runtime.price_replay_guard),
        subscribers=runtime.broadcaster.subscriber_count,
    )


async def ingest_price(request: Request) -> JSONResponse:
    runtime: Runtime = request.app.state.runtime
    peer = check_source_ip(request, runtime, PRICE_BLOCK)
    body = await read_body_limited(request, runtime.settings.price_max_body_bytes)
    signature = check_signature(request, runtime, PRICE_BLOCK, body, peer)
    tick = _parse(body, peer)
    now_ms = runtime.clock.now_ms()
    _check_not_future(tick, runtime, now_ms, peer)
    changed = _apply(runtime, tick, signature, now_ms, peer)
    runtime.ingest_stats.accept(PRICE_BLOCK, now_ms)
    _log_summary(runtime, tick, now_ms)
    return JSONResponse(
        {"ok": True, "block": PRICE_BLOCK, "symbol": tick.symbol, "changed": changed}
    )
