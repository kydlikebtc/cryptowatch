"""`admin ops-test --channel`：只读 `RELAY_OPS_*`，不碰登录库，退出码说得清是没配置还是没送达。"""

from __future__ import annotations

import io
import os
from collections.abc import Callable

import pytest

from relay import cli
from relay.opsalert import opstest
from relay.testing import MutableClock
from sentinelkit.notify.types import SendResult

from .ops_kit import FakeChannel, logged

HOOK = "https://hooks.invalid/bot/test-only-hook-0001"
Install = Callable[..., FakeChannel]


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    """连登录库与口令加盐都没有设置：这条命令用不到它们。"""
    for name in [key for key in os.environ if key.upper().startswith("RELAY_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("RELAY_OPS_FEISHU_WEBHOOK", HOOK)


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Install:
    def _install(*script: SendResult) -> FakeChannel:
        channel = FakeChannel("feishu", script)
        monkeypatch.setattr(opstest, "build_channel", lambda *_a, **_k: channel)
        return channel

    return _install


def _run(clock: MutableClock, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(["admin", "ops-test", *argv], out=out, clock=clock), out.getvalue()


def test_delivers_one_message(clock: MutableClock, install: Install) -> None:
    channel = install()
    code, out = _run(clock, "--channel", "feishu")
    assert code == 0
    assert "已送达" in out
    (event,) = channel.sent
    assert (event.cat, event.ts_ms) == ("system", clock.now_ms())
    assert "测试" in event.title
    assert "ops-test" in "".join(event.lines)
    assert channel.closed == 1


def test_not_delivered(
    clock: MutableClock, install: Install, caplog: pytest.LogCaptureFixture
) -> None:
    channel = install(SendResult(ok=False, status=403, error="机器人被停用"))
    code, out = _run(clock, "--channel", "feishu")
    assert code == 1
    assert "没有送达" in out
    assert "机器人被停用" in out
    assert channel.closed == 1
    assert "test-only-hook" not in out + logged(caplog)


@pytest.mark.parametrize(
    ("channel", "needed"),
    [
        ("telegram", ("RELAY_OPS_TELEGRAM_BOT_TOKEN", "RELAY_OPS_TELEGRAM_CHAT_ID")),
        ("wecom", ("RELAY_OPS_WECOM_WEBHOOK",)),
    ],
)
def test_channel_without_configuration(
    clock: MutableClock, channel: str, needed: tuple[str, ...]
) -> None:
    code, out = _run(clock, "--channel", channel)
    assert code == 2
    assert all(name in out for name in needed)
    assert "NOTIFY_" not in out.replace("RELAY_OPS_", "")


@pytest.mark.parametrize("argv", [(), ("--channel", "email")])
def test_usage_errors(clock: MutableClock, argv: tuple[str, ...]) -> None:
    assert _run(clock, *argv)[0] == 2


def test_bad_configuration_exits_2(clock: MutableClock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_OPS_FEISHU_WEBHOOK", "http://plain.invalid/x")
    assert _run(clock, "--channel", "feishu")[0] == 2
