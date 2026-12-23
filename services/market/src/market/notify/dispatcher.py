"""事件推送的调度（P2 规格 4.4；签名在地基阶段定稿）。

实现在 `sentinelkit.notify.dispatcher`（只依赖 `DeliveryStore` 这一窄协议）；本模块保留 market 的
公开签名：存储是完整的 `Store`，渠道按 market 的 `Settings` 构造。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from contract import Severity
from market.notify.channels import build_channels
from market.notify.types import Channel
from market.ports import Store
from market.sentinel.types import EngineCfg
from sentinelkit.notify import dispatcher as kit
from sentinelkit.notify.dispatcher import build_test_event, should_send
from sentinelkit.notify.retry import backoff_s

__all__ = [
    "Dispatcher",
    "backoff_s",
    "build_channels",
    "build_test_event",
    "should_send",
]


class Dispatcher(kit.Dispatcher):
    """推送调度器。事件循环里用：`submit()` 同步入队，`run()` 作为后台任务消费。

    行为全部在基类里；下面逐一列出公开方法，是因为签名锁按本类自己的成员登记。
    """

    def __init__(
        self,
        channels: Sequence[Channel],
        store: Store,
        cfg: EngineCfg,
        default_min_severity: Severity,
        *,
        now_ms: Callable[[], int],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        """参数含义见 `sentinelkit.notify.dispatcher.Dispatcher`。

        Raises:
            ValueError: `channels` 里有重名的渠道。
        """
        super().__init__(channels, store, cfg, default_min_severity, now_ms=now_ms, sleep=sleep)

    submit = kit.Dispatcher.submit
    health = kit.Dispatcher.health
    run = kit.Dispatcher.run
    send_now = kit.Dispatcher.send_now
    aclose = kit.Dispatcher.aclose
