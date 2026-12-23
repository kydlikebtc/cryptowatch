"""冒烟检查：对每个 HL 接口各发一次最小请求并校验解析（规格第 12 节）。

REST 部分共约 43 权重（账户 2 + 明细 20 起 + 上下文 20），排行榜只取开头 64 KB。
查哪个地址由成交流现取，不在代码里写死任何真实地址；结果里不出现完整地址。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

from chain.collectors.hl.leaderboard import HlLeaderboardClient
from chain.collectors.hl.values import redact
from chain.domain import HlCtx, HlTrade, SmokeResult
from chain.ports import HlInfoSource, HlStream
from common.clock import Clock
from common.logging import get_logger

__all__ = ["ZERO_ADDRESS", "run_checks"]

_log = get_logger(__name__)

ZERO_ADDRESS: Final = "0x" + "0" * 40
"""取不到成交流里的地址时用它：能验证账户状态的结构，但没有仓位。"""
_CATEGORY: Final = "cold"
_FILLS_WINDOW_MS: Final = 60 * 60 * 1000
_MS_PER_S: Final = 1000


async def run_checks(
    info: HlInfoSource,
    stream: HlStream,
    leaderboard: HlLeaderboardClient,
    *,
    symbol: str,
    clock: Clock,
    timeout_s: float,
) -> tuple[SmokeResult, ...]:
    """逐项检查；单项失败不影响其他项，不抛异常。

    Args:
        timeout_s: 每一项的总时限；WS 要在这段时间里收到第一条业务数据。
    """
    found: list[str] = []

    async def _trades() -> str:
        trade = await _first_trade(stream, symbol)
        found.append(trade.buyer)
        return f"价格 {trade.price:g}，主动方 {trade.taker_side}"

    first = await _check("hl.ws.trades", _trades, timeout_s)
    checks = _Checks(info, stream, leaderboard, symbol, found[0] if found else ZERO_ADDRESS)
    rest: Sequence[tuple[str, Callable[[], Awaitable[str]]]] = (
        ("hl.ws.activeAssetCtx", checks.ws_ctx),
        ("hl.ws.clearinghouseState", checks.ws_account),
        ("hl.clearinghouseState", checks.account),
        ("hl.userFillsByTime", lambda: checks.fills(clock.now_ms())),
        ("hl.metaAndAssetCtxs", checks.ctx),
        ("hl.leaderboard", checks.leaderboard_head),
    )
    others = await asyncio.gather(*(_check(name, run, timeout_s) for name, run in rest))
    return (first, *others)


@dataclass(frozen=True, slots=True)
class _Checks:
    """各项检查；返回一句话概括读到了什么，失败直接抛出由 `_check` 收集。"""

    info: HlInfoSource
    stream: HlStream
    leaderboard: HlLeaderboardClient
    symbol: str
    address: str

    async def account(self) -> str:
        state = await self.info.fetch_account(self.address, category=_CATEGORY)
        return f"全部标的 {state.n_positions} 个仓位，其中 {self.symbol} {len(state.positions)} 个"

    async def fills(self, now_ms: int) -> str:
        start_ms = now_ms - _FILLS_WINDOW_MS
        rows = await self.info.fetch_fills(self.address, start_ms, now_ms, category=_CATEGORY)
        return f"近 1 小时 {len(rows)} 条"

    async def ctx(self) -> str:
        return _describe_ctx(await self.info.fetch_ctx(self.symbol))

    async def ws_ctx(self) -> str:
        return _describe_ctx(await _first(self.stream.ctx(self.symbol)))

    async def ws_account(self) -> str:
        state = await _first(self.stream.accounts([self.address]))
        return f"全部标的 {state.n_positions} 个仓位"

    async def leaderboard_head(self) -> str:
        return f"开头 {len(await self.leaderboard.sample())} 行可解析"


def _describe_ctx(ctx: HlCtx) -> str:
    return f"标记价 {ctx.mark_price:g}，OI（双边）{ctx.oi_base:g}"


async def _check(name: str, run: Callable[[], Awaitable[str]], timeout_s: float) -> SmokeResult:
    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout_s):
            detail = await run()
    except TimeoutError:
        result = SmokeResult(name, ok=False, detail=f"{timeout_s:g} 秒内没有结果")
    except Exception as exc:
        # 冒烟检查要把每一项的失败原因都列出来，所以这里兜住所有异常。
        reason = redact(f"{type(exc).__name__}: {exc}")
        result = SmokeResult(name, ok=False, detail=reason)
    else:
        latency_ms = int((time.perf_counter() - started) * _MS_PER_S)
        result = SmokeResult(name, ok=True, detail=detail, latency_ms=latency_ms)
    emit = _log.info if result.ok else _log.error
    emit("hl_smoke_check", check=name, ok=result.ok, detail=result.detail, ms=result.latency_ms)
    return result


async def _first_trade(stream: HlStream, symbol: str) -> HlTrade:
    async with _closing(stream.trades(symbol)) as items:
        async for item in items:
            if isinstance(item, HlTrade):
                return item
    raise RuntimeError("成交流提前结束")


async def _first[T](source: AsyncIterator[T]) -> T:
    async with _closing(source) as items:
        async for item in items:
            return item
    raise RuntimeError("订阅提前结束")


@asynccontextmanager
async def _closing[T](items: AsyncIterator[T]) -> AsyncGenerator[AsyncIterator[T]]:
    """拿到第一条就走时，立刻关掉底层迭代（断开连接），不等垃圾回收。"""
    try:
        yield items
    finally:
        aclose = getattr(items, "aclose", None)
        if aclose is not None:
            await aclose()
