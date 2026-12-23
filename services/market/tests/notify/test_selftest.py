"""`notify-test` 的实现函数：给指定渠道发一条自检消息并报告结果（respx 拦截，不连网）。"""

from __future__ import annotations

import json
import logging

import httpx
import pytest
import respx

from market.config import Settings
from market.notify.selftest import NotifyTestReport, run_notify_test

from .fakes import (
    FAKE_FEISHU_HOOK,
    FAKE_WECOM_HOOK,
    T0,
    FakeChannel,
    FakeSleep,
    assert_no_secrets,
    log_dump,
    rules_cfg,
)

BASE = {"RELAY_INGEST_SECRET": "unit-test-secret"}
WECOM = {**BASE, "NOTIFY_WECOM_WEBHOOK": FAKE_WECOM_HOOK, "NOTIFY_MIN_SEVERITY": "alert"}


def _settings(values: dict[str, str]) -> Settings:
    return Settings.model_validate(values)


async def test_unknown_channel_names_are_explained() -> None:
    report = await run_notify_test(_settings(WECOM), "slack")
    assert report == NotifyTestReport(
        channel="slack", ok=False, detail="没有这个渠道。可选：telegram、feishu、wecom"
    )


@pytest.mark.parametrize(
    ("channel", "variables"),
    [
        ("telegram", "NOTIFY_TELEGRAM_BOT_TOKEN、NOTIFY_TELEGRAM_CHAT_ID"),
        ("feishu", "NOTIFY_FEISHU_WEBHOOK"),
    ],
)
async def test_unconfigured_channels_say_which_variables_to_set(
    channel: str, variables: str
) -> None:
    report = await run_notify_test(_settings(WECOM), channel)
    assert (report.channel, report.ok) == (channel, False)
    assert report.detail == f"这个渠道还没有配置。需要设置环境变量：{variables}"


@respx.mock
async def test_a_configured_channel_gets_one_test_message() -> None:
    route = respx.post(FAKE_WECOM_HOOK).respond(200, json={"errcode": 0, "errmsg": "ok"})
    report = await run_notify_test(_settings(WECOM), "wecom", now_ms=T0)
    assert report == NotifyTestReport(channel="wecom", ok=True, detail="已送达（发送 1 次）")
    assert route.call_count == 1
    content = json.loads(route.calls.last.request.content)["text"]["content"]
    assert content.splitlines()[0] == "【告警 · 系统】推送自检：这是一条测试消息"
    assert "12-19 00:00 UTC" in content


@respx.mock
async def test_transient_failures_are_retried(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    route = respx.post(FAKE_WECOM_HOOK).mock(
        side_effect=[
            httpx.Response(200, json={"errcode": -1, "errmsg": "system busy"}),
            httpx.Response(200, json={"errcode": 0, "errmsg": "ok"}),
        ]
    )
    sleep = FakeSleep()
    report = await run_notify_test(_settings(WECOM), "wecom", sleep=sleep)
    assert report == NotifyTestReport(channel="wecom", ok=True, detail="已送达（发送 2 次）")
    assert (route.call_count, sleep.calls) == (2, [1.0])
    assert_no_secrets(log_dump(caplog), caplog.text, report.detail)


@respx.mock
async def test_a_rejected_message_reports_the_reason_without_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(FAKE_FEISHU_HOOK).respond(
        200, json={"code": 19024, "msg": f"Key Words Not Found ({FAKE_FEISHU_HOOK})"}
    )
    settings = _settings({**BASE, "NOTIFY_FEISHU_WEBHOOK": FAKE_FEISHU_HOOK})
    report = await run_notify_test(settings, "feishu", sleep=FakeSleep())
    assert report.ok is False
    assert report.detail == (
        "没有送达（发送 1 次）：HTTP 200 飞书错误码 19024 Key Words Not Found (***)"
    )
    assert_no_secrets(log_dump(caplog), caplog.text, report.detail)


async def test_the_channel_is_closed_afterwards_even_when_sending_blows_up() -> None:
    channel = FakeChannel("wecom", script=[RuntimeError("boom")])
    report = await run_notify_test(
        _settings(WECOM), "wecom", cfg=rules_cfg(), sleep=FakeSleep(), channel_override=channel
    )
    assert (report.ok, report.detail) == (False, "没有送达（发送 1 次）：渠道异常: RuntimeError")
    assert channel.closed == 1
    assert len(channel.sent) == 1


async def test_the_test_event_ignores_severity_and_category_filters() -> None:
    channel = FakeChannel("wecom")
    cfg = rules_cfg()  # NOTIFY_MIN_SEVERITY=alert；自检消息不走过滤，直接发
    report = await run_notify_test(
        _settings(WECOM), "wecom", cfg=cfg, now_ms=T0, channel_override=channel
    )
    assert report.ok
    assert len(channel.sent) == 1
