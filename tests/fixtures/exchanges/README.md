# 交易所响应夹具

2026-12-19 用 curl 录制的**真实公开行情响应**（币安 USDⓈ-M 合约 / 现货、OKX V5），供采集器单测经 respx 回放。
不含任何密钥或账户数据。

- 全市场类响应（exchangeInfo、ticker、premiumIndex、fundingInfo、instruments、tickers、funding-rate、
  open-interest、mark-price、index-tickers）体积很大，只保留了少量有代表性的条目，条目本身原样未改：
  - 币安：BTCUSDT、ETHUSDT、1000PEPEUSDT、OUSDT（1 小时结算）、OMGUSDT（SETTLING）、TSLAUSDT（TRADIFI_PERPETUAL）、
    BTCDOMUSDT（指数）、BTCUSDT_261225（季度交割）、BTCUSDC（USDC 本位）。
    `fundingInfo.json` 特意去掉了 ETHUSDT，用来测「未列出 → 默认间隔」。
    现货 exchangeInfo 每个交易对的 `filters` 只留第一项。
  - OKX：BTC / ETH / PEPE / O（1 小时结算）/ AXIS（2 小时结算）的 USDT 永续，外加 BTC-USD-SWAP（币本位）、
    AAPL-USDT-SWAP（股票）、XAU-USDT-SWAP（商品）。
- 单标的响应（OI、多空比、主动买卖量、K 线）是完整原文。
- `error_*.json` / `rubik_error.json` 是请求不存在的合约时的真实错误响应。
- 测试里的「当前时刻」固定为 `1797650200000`（录制完成之后），见 `services/squeeze/tests/collectors/conftest.py`。

重新录制时注意限流（请求之间留间隔），并同步更新测试里引用的具体数值。
