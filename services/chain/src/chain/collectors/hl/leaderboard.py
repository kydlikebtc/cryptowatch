"""`HlLeaderboardSource` 的实现：官方前端使用的排行榜静态文件（未文档化，规格 2.1）。

2026-12-23 实测：约 40 MB、不压缩、约每小时更新一次；响应头带 `ETag` 与 `Last-Modified`，
`If-None-Match` 与 `If-Modified-Since` 未变化时都返回 304；支持 `Range`。不计 info 接口的权重。
路径与格式可能随时变，靠冒烟检查与健康状态发现。
"""

from __future__ import annotations

import asyncio
import codecs
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Final

import httpx

from chain.collectors.hl.leaderboard_parse import LeaderRowScanner
from chain.domain import SRC_HL_LEADERBOARD, HlLeaderRow, LeaderboardResult, SourceHealth
from common.clock import Clock
from common.logging import get_logger
from netkit import (
    CollectorError,
    HealthTracker,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    RetryPolicy,
)

__all__ = ["DEFAULT_LEADERBOARD_URL", "HlLeaderboardClient"]

_log = get_logger(__name__).bind(source=SRC_HL_LEADERBOARD)

DEFAULT_LEADERBOARD_URL: Final = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
_MAX_BAD_RATIO: Final = 0.02
"""坏行占比超过它就算整份失败：多半是格式变了，而不是个别脏数据。"""
_SAMPLE_BYTES: Final = 65_536
_ETAG_PREFIXES: Final = ('"', 'W/"')
_RATE_LIMITED: Final = frozenset({429, 418})
_SERVER_ERROR_MIN: Final = 500
_MS_PER_S: Final = 1000


class _TransientError(Exception):
    """可以重试的失败。"""

    def __init__(self, reason: str, *, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


class HlLeaderboardClient:
    """条件请求 + 流式解析；一个实例同一时间只跑一次 `fetch`。"""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        policy: RetryPolicy,
        health: HealthTracker,
        clock: Clock,
        url: str = DEFAULT_LEADERBOARD_URL,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._client = client
        self._policy = policy
        self._health = health
        self._clock = clock
        self._url = url
        self._sleep = sleep
        self._rng = rng

    def health(self) -> SourceHealth:
        """见 `HlLeaderboardSource.health`。"""
        return self._health.snapshot(now_ms=self._clock.now_ms())

    async def aclose(self) -> None:
        """关闭连接池；可重复调用。"""
        await self._client.aclose()

    async def fetch(self, validator: str | None) -> LeaderboardResult:
        """见 `HlLeaderboardSource.fetch`。网络错误与 5xx 按退避重试，格式错误不重试。"""
        started = time.perf_counter()
        try:
            result = await self._with_retry(lambda: self._fetch_once(validator))
        except CollectorError as exc:
            self._health.record_failure(str(exc))
            _log.error("hl_leaderboard_failed", error=str(exc))
            raise
        latency_ms = int((time.perf_counter() - started) * _MS_PER_S)
        self._health.record_ok(now_ms=self._clock.now_ms(), latency_ms=latency_ms)
        _log.info(
            "hl_leaderboard_fetched",
            not_modified=result.not_modified,
            rows=len(result.rows),
            conditional=validator is not None,
            has_validator=result.validator is not None,
            latency_ms=latency_ms,
        )
        return result

    async def sample(self) -> tuple[HlLeaderRow, ...]:
        """只取文件开头一小段并解析，供冒烟检查用；不影响健康统计。"""
        headers = {"Range": f"bytes=0-{_SAMPLE_BYTES - 1}"}

        async def _once() -> tuple[HlLeaderRow, ...]:
            scanner = LeaderRowScanner()
            rows: list[HlLeaderRow] = []
            async with self._client.stream("GET", self._url, headers=headers) as response:
                _check_status(response)
                async for chunk in _texts(response):
                    rows = [*rows, *scanner.feed(chunk)]
                    if rows:  # 服务端不支持 Range 时会给整份：拿到几行就够了
                        break
            if not rows:
                raise ResponseFormatError(f"排行榜: 开头没有可解析的行 {list(scanner.errors)}")
            return tuple(rows)

        return await self._with_retry(_once)

    async def _with_retry[T](self, attempt: Callable[[], Awaitable[T]]) -> T:
        for index in range(self._policy.max_retries + 1):
            try:
                return await attempt()
            except httpx.HTTPError as exc:
                failure = _TransientError(f"网络错误: {type(exc).__name__}")
            except _TransientError as exc:
                failure = exc
            if index >= self._policy.max_retries:
                raise _exhausted(failure, self._url, index + 1)
            delay = self._policy.backoff_s(index, rand=self._rng())
            _log.warning(
                "hl_leaderboard_retry",
                attempt=index + 1,
                status=failure.status,
                reason=failure.reason,
                delay_s=round(delay, 3),
            )
            await self._sleep(delay)
        raise AssertionError("unreachable: 重试循环必然以返回或抛出结束")  # pragma: no cover

    async def _fetch_once(self, validator: str | None) -> LeaderboardResult:
        async with self._client.stream(
            "GET", self._url, headers=_conditional(validator)
        ) as response:
            if response.status_code == httpx.codes.NOT_MODIFIED:
                return LeaderboardResult((), validator, not_modified=True)
            _check_status(response)
            rows = await _read_rows(response)
            return LeaderboardResult(rows, _validator_of(response), not_modified=False)


async def _read_rows(response: httpx.Response) -> tuple[HlLeaderRow, ...]:
    scanner = LeaderRowScanner()
    rows: list[HlLeaderRow] = []
    async for chunk in _texts(response):
        rows.extend(scanner.feed(chunk))
    scanner.close()
    total = scanner.ok_rows + scanner.bad_rows
    if scanner.bad_rows:
        _log.warning(
            "hl_leaderboard_bad_rows",
            bad=scanner.bad_rows,
            total=total,
            samples=list(scanner.errors),
        )
    if scanner.bad_rows > total * _MAX_BAD_RATIO or not rows:
        raise ResponseFormatError(
            f"排行榜: {total} 行里有 {scanner.bad_rows} 行无法解析 {list(scanner.errors)}"
        )
    return tuple(rows)


async def _texts(response: httpx.Response) -> AsyncIterator[str]:
    """按 UTF-8 增量解码：多字节字符可能被切在两块之间。"""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    async for data in response.aiter_bytes():
        yield decoder.decode(data)


def _conditional(validator: str | None) -> Mapping[str, str]:
    """校验值带引号的是 ETag，否则是 Last-Modified 的时间串。"""
    if validator is None:
        return {}
    name = "If-None-Match" if validator.startswith(_ETAG_PREFIXES) else "If-Modified-Since"
    return {name: validator}


def _validator_of(response: httpx.Response) -> str | None:
    value = response.headers.get("ETag") or response.headers.get("Last-Modified")
    return str(value) if value else None


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status in _RATE_LIMITED or status >= _SERVER_ERROR_MIN:
        raise _TransientError(f"HTTP {status}", status=status)
    if not response.is_success:
        path = response.url.path
        raise HttpStatusError(
            f"{path} HTTP {status}: 请求被拒绝", path=path, status=status, body=""
        )


def _exhausted(failure: _TransientError, url: str, attempts: int) -> HttpRequestError:
    path = httpx.URL(url).path
    message = f"{path} {failure.reason}（已尝试 {attempts} 次）"
    if failure.status in _RATE_LIMITED:
        return RateLimitedError(
            message, path=path, attempts=attempts, status=failure.status or 0, retry_after_s=None
        )
    return HttpRequestError(message, path=path, attempts=attempts)
