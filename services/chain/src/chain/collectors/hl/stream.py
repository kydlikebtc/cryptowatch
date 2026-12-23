"""`HlStream` 的实现：成交流、标的上下文、用户级订阅（规格 2.1、4.2）。

每个迭代用一条独立的连接：成交流的大流量不会拖慢用户级订阅，一条断开也不影响另外两条。
稳态共 3 条，远低于官方每 IP 10 条连接、每分钟新建 30 条的上限；用户级订阅按文档至多 10 个地址。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from typing import Final

from chain.collectors.hl.channel import Channel, ChannelStatus, Offline, Online, Payload
from chain.collectors.hl.parse_ws import parse_active_ctx, parse_trades, parse_user_state
from chain.collectors.hl.trade_feed import TradeFeed
from chain.collectors.hl.values import check_address, check_symbol
from chain.collectors.hl.ws_transport import WsConfig, WsConnect
from chain.domain import SRC_HL_WS, HlAccountState, HlCtx, HlTrade, SourceHealth, StreamGap
from common.clock import Clock
from common.logging import get_logger
from netkit import ResponseFormatError

__all__ = ["DEFAULT_WS_URL", "MAX_USERS", "HlWsStream"]

_log = get_logger(__name__).bind(source=SRC_HL_WS)

DEFAULT_WS_URL: Final = "wss://api.hyperliquid.xyz/ws"
MAX_USERS: Final = 10
"""官方文档：用户级订阅每 IP 至多 10 个不同地址。"""
_MAX_CHANNELS: Final = 5
"""同时打开的连接数上限（自定，文档上限是 10）；超过说明调用方没有关掉旧的迭代。"""
_TRADES: Final = "trades"
_SILENCE_S: Final[Mapping[str, float]] = {_TRADES: 300.0, "ctx": 60.0, "accounts": 60.0}
"""这么久没有业务数据就重连，哪怕心跳还有应答。上下文约每秒一条、账户状态约 1–5 秒一条；成交放宽到
5 分钟：BTC 不可能这么久没有成交，冷清的标的则可能，而每次重连都会带来一轮热层补扫。"""


class HlWsStream:
    """三种订阅的入口；`aclose()` 之后所有迭代随即结束。"""

    def __init__(
        self, *, url: str, connect: WsConnect, config: WsConfig, clock: Clock, symbol: str
    ) -> None:
        """`symbol`：用户级订阅只保留这个标的的仓位。"""
        self._url = url
        self._connect = connect
        self._config = config
        self._clock = clock
        self._symbol = check_symbol(symbol)
        self._channels: tuple[Channel, ...] = ()
        self._closed = asyncio.Event()

    def trades(self, symbol: str) -> AsyncIterator[HlTrade | StreamGap]:
        """见 `HlStream.trades`；重连后的 `StreamGap` 之后先补发快照里没见过的成交。"""
        return self._trades(check_symbol(symbol))

    def ctx(self, symbol: str) -> AsyncIterator[HlCtx]:
        """见 `HlStream.ctx`。"""
        return self._ctx(check_symbol(symbol))

    def accounts(self, addresses: Sequence[str]) -> AsyncIterator[HlAccountState]:
        """见 `HlStream.accounts`；没有地址时不建连接，一直等到关闭或被取消。

        Raises:
            ValueError: 超过 10 个不同的地址，或地址不合法。
        """
        unique = tuple(dict.fromkeys(check_address(address) for address in addresses))
        if len(unique) > MAX_USERS:
            raise ValueError(f"用户级订阅至多 {MAX_USERS} 个地址: {len(unique)}")
        return self._accounts(unique)

    def health(self) -> SourceHealth:
        """见 `HlStream.health`：只反映成交流；另外两种订阅各有轮询兜底，看 `statuses()`。"""
        trades = [status for status in self.statuses() if status.name == _TRADES]
        if not trades:
            return SourceHealth(SRC_HL_WS, ok=False, error="尚未连接")
        status = trades[-1]
        return SourceHealth(
            source=SRC_HL_WS,
            ok=status.problem is None,
            last_ok_ms=status.last_rx_ms,
            latency_ms=status.lag_ms,
            error=status.problem,
        )

    def statuses(self) -> tuple[ChannelStatus, ...]:
        """进行中的各频道状态，排障用。"""
        return tuple(channel.status for channel in self._channels)

    async def aclose(self) -> None:
        """结束所有迭代并断开；可重复调用。"""
        self._closed.set()
        await asyncio.gather(*(channel.aclose() for channel in self._channels))

    # ------------------------------------------------------------ 三种迭代
    async def _trades(self, symbol: str) -> AsyncGenerator[HlTrade | StreamGap]:
        if self._closed.is_set():
            return
        feed = TradeFeed(symbol)
        channel = self._open(_TRADES, [{"type": "trades", "coin": symbol}])
        try:
            async with aclosing(channel.signals()) as signals:
                async for signal in signals:
                    if isinstance(signal, Offline):
                        feed.on_offline()
                    elif isinstance(signal, Online):
                        gap = feed.on_online(signal.at_ms)
                        if gap is not None:
                            yield gap
                    elif isinstance(signal, Payload):
                        for trade in feed.on_trades(self._trade_batch(signal, symbol, channel)):
                            yield trade
        finally:
            self._drop(channel)
            _log.info(
                "hl_trades_stopped",
                symbol=symbol,
                emitted=feed.emitted,
                duplicates=feed.duplicates,
                late=feed.late,
                gaps=feed.gaps,
            )

    @staticmethod
    def _trade_batch(signal: Payload, symbol: str, channel: Channel) -> tuple[HlTrade, ...]:
        try:
            batch = parse_trades(signal.body, symbol)
        except ResponseFormatError as exc:
            channel.note_bad(str(exc))
            return ()
        if batch.trades:
            channel.note_good(max(0, signal.at_ms - batch.trades[-1].ts_ms))
        for error in batch.errors:
            channel.note_bad(error)
        return batch.trades

    async def _ctx(self, symbol: str) -> AsyncGenerator[HlCtx]:
        if self._closed.is_set():
            return
        channel = self._open("ctx", [{"type": "activeAssetCtx", "coin": symbol}])
        try:
            async with aclosing(channel.signals()) as signals:
                async for signal in signals:
                    if not isinstance(signal, Payload):
                        continue
                    try:
                        ctx = parse_active_ctx(signal.body, symbol, signal.at_ms)
                    except ResponseFormatError as exc:
                        channel.note_bad(str(exc))
                        continue
                    channel.note_good()
                    if ctx is not None:
                        yield ctx
        finally:
            self._drop(channel)

    async def _accounts(self, addresses: tuple[str, ...]) -> AsyncGenerator[HlAccountState]:
        if not addresses:
            await self._closed.wait()
        if self._closed.is_set():
            return
        wanted = [{"type": "clearinghouseState", "user": a, "dex": ""} for a in addresses]
        channel = self._open("accounts", wanted)
        try:
            async with aclosing(channel.signals()) as signals:
                async for signal in signals:
                    if not isinstance(signal, Payload):
                        continue
                    try:
                        state = parse_user_state(signal.body, self._symbol)
                    except ResponseFormatError as exc:
                        channel.note_bad(str(exc))
                        continue
                    channel.note_good(max(0, signal.at_ms - state.ts_ms))
                    yield state
        finally:
            self._drop(channel)

    # ------------------------------------------------------------ 频道登记
    def _open(self, name: str, subscriptions: Sequence[Mapping[str, str]]) -> Channel:
        if len(self._channels) >= _MAX_CHANNELS:
            raise RuntimeError(f"同时打开的 HL WS 连接超过 {_MAX_CHANNELS} 条，先关掉旧的迭代")
        channel = Channel(
            name=name,
            subscriptions=subscriptions,
            silence_s=_SILENCE_S[name],
            url=self._url,
            connect=self._connect,
            config=self._config,
            clock=self._clock,
        )
        self._channels = (*self._channels, channel)
        return channel

    def _drop(self, channel: Channel) -> None:
        self._channels = tuple(item for item in self._channels if item is not channel)
