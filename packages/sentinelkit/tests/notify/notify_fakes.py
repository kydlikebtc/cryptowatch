"""推送测试共用的替身：假配置、假渠道、假投递库、假睡眠。全部不连网。

令牌、地址、密钥都是测试用的假值；主机名用 `.invalid` 保留域，永远解析不到真实地址。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass

import pytest
from pydantic import SecretStr

from contract import SENTINEL_CATS, SentinelCat, SentinelEvent, Severity
from sentinelkit import ChannelName, Delivery, EngineCfg
from sentinelkit.notify.dispatcher import Dispatcher
from sentinelkit.notify.types import SendResult

from ..kit_fakes import T0, engine_cfg

FAKE_TOKEN = "000000:TEST-ONLY-NOT-A-REAL-TOKEN"
FAKE_CHAT = "-1000000000001"
FAKE_FEISHU_HOOK = "https://feishu.invalid/open-apis/bot/v2/hook/test-only-hook-0001"
FAKE_FEISHU_SECRET = "test-only-sign-secret"
FAKE_WECOM_HOOK = "https://wecom.invalid/cgi-bin/webhook/send?key=test-only-key-0002"
SECRETS = (
    FAKE_TOKEN,
    "TEST-ONLY-NOT-A-REAL-TOKEN",
    "test-only-hook-0001",
    FAKE_FEISHU_SECRET,
    "test-only-key-0002",
)
CAT_NAMES: dict[SentinelCat, str] = {cat: f"类别-{cat}" for cat in SENTINEL_CATS}
OK = SendResult(ok=True, status=200)
BUSY = SendResult(ok=False, retryable=True, status=503, error="HTTP 503")
REJECTED = SendResult(ok=False, retryable=False, status=401, error="HTTP 401")


@dataclass(frozen=True)
class FakeSettings:
    """满足 `NotifySettings` 协议的最小配置（不是任何服务的 Settings）。"""

    http_proxy: str | None = None
    http_user_agent: str = "kit-test/0.1"
    notify_telegram_bot_token: SecretStr | None = None
    notify_telegram_chat_id: str | None = None
    notify_feishu_webhook: SecretStr | None = None
    notify_feishu_secret: SecretStr | None = None
    notify_wecom_webhook: SecretStr | None = None


ALL_CONFIGURED = FakeSettings(
    notify_telegram_bot_token=SecretStr(FAKE_TOKEN),
    notify_telegram_chat_id=FAKE_CHAT,
    notify_feishu_webhook=SecretStr(FAKE_FEISHU_HOOK),
    notify_feishu_secret=SecretStr(FAKE_FEISHU_SECRET),
    notify_wecom_webhook=SecretStr(FAKE_WECOM_HOOK),
)


def assert_no_secrets(caplog: pytest.LogCaptureFixture, *texts: str | None) -> None:
    """日志（含结构化上下文）与给定文本里都不许出现假密钥。"""
    logged = [f"{r.getMessage()} {getattr(r, 'ctx', {})!r}" for r in caplog.records]
    for text in (*logged, caplog.text, *texts):
        for secret in SECRETS:
            assert secret not in (text or ""), f"泄露了密钥片段: {secret[:6]}…"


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
        close_error: Exception | None = None,
    ) -> None:
        self._name: ChannelName = name
        self._script = list(script)
        self._gate = gate
        self._close_error = close_error
        self.sent: list[str] = []
        self.closed = 0

    @property
    def name(self) -> ChannelName:
        return self._name

    async def send(self, event: SentinelEvent) -> SendResult:
        self.sent.append(event.dedup_key)
        if self._gate is not None:
            await self._gate.wait()
        outcome = self._script.pop(0) if self._script else OK
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed += 1
        if self._close_error is not None:
            raise self._close_error


class FakeStore:
    """只实现 `DeliveryStore` 两个方法的内存库。"""

    def __init__(self, existing: Sequence[Delivery] = ()) -> None:
        self.rows: dict[tuple[str, str], Delivery] = {(d.event_id, d.channel): d for d in existing}
        self.fail_reads = 0
        self.fail_writes = 0

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        if self.fail_reads > 0:
            self.fail_reads -= 1
            raise RuntimeError("库暂时不可用")
        return tuple(d for (event_id, _), d in sorted(self.rows.items()) if event_id in event_ids)

    def record_delivery(self, delivery: Delivery) -> None:
        if self.fail_writes > 0:
            self.fail_writes -= 1
            raise RuntimeError("库暂时不可用")
        self.rows[(delivery.event_id, delivery.channel)] = delivery

    def status(self, event: SentinelEvent, channel: str = "telegram") -> str | None:
        row = self.rows.get((event.id, channel))
        return None if row is None else row.status


async def until(predicate: Callable[[], bool], timeout_s: float = 3.0) -> None:
    """让出事件循环直到条件成立；超时就失败。"""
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
    now_ms: Callable[[], int] = lambda: T0 + 5_000,
) -> Dispatcher:
    return Dispatcher(
        channels,
        store or FakeStore(),
        cfg or engine_cfg(),
        floor,
        now_ms=now_ms,
        sleep=sleep or FakeSleep(),
    )
