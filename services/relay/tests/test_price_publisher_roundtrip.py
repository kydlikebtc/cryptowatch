"""发布器 `publish.Publisher.publish_price` 与中继 `/ingest/price` 的对接（进程内，不开端口）。"""

from __future__ import annotations

import httpx
import pytest

from contract import PriceTick
from relay.ingest import create_ingest_app
from relay.runtime import Runtime
from relay.testing import INGEST_SECRET, MutableClock

publish = pytest.importorskip("publish")


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_publisher_price_is_accepted_by_relay(runtime: Runtime, clock: MutableClock) -> None:
    transport = httpx.ASGITransport(app=create_ingest_app(runtime), client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport) as http:
        cfg = publish.PublishConfig(
            base_url="http://ingest.test/", secret=INGEST_SECRET, retries=0, backoff_s=0
        )
        publisher = publish.Publisher(http, cfg, clock, sleep=_no_sleep)
        tick = PriceTick(symbol="BTC", price=97_412.5, ts_ms=clock.now_ms())
        assert await publisher.publish_price(tick) is True
        assert runtime.prices.get("BTC") == tick

        wrong = publish.Publisher(
            http,
            publish.PublishConfig(
                base_url="http://ingest.test", secret="x" * 40, retries=0, backoff_s=0
            ),
            clock,
            sleep=_no_sleep,
        )
        newer = PriceTick(symbol="BTC", price=1.0, ts_ms=clock.now_ms() + 1)
        assert await wrong.publish_price(newer) is False
        assert runtime.prices.get("BTC") == tick
