"""币安 U 本位实时价流（`market.ports.PriceStream`）与断线时的 REST 兜底。

对照官方文档（developers.binance.com/docs/derivatives/usds-margined-futures，2026-12 核实并实录）：

- 行情流已按路由拆分：`<symbol>@aggTrade` 属于 Market 路由，地址
  `wss://fstream.binance.com/market/ws/btcusdt@aggTrade`（流名小写）。旧的无路由地址
  `wss://fstream.binance.com/ws/...` 只剩 Public 路由的数据，并已公告下线，不能再用。
- `aggTrade` 报文：`e="aggTrade"`、`s` 合约名、`p` 成交价、`T` 成交时间(ms)、`a` 聚合成交 id。
- 连接规则：单条连接最长 24 小时；服务端每 3 分钟发一次 ping 帧，10 分钟内没收到 pong 就断开
  （`websockets` 自动回 pong）；每条连接每秒最多发 10 条消息（本流不发任何消息）。
- 兜底：`GET https://fapi.binance.com/fapi/v2/ticker/price?symbol=BTCUSDT`
  → `{"symbol":"BTCUSDT","price":"46952.90","time":1797659041344}`。

兜底策略（P1 规格第 4 节）：行情流超过 `stale_s` 没有新价时，每 `poll_interval_s` 轮询一次 REST，
产出的 `LastPrice` 与行情流的同型；此时 `health()` 为不可用并写明「REST 兜底中」，
行情流恢复后自动停止轮询。比已产出的价更旧的报文（乱序、兜底后迟到的）直接丢弃。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex.session_ws import WsClosed, WsEvent, WsMessage, WsSession, pump
from market.collectors.cex.trades_ws import parse_json_object, to_float, to_int
from market.collectors.cex.transport_ws import (
    AUX_GROUP,
    WsConfig,
    WsConnect,
    aux_http_client,
    websockets_connect,
)
from market.config import Settings
from market.domain import LastPrice, SourceHealth, Venue
from netkit import CollectorError, HttpClient, ResponseFormatError

__all__ = [
    "BINANCE_USDM_MARKET_WS_URL",
    "BINANCE_USDM_TICKER_PRICE_URL",
    "BinancePriceStream",
    "PriceFallback",
    "binance_price_stream",
    "binance_rest_last_price",
]

BINANCE_USDM_MARKET_WS_URL: Final = "wss://fstream.binance.com/market/ws"
BINANCE_USDM_TICKER_PRICE_URL: Final = "https://fapi.binance.com/fapi/v2/ticker/price"
_SOURCE: Final = "binance.ws"
_EVENT: Final = "aggTrade"
_MS_PER_S: Final = 1000
_log = get_logger(__name__)

PriceFallback = Callable[[str], Awaitable[LastPrice]]
"""按标的（"BTC"）经 REST 取一次最新价；失败抛 `CollectorError`。"""


@dataclass(frozen=True, slots=True)
class _Status:
    """实时价通道的不可变状态快照。"""

    started_ms: int | None = None
    ws_rx_ms: int | None = None
    ws_error: str | None = "尚未连接"
    lag_ms: int | None = None
    last_ts_ms: int = 0
    last_ok_ms: int | None = None
    poll_ms: int | None = None
    poll_error: str | None = None
    polling: bool = False


class BinancePriceStream:
    """币安 U 本位 `aggTrade` 最新价流；一个实例同一时间只服务一个 `ticks()` 迭代。"""

    def __init__(
        self,
        *,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        fallback: PriceFallback | None,
        stale_s: float,
        poll_interval_s: float,
        base_url: str = BINANCE_USDM_MARKET_WS_URL,
        quote: str = "USDT",
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """
        Args:
            fallback: REST 兜底；None 则断线期间不产出（由调用方自己看 `health()` 处理）。
            stale_s: 行情流多久没有新价就开始兜底。
            poll_interval_s: 兜底轮询间隔。
            on_close: `aclose()` 时额外调用（释放兜底用的 REST 客户端）。
        """
        if stale_s <= 0 or poll_interval_s <= 0:
            raise ValueError(f"stale_s / poll_interval_s 必须为正: {stale_s}, {poll_interval_s}")
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._fallback = fallback
        self._stale_ms = int(stale_s * _MS_PER_S)
        self._poll_ms = int(poll_interval_s * _MS_PER_S)
        self._tick_s = min(config.tick_s, poll_interval_s)
        self._base_url = base_url.rstrip("/")
        self._quote = quote
        self._on_close = on_close
        self._session: WsSession | None = None
        self._status = _Status()
        self._closed = False

    @property
    def venue(self) -> Venue:
        return "binance"

    def stream_url(self, symbol: str) -> str:
        return f"{self._base_url}/{symbol.lower()}{self._quote.lower()}@{_EVENT}"

    def health(self) -> SourceHealth:
        """行情流有新价才算可用；兜底期间为不可用，`error` 写明兜底状态。"""
        status = self._status
        error = None if self._ws_fresh(self._clock.now_ms()) else self._degraded_reason(status)
        return SourceHealth(
            source=_SOURCE,
            ok=error is None,
            last_ok_ms=status.last_ok_ms,
            latency_ms=status.lag_ms if error is None else None,
            error=error,
        )

    async def aclose(self) -> None:
        """结束正在进行的迭代并断开连接；可重复调用。"""
        already_closed, self._closed = self._closed, True
        if self._session is not None:
            await self._session.aclose()
        if self._on_close is not None and not already_closed:
            await self._on_close()

    async def ticks(self, symbol: str) -> AsyncGenerator[LastPrice]:
        """见 `market.ports.PriceStream.ticks`；配置了 `fallback` 时断线期间改由 REST 轮询产出。"""
        if self._session is not None:
            raise RuntimeError(f"{_SOURCE} 已有进行中的实时价迭代")
        if self._closed:
            return
        url = self.stream_url(symbol)
        session = WsSession(
            url=url, connect=self._connect, config=self._cfg, clock=self._clock, source=_SOURCE
        )
        self._session = session
        self._status = _Status(started_ms=self._clock.now_ms())
        _log.info("price_stream_started", symbol=symbol, url=url)
        try:
            async for event in pump(session, self._clock, tick_s=self._tick_s):
                tick = self._on_event(event, session, symbol) or await self._poll(symbol)
                if tick is not None and tick.ts_ms >= self._status.last_ts_ms:
                    self._status = replace(self._status, last_ts_ms=tick.ts_ms)
                    yield tick
        finally:
            await session.aclose()
            self._session = None
            self._status = replace(
                self._status, ws_rx_ms=None, ws_error="尚未连接", polling=False, poll_error=None
            )
            _log.info("price_stream_stopped", symbol=symbol)

    # ------------------------------------------------------------ 行情流
    def _on_event(self, event: WsEvent, session: WsSession, symbol: str) -> LastPrice | None:
        if isinstance(event, WsClosed):
            self._status = replace(self._status, ws_error=f"重连中: {event.reason}")
            return None
        if not isinstance(event, WsMessage):
            return None
        try:
            tick = self._decode(event.text, symbol)
        except ResponseFormatError as exc:
            _log.warning("price_message_invalid", error=str(exc))
            return None
        if tick is None:
            return None
        session.confirm()
        if self._status.polling:
            _log.info("price_stream_recovered", symbol=symbol)
        self._status = replace(
            self._status,
            ws_rx_ms=event.recv_ms,
            ws_error=None,
            lag_ms=max(0, event.recv_ms - tick.ts_ms),
            last_ok_ms=event.recv_ms,
            polling=False,
            poll_error=None,
        )
        return tick

    def _decode(self, text: str, symbol: str) -> LastPrice | None:
        body = parse_json_object(text)
        if body.get("e") != _EVENT or body.get("s") != f"{symbol}{self._quote}":
            return None
        return LastPrice(
            venue="binance", symbol=symbol, price=to_float(body, "p"), ts_ms=to_int(body, "T")
        )

    def _ws_fresh(self, now_ms: int) -> bool:
        rx_ms = self._status.ws_rx_ms
        return rx_ms is not None and now_ms - rx_ms <= self._stale_ms

    # ------------------------------------------------------------ REST 兜底
    async def _poll(self, symbol: str) -> LastPrice | None:
        """行情流失效且到了轮询间隔才请求一次；失败只记录，不向外抛。"""
        now_ms = self._clock.now_ms()
        status = self._status
        if self._fallback is None or self._ws_fresh(now_ms) or not self._silent_long_enough(now_ms):
            return None
        if status.poll_ms is not None and now_ms - status.poll_ms < self._poll_ms:
            return None
        if not status.polling:
            _log.warning("price_stream_fallback_started", symbol=symbol, reason=status.ws_error)
        self._status = replace(status, polling=True, poll_ms=now_ms)
        try:
            tick = await self._fallback(symbol)
        except CollectorError as exc:
            self._status = replace(self._status, poll_error=str(exc))
            _log.warning("price_fallback_failed", symbol=symbol, error=str(exc))
            return None
        self._status = replace(self._status, poll_error=None, last_ok_ms=self._clock.now_ms())
        return tick

    def _silent_long_enough(self, now_ms: int) -> bool:
        """从启动或上一笔行情流价格算起，已静默超过 `stale_s`。"""
        status = self._status
        since = status.ws_rx_ms if status.ws_rx_ms is not None else status.started_ms
        return since is not None and now_ms - since > self._stale_ms

    def _degraded_reason(self, status: _Status) -> str:
        cause = status.ws_error or f"行情流超过 {self._stale_ms // _MS_PER_S} 秒没有新价"
        if self._fallback is None:
            return f"{cause}；未配置 REST 兜底"
        if not status.polling:
            return cause
        if status.poll_error is not None:
            return f"{cause}；REST 兜底失败: {status.poll_error}"
        return f"{cause}；REST 兜底中"


def binance_rest_last_price(
    http: HttpClient,
    *,
    group: str = AUX_GROUP,
    url: str = BINANCE_USDM_TICKER_PRICE_URL,
    quote: str = "USDT",
) -> PriceFallback:
    """用 U 本位 `ticker/price`（权重 1）取最新价。"""

    async def _fetch(symbol: str) -> LastPrice:
        contract = f"{symbol}{quote}"
        body = await http.get_json(url, {"symbol": contract}, group=group)
        if not isinstance(body, dict) or body.get("symbol") != contract:
            raise ResponseFormatError(f"ticker/price 响应不是 {contract} 的对象")
        return LastPrice(
            venue="binance",
            symbol=symbol,
            price=to_float(body, "price"),
            ts_ms=to_int(body, "time"),
        )

    return _fetch


def binance_price_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    fallback: PriceFallback | None = None,
) -> BinancePriceStream:
    """按运行配置组装实时价流。

    `fallback` 缺省时自建一个只用于 `ticker/price` 的 REST 客户端，随实时价流一起关闭。
    """
    config = WsConfig.from_settings(settings, app_heartbeat=False)
    http = None
    if fallback is None:
        http = aux_http_client(settings, clock, venue="binance", source="binance.ws.fallback")
        fallback = binance_rest_last_price(http)
    return BinancePriceStream(
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        fallback=fallback,
        stale_s=settings.price_ws_stale_s,
        poll_interval_s=settings.price_poll_interval_s,
        on_close=http.aclose if http is not None else None,
    )
