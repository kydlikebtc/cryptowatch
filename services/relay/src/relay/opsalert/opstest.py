"""`python -m relay admin ops-test --channel <渠道>`：给运维群发一条测试消息。

用的是中继自己那套 `RELAY_OPS_*` 配置与同样的发送、重试代码；不需要登录库，中继停着也能用。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import SEVERITIES, SentinelEvent, sentinel_event_id
from relay.opsalert.rules import load_ops_rules
from relay.opsalert.settings import CHANNEL_ENV, OpsSettings
from sentinelkit import ChannelName
from sentinelkit.notify.channels import build_channel
from sentinelkit.notify.retry import Outcome, send_with_retry

__all__ = ["OpsTestReport", "run_ops_test"]

_log = get_logger(__name__)

_RULE_ID: Final = "ops_test"


@dataclass(frozen=True, slots=True)
class OpsTestReport:
    configured: bool
    ok: bool
    detail: str
    """给人看的一句话，不含令牌与地址。"""


def _event(now_ms: int, rule_version: str) -> SentinelEvent:
    dedup_key = f"{_RULE_ID}:{now_ms}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, now_ms),
        ts_ms=now_ms,
        cat="system",
        rule_id=_RULE_ID,
        rule_version=rule_version,
        dir=0,
        severity=SEVERITIES[-1],
        price=None,
        title="运维告警自检：这是一条测试消息",
        lines=(
            "能看到它，说明数据停更、备份失败、磁盘不足这类消息会发到这里。",
            "由 admin ops-test 命令手动触发，不需要处理。",
        ),
        context=None,
        kv=(),
        dedup_key=dedup_key,
    )


def run_ops_test(settings: OpsSettings, name: ChannelName, now_ms: int) -> OpsTestReport:
    """发一条（含重试），用完关闭渠道。网络与渠道的错误折成结果，不抛异常。

    Raises:
        ConfigError: 规则文件有误。
    """
    cfg = load_ops_rules()

    async def send() -> Outcome | None:
        channel = build_channel(name, settings.ops_notify(), cfg)
        if channel is None:
            return None
        try:
            return await send_with_retry(
                channel, _event(now_ms, cfg.rule_version), cfg.notify, asyncio.sleep
            )
        finally:
            await channel.aclose()

    outcome = asyncio.run(send())
    if outcome is None:
        needed = "、".join(CHANNEL_ENV[name])
        _log.warning("ops_test_not_configured", channel=name)
        return OpsTestReport(False, False, f"{name} 还没有配置，需要设置环境变量：{needed}")
    result, times = outcome.result, f"发送 {outcome.attempts} 次"
    _log.info(
        "ops_test_finished",
        channel=name,
        ok=result.ok,
        attempts=outcome.attempts,
        status=result.status,
        error=result.error,
    )
    if result.ok:
        return OpsTestReport(True, True, f"已送达 {name}（{times}）")
    return OpsTestReport(True, False, f"没有送达 {name}（{times}）：{result.error or '原因不明'}")
