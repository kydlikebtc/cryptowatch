"""发布器（P0 规格 4.4、P1 规格第 4 节）：签名后 POST 到中继写入口。

- 块：`POST {RELAY_INGEST_URL}/ingest/blocks/{name}`，请求体是 `contract.dump_envelope` 的字节。
- 实时价：`POST {RELAY_INGEST_URL}/ingest/price`，请求体是 `PriceTick` 的规范 JSON，
  签名用的 block 名固定 `price`。

头 `X-Timestamp`（秒）与 `X-Signature`（`common.signing.sign`）。
块发布遇到网络错误、5xx、429 会按指数退避重试；其余 4xx（签名 / 校验被拒）重试也没用，直接放弃。
任何失败都只记日志并返回 False，不抛异常——发布失败不能影响下一轮计算。

块的成功 / 重试 / 放弃次数另外累计在 `Publisher.counts`（近一小时滚动），各服务写进状态文件。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import httpx

from common.clock import Clock
from common.logging import get_logger
from common.signing import sign
from contract import BlockEnvelope, PriceTick, canonical_json, dump_envelope
from publish.counts import HourlyCounts

__all__ = ["PRICE_BLOCK", "PRICE_PATH", "PublishConfig", "Publisher", "Sleep"]

_log = get_logger(__name__)

PRICE_BLOCK: Final = "price"
"""实时价签名用的 block 名（规格第 4 节）。"""
PRICE_PATH: Final = "/ingest/price"
_BLOCKS_PATH: Final = "/ingest/blocks"

_RETRYABLE_STATUS: Final = frozenset({408, 425, 429})
_SERVER_ERROR_MIN: Final = 500
_OK_MIN: Final = 200
_OK_MAX: Final = 300
_MS_PER_S: Final = 1000
_DETAIL_CHARS: Final = 200

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PublishConfig:
    """发布参数。`secret` 不进 repr，避免被日志带出。

    Attributes:
        base_url: 中继写入口根地址（`RELAY_INGEST_URL`），末尾斜杠可有可无。
        secret: HMAC 密钥（`RELAY_INGEST_SECRET`）。
        retries: 块发布在首次尝试之外的重试次数。
        backoff_s: 第一次重试前的等待秒数，之后每次翻倍。
    """

    base_url: str
    secret: str = field(repr=False)
    retries: int
    backoff_s: float

    def __post_init__(self) -> None:
        if not self.secret:
            raise ValueError("secret 不能为空")
        if self.retries < 0:
            raise ValueError(f"retries 不能为负数: {self.retries}")
        if self.backoff_s < 0:
            raise ValueError(f"backoff_s 不能为负数: {self.backoff_s}")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError(f"base_url 必须以 http:// 或 https:// 开头: {self.base_url!r}")


@dataclass(frozen=True, slots=True)
class _Attempt:
    """一次发布尝试的结果；`detail` 是中继返回的响应体片段（含 `{error: ...}` 错误码）。"""

    ok: bool
    retryable: bool
    outcome: str
    url: str
    ts_s: int
    detail: str = ""


def _is_retryable(status: int) -> bool:
    return status >= _SERVER_ERROR_MIN or status in _RETRYABLE_STATUS


class Publisher:
    """带签名与重试的发布器。"""

    def __init__(
        self,
        client: httpx.AsyncClient,
        cfg: PublishConfig,
        clock: Clock,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self._cfg = cfg
        self._clock = clock
        self._sleep = sleep
        self.counts = HourlyCounts(clock)

    def _url(self, path: str) -> str:
        return f"{self._cfg.base_url.rstrip('/')}{path}"

    async def _attempt(self, block: str, body: bytes, url: str) -> _Attempt:
        """发一次；每次重新取时间戳并签名，避免超出中继的时间窗。"""
        ts_s = self._clock.now_ms() // _MS_PER_S
        headers = {
            "Content-Type": "application/json",
            "X-Timestamp": str(ts_s),
            "X-Signature": sign(self._cfg.secret, ts_s, block, body),
        }
        try:
            response = await self._client.post(url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            return _Attempt(False, True, type(exc).__name__, url, ts_s, str(exc)[:_DETAIL_CHARS])
        status = response.status_code
        if _OK_MIN <= status < _OK_MAX:
            return _Attempt(True, False, f"http_{status}", url, ts_s)
        # 中继的错误码（bad_signature / hash_mismatch / invalid_envelope / replayed…）在响应体里：
        # 不带上它，发布侧的日志分不清是密钥不一致、时钟偏差还是契约版本不一致。
        detail = response.text[:_DETAIL_CHARS]
        return _Attempt(False, _is_retryable(status), f"http_{status}", url, ts_s, detail)

    async def publish(self, envelope: BlockEnvelope[Any]) -> bool:
        """发布一个信封；成功返回 True，重试耗尽或被拒返回 False。不抛异常。"""
        try:
            ok = await self._publish(envelope)
        except asyncio.CancelledError:  # 调用方到点取消：这个块同样没发出去
            self.counts.add("gave_up")
            raise
        self.counts.add("ok" if ok else "gave_up")
        return ok

    async def _publish(self, envelope: BlockEnvelope[Any]) -> bool:
        block = envelope.block
        log = _log.bind(block=block, content_hash=envelope.content_hash)
        url = self._url(f"{_BLOCKS_PATH}/{block}")
        try:
            body = dump_envelope(envelope)
            attempts = self._cfg.retries + 1
            for attempt in range(1, attempts + 1):
                result = await self._attempt(block, body, url)
                if result.ok:
                    log.info(
                        "publish_ok", attempt=attempt, body_bytes=len(body), outcome=result.outcome
                    )
                    return True
                will_retry = result.retryable and attempt < attempts
                log.warning(
                    "publish_attempt_failed",
                    attempt=attempt,
                    outcome=result.outcome,
                    detail=result.detail,
                    url=result.url,
                    ts_s=result.ts_s,
                    generated_ms=envelope.generated_ms,
                    will_retry=will_retry,
                )
                if not will_retry:
                    break
                self.counts.add("retry")
                await self._sleep(self._cfg.backoff_s * 2 ** (attempt - 1))
        except Exception:  # 发布器的任何故障都不许影响下一轮计算
            log.exception("publish_crashed")
            return False
        log.error(
            "publish_gave_up",
            attempts=attempt,
            body_bytes=len(body),
            outcome=result.outcome,
            detail=result.detail,
            url=result.url,
        )
        return False

    async def publish_all(self, envelopes: Sequence[BlockEnvelope[Any]]) -> bool:
        """依次发布；某个失败不影响后面的，全部成功才返回 True。"""
        results = [await self.publish(envelope) for envelope in envelopes]
        return all(results)

    async def publish_price(self, tick: PriceTick) -> bool:
        """推送一条实时价；成功返回 True。只发一次、不重试、不抛异常。

        调用方负责节流（规格：每秒最多一次）。成功只记 debug 日志，失败记 warning。
        """
        log = _log.bind(block=PRICE_BLOCK, symbol=tick.symbol)
        try:
            body = canonical_json(tick).encode("utf-8")
            result = await self._attempt(PRICE_BLOCK, body, self._url(PRICE_PATH))
        except Exception:  # 推价失败不许影响行情主循环
            log.exception("publish_price_crashed")
            return False
        if result.ok:
            log.debug("publish_price_ok", ts_ms=tick.ts_ms, outcome=result.outcome)
            return True
        log.warning(
            "publish_price_failed",
            outcome=result.outcome,
            detail=result.detail,
            url=result.url,
            ts_s=result.ts_s,
            ts_ms=tick.ts_ms,
        )
        return False
