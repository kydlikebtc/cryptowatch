"""notify 测试共用的替身与工厂：事件、假渠道、假投递记录库、假睡眠。全部不连网。

下面的令牌、地址、密钥都是测试用的假值，不对应任何真实机器人或群；主机名用 `.invalid`
保留域，永远解析不到真实地址。
"""

from __future__ import annotations

import asyncio
import contextlib
import traceback
from collections.abc import AsyncIterator, Callable, Sequence
from typing import cast

import pytest

from contract import SentinelCat, SentinelEvent, Severity, sentinel_event_id
from market.domain_p2 import Delivery
from market.notify.dispatcher import Dispatcher
from market.notify.types import SendResult
from market.ports import Store
from market.rules.p2 import load_sentinel_rules
from market.sentinel.types import ChannelCfg, ChannelName, EngineCfg, NotifyRules

FAKE_TOKEN = "000000:TEST-ONLY-NOT-A-REAL-TOKEN"
FAKE_CHAT = "-1000000000001"
FAKE_TG_BASE = "https://telegram.invalid"
FAKE_TG_URL = f"{FAKE_TG_BASE}/bot{FAKE_TOKEN}/sendMessage"
FAKE_FEISHU_HOOK = "https://feishu.invalid/open-apis/bot/v2/hook/test-only-hook-0001"
FAKE_FEISHU_SECRET = "test-only-sign-secret"
FAKE_WECOM_HOOK = "https://wecom.invalid/cgi-bin/webhook/send?key=test-only-key-0002"
SECRETS = (
    FAKE_TOKEN,
    "TEST-ONLY-NOT-A-REAL-TOKEN",
    FAKE_FEISHU_HOOK,
    "test-only-hook-0001",
    FAKE_FEISHU_SECRET,
    FAKE_WECOM_HOOK,
    "test-only-key-0002",
)
"""任何日志、异常信息、投递记录里都不许出现的字符串。"""

T0 = 1_797_638_400_000  # 2026-12-19 00:00 UTC


def log_dump(caplog: pytest.LogCaptureFixture) -> str:
    """捕获到的全部日志：消息、结构化上下文、异常堆栈都摊开成一段文本（查密钥用）。"""
    parts: list[str] = []
    for record in caplog.records:
        parts.append(f"{record.name} {record.getMessage()} {getattr(record, 'ctx', {})!r}")
        if isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
            parts.append("".join(traceback.format_exception(record.exc_info[1])))
    return "\n".join(parts)


def assert_no_secrets(*texts: str | None) -> None:
    """这些文本里不许出现任何一个假密钥。"""
    for text in texts:
        for secret in SECRETS:
            assert secret not in (text or ""), f"泄露了密钥片段: {secret[:6]}…"


def events_named(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, object]]:
    """某个日志事件的全部结构化上下文，按出现顺序。"""
    return [dict(getattr(r, "ctx", {})) for r in caplog.records if r.getMessage() == event]


CAT_NAMES: dict[SentinelCat, str] = {
    "structure": "结构",
    "market": "行情",
    "derivatives": "衍生品",
    "positioning": "持仓",
    "options": "期权",
    "system": "系统",
}


def make_event(
    key: str = "box_breakout:4h:up",
    *,
    ts_ms: int = T0,
    rule_id: str = "box_breakout",
    cat: SentinelCat = "structure",
    severity: Severity = "alert",
    direction: int = 1,
    price: float | None = 97_275.0,
    title: str = "4H 箱体向上破位",
    lines: Sequence[str] = ("量能 1.82 倍，温和放量", "TP1 98,500 / TP2 99,300"),
    context: str | None = "4H 向上破位后第 1 小时",
) -> SentinelEvent:
    return SentinelEvent.model_validate(
        {
            "id": sentinel_event_id(key, ts_ms),
            "ts_ms": ts_ms,
            "cat": cat,
            "rule_id": rule_id,
            "rule_version": "sentinel-rules-v1",
            "dir": direction,
            "severity": severity,
            "price": price,
            "title": title,
            "lines": list(lines),
            "context": context,
            "kv": [["量能倍数", "1.82"]],
            "dedup_key": key,
        }
    )


def rules_cfg(
    *,
    channels: dict[ChannelName, ChannelCfg] | None = None,
    **notify: float,
) -> EngineCfg:
    """包内规则文件，按需覆盖推送参数（`retries=…`、`queue_max=…`）与渠道过滤。"""
    cfg = load_sentinel_rules()
    updates: dict[str, object] = dict(notify)
    if channels is not None:
        updates["channels"] = {**cfg.notify.channels, **channels}
    rules = NotifyRules.model_validate({**cfg.notify.model_dump(), **updates})
    return cfg.model_copy(update={"notify": rules})


class FakeSleep:
    """记录每次等待的秒数但不真的等。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        await asyncio.sleep(0)


class FakeChannel:
    """按脚本依次给出结果的渠道；脚本用完后一律成功。"""

    def __init__(
        self,
        name: ChannelName = "telegram",
        script: Sequence[SendResult | Exception] = (),
        *,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._name: ChannelName = name
        self._script = list(script)
        self._gate = gate
        self.sent: list[str] = []
        self.closed = 0

    @property
    def name(self) -> ChannelName:
        return self._name

    async def send(self, event: SentinelEvent) -> SendResult:
        self.sent.append(event.id)
        if self._gate is not None:
            await self._gate.wait()
        outcome = self._script.pop(0) if self._script else SendResult(ok=True, status=200)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed += 1


class FakeStore:
    """只实现投递记录两个方法的假库（`Store` 协议的那一小部分）。"""

    def __init__(self, existing: Sequence[Delivery] = ()) -> None:
        self.rows: dict[tuple[str, str], Delivery] = {(d.event_id, d.channel): d for d in existing}
        self.fail_reads = 0
        self.fail_writes = 0

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        if self.fail_reads > 0:
            self.fail_reads -= 1
            raise RuntimeError("库暂时不可用")
        found = [d for (event_id, _), d in self.rows.items() if event_id in event_ids]
        return tuple(sorted(found, key=lambda d: (d.event_id, d.channel)))

    def record_delivery(self, delivery: Delivery) -> None:
        if self.fail_writes > 0:
            self.fail_writes -= 1
            raise RuntimeError("库暂时不可用")
        self.rows[(delivery.event_id, delivery.channel)] = delivery

    def as_store(self) -> Store:
        return cast(Store, self)

    def status(self, event: SentinelEvent, channel: str) -> str | None:
        row = self.rows.get((event.id, channel))
        return None if row is None else row.status


async def until(predicate: Callable[[], bool], timeout_s: float = 3.0) -> None:
    """让出事件循环直到条件成立；超时就失败（后台任务与线程里的库调用需要真让出几轮）。"""
    async with asyncio.timeout(timeout_s):
        while not predicate():  # noqa: ASYNC110  条件由后台任务与线程改变，没有事件可等
            await asyncio.sleep(0.001)


@contextlib.asynccontextmanager
async def running(dispatcher: Dispatcher) -> AsyncIterator[asyncio.Task[None]]:
    """把 `dispatcher.run()` 放到后台跑，退出时取消并等它收尾。"""
    task = asyncio.create_task(dispatcher.run())
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def make_dispatcher(
    channels: Sequence[FakeChannel],
    store: FakeStore | None = None,
    cfg: EngineCfg | None = None,
    *,
    floor: Severity = "info",
    sleep: FakeSleep | None = None,
    now_ms: int = T0 + 5_000,
) -> Dispatcher:
    return Dispatcher(
        channels,
        (store or FakeStore()).as_store(),
        cfg or rules_cfg(),
        floor,
        now_ms=lambda: now_ms,
        sleep=sleep or FakeSleep(),
    )
