"""各场所采集器：实现 `market.ports` 里的 Protocol。

- `collectors/cex/`：binance.py bybit.py okx.py coinbase.py（REST + WS）。
- `collectors/alt/`：hyperliquid.py deribit.py defillama.py。

HTTP 一律用 `netkit.HttpClient`（限流、重试、主机熔断、健康统计），限流参数取
`Settings.limit_for(venue)`；WS 用 `websockets.asyncio.client.connect` 的重连迭代，
代理取 `Settings.http_proxy`。每个端点先对照官方文档核实再用，核实不了的列入 README「未核实项」。
录制的真实响应放 `tests/fixtures/market/<venue>/`，单测不连网。
"""
