"""信封签名推送器（squeeze 与 market 共用）。

用法::

    from publish import PublishConfig, Publisher

    cfg = PublishConfig(base_url, secret, retries=3, backoff_s=2.0)
    publisher = Publisher(httpx_client, cfg, clock)
    await publisher.publish(build_envelope("market", block, generated_ms=now, cadence_s=60))
    await publisher.publish_price(PriceTick(symbol="BTC", price=97_412.5, ts_ms=now))

- `publish` / `publish_all`：`POST {base_url}/ingest/blocks/{block}`，失败按指数退避重试。
- `publish_price`：`POST {base_url}/ingest/price`，签名用的 block 名固定为 `PRICE_BLOCK`
  （"price"），只发一次不重试（下一秒就有更新的价格）。
- 三个方法都不抛异常，失败只记日志并返回 False。
- `read_vitals(publisher.counts)`：近一小时的发布次数与内存占用，写进各服务的状态文件。
"""

from publish.counts import HourlyCounts, PublishTotals
from publish.publisher import PRICE_BLOCK, PRICE_PATH, PublishConfig, Publisher, Sleep
from publish.vitals import Vitals, read_vitals

__all__ = [
    "PRICE_BLOCK",
    "PRICE_PATH",
    "HourlyCounts",
    "PublishConfig",
    "PublishTotals",
    "Publisher",
    "Sleep",
    "Vitals",
    "read_vitals",
]
