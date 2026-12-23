"""`python -m market notify-test --channel <name>` 的实现：给一个渠道发一条自检消息。

发送与报告在 `sentinelkit.notify.selftest`；这里只决定用哪份规则文件。
CLI 只管解析参数、调用 `run_notify_test`、把 `NotifyTestReport.detail` 打给用户并据 `ok` 定退出码。
"""

from __future__ import annotations

import asyncio

from market.config import Settings
from market.notify.retry import Sleep
from market.notify.types import Channel
from market.rules.p2 import load_sentinel_rules
from market.sentinel.types import EngineCfg
from sentinelkit.notify import selftest as kit
from sentinelkit.notify.selftest import NotifyTestReport

__all__ = ["NotifyTestReport", "run_notify_test"]


async def run_notify_test(
    settings: Settings,
    channel: str,
    *,
    cfg: EngineCfg | None = None,
    now_ms: int | None = None,
    sleep: Sleep = asyncio.sleep,
    channel_override: Channel | None = None,
) -> NotifyTestReport:
    """给 `channel` 发一条测试消息（含重试），用完关闭渠道。不抛网络异常。

    Args:
        channel: "telegram" | "feishu" | "wecom"；别的名字、没配置的渠道都会得到说明而不是异常。
        cfg: 哨兵规则（取重试参数、超时、类别名）；缺省按 `settings.sentinel_rules_path` 加载。
        now_ms: 测试事件的时刻；缺省取系统时钟。
        sleep: 重试之间的等待（测试里注入假的）。
        channel_override: 直接用这个渠道对象而不按配置构造（测试用）。

    Raises:
        RulesError: 规则文件读不到或内容有误。
    """
    return await kit.run_notify_test(
        settings,
        channel,
        lambda: cfg if cfg is not None else load_sentinel_rules(settings.sentinel_rules_path),
        now_ms=now_ms,
        sleep=sleep,
        channel_override=channel_override,
    )
