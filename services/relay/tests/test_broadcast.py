"""SSE 广播器：扇出、慢消费者、退订、上限。"""

from __future__ import annotations

import pytest

from relay.broadcast import BlockEvent, Broadcaster, TooManySubscribersError


def _event(n: int = 0) -> BlockEvent:
    return BlockEvent(name="core", content_hash=f"{n:064x}", generated_ms=n)


async def test_fan_out_to_all_subscribers() -> None:
    bus = Broadcaster(queue_size=4, max_subscribers=10)
    a, b = bus.subscribe(), bus.subscribe()
    assert bus.publish(_event(1)) == 2
    assert await a.get() == _event(1)
    assert await b.get() == _event(1)


async def test_publish_without_subscribers() -> None:
    assert Broadcaster(queue_size=1, max_subscribers=1).publish(_event()) == 0


async def test_unsubscribe_is_idempotent_and_stops_delivery() -> None:
    bus = Broadcaster(queue_size=4, max_subscribers=10)
    sub = bus.subscribe()
    bus.unsubscribe(sub)
    bus.unsubscribe(sub)
    assert bus.subscriber_count == 0
    assert bus.publish(_event()) == 0


async def test_slow_consumer_is_dropped_without_blocking_others() -> None:
    bus = Broadcaster(queue_size=2, max_subscribers=10)
    slow, fast = bus.subscribe(), bus.subscribe()
    for n in range(5):
        bus.publish(_event(n))  # 同步返回：广播方永远不等消费者
        assert await fast.get() == _event(n)
    assert bus.subscriber_count == 1
    # 慢消费者被踢后拿到的是「关闭」信号，而不是无限积压
    assert await slow.get() is None
    assert slow.closed
    assert bus.publish(_event(9)) == 1


async def test_subscriber_cap() -> None:
    bus = Broadcaster(queue_size=1, max_subscribers=2)
    bus.subscribe()
    bus.subscribe()
    assert bus.is_full
    with pytest.raises(TooManySubscribersError):
        bus.subscribe()


@pytest.mark.parametrize(
    "kwargs", [{"queue_size": 0, "max_subscribers": 1}, {"queue_size": 1, "max_subscribers": 0}]
)
def test_rejects_bad_config(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="必须为正"):
        Broadcaster(**kwargs)
