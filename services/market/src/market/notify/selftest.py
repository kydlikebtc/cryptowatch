"""`python -m market notify-test --channel <name>` 的实现：给一个渠道发一条自检消息。

CLI 只管解析参数、调用 `run_notify_test`、把 `NotifyTestReport.detail` 打给用户并据 `ok` 定
退出码。这里不需要数据库：自检消息绕过队列、过滤与落库去重，直接走「发送 + 重试」。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from common.clock import SystemClock
from common.logging import get_logger
from market.config import Settings
from market.notify.channels import CHANNEL_ENV, build_channel
from market.notify.dispatcher import build_test_event
from market.notify.retry import Sleep, send_with_retry
from market.notify.types import Channel
from market.rules.p2 import load_sentinel_rules
from market.sentinel.types import CHANNEL_NAMES, ChannelName, EngineCfg

__all__ = ["NotifyTestReport", "run_notify_test"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class NotifyTestReport:
    """一次自检的结果。

    Attributes:
        channel: 用户给的渠道名（原样）。
        ok: 渠道确认收到。
        detail: 给用户看的一句话（中文；不含令牌与地址）。
    """

    channel: str
    ok: bool
    detail: str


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
    if channel not in CHANNEL_NAMES:
        return _report(channel, False, f"没有这个渠道。可选：{'、'.join(CHANNEL_NAMES)}")
    name: ChannelName = channel
    rules = cfg if cfg is not None else load_sentinel_rules(settings.sentinel_rules_path)
    target = channel_override or build_channel(name, settings, rules)
    if target is None:
        needed = "、".join(CHANNEL_ENV[name])
        return _report(channel, False, f"这个渠道还没有配置。需要设置环境变量：{needed}")
    moment = now_ms if now_ms is not None else SystemClock().now_ms()
    event = build_test_event(moment, rules.rule_version)
    try:
        outcome = await send_with_retry(target, event, rules.notify, sleep)
    finally:
        await target.aclose()
    if outcome.result.ok:
        return _report(channel, True, f"已送达（发送 {outcome.attempts} 次）", event.id)
    reason = outcome.result.error or "原因不明"
    return _report(channel, False, f"没有送达（发送 {outcome.attempts} 次）：{reason}", event.id)


def _report(channel: str, ok: bool, detail: str, event_id: str | None = None) -> NotifyTestReport:
    log = _log.info if ok else _log.warning
    log("notify_test_finished", channel=channel, ok=ok, detail=detail, event_id=event_id)
    return NotifyTestReport(channel=channel, ok=ok, detail=detail)
