"""三个渠道的构造、请求体与响应判定，自检命令，以及密钥不外泄（respx 拦截，不连网）。"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
import respx
from pydantic import SecretStr

from contract import SentinelEvent
from netkit import RenewingClient
from sentinelkit import CHANNEL_NAMES, EngineCfg
from sentinelkit.notify.channels import CHANNEL_ENV, build_channel, build_channels
from sentinelkit.notify.feishu import feishu_payload, feishu_result, feishu_sign
from sentinelkit.notify.http import HttpReply, build_client, post_json, redact, secret_parts
from sentinelkit.notify.selftest import NotifyTestReport, run_notify_test
from sentinelkit.notify.telegram import telegram_payload, telegram_result
from sentinelkit.notify.webhook import WebhookChannel
from sentinelkit.notify.wecom import WECOM_TEXT_MAX_BYTES, wecom_payload, wecom_result

from ..kit_fakes import T0, engine_cfg, event, events_named
from .notify_fakes import (
    ALL_CONFIGURED,
    CAT_NAMES,
    FAKE_CHAT,
    FAKE_FEISHU_HOOK,
    FAKE_FEISHU_SECRET,
    FAKE_TOKEN,
    FAKE_WECOM_HOOK,
    FakeChannel,
    FakeSettings,
    FakeSleep,
    assert_no_secrets,
)

CFG = engine_cfg()
# 只出现在 respx 的拦截规则里：respx 换掉了传输层，请求不会离开本进程。
TG_SEND = f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
WECOM_ONLY = FakeSettings(notify_wecom_webhook=SecretStr(FAKE_WECOM_HOOK))


# ---------------------------------------------------------------- 构造
async def test_only_configured_channels_are_built(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    assert build_channels(FakeSettings(), CFG) == ()
    assert events_named(caplog, "notify_channels_built")[0]["reason"] == "none_configured"
    built = build_channels(ALL_CONFIGURED, CFG)
    partial = build_channel(
        "telegram", FakeSettings(notify_telegram_bot_token=SecretStr(FAKE_TOKEN)), CFG
    )
    assert partial is None  # 只有令牌没有会话，不算配置好
    assert [c.name for c in built] == list(CHANNEL_NAMES) == list(CHANNEL_ENV)
    for channel in built:
        await channel.aclose()
    assert_no_secrets(caplog)


async def test_client_ignores_env_proxy_and_uses_the_given_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.invalid:1")
    client = build_client(FakeSettings(), 8.0)
    assert client.timeout == httpx.Timeout(8.0, connect=4.0, pool=4.0)
    assert isinstance(client, RenewingClient)  # 走代理也不会因为漏光连接池而永远推不出去
    assert (client.trust_env, client.follow_redirects) == (False, False)
    assert client.headers["user-agent"] == "kit-test/0.1"
    await client.aclose()


# ---------------------------------------------------------------- 真实渠道走一遍
@respx.mock
async def test_channels_talk_to_their_own_endpoints(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    telegram = respx.post(TG_SEND).respond(200, json={"ok": True, "result": {}})
    feishu = respx.post(FAKE_FEISHU_HOOK).respond(200, json={"code": 0, "msg": "success"})
    wecom = respx.post(FAKE_WECOM_HOOK).respond(200, json={"errcode": 0, "errmsg": "ok"})
    channels = build_channels(ALL_CONFIGURED, CFG)
    results = [await channel.send(event()) for channel in channels]
    for channel in channels:
        await channel.aclose()
    assert [r.ok for r in results] == [True, True, True]
    assert [r.call_count for r in (telegram, feishu, wecom)] == [1, 1, 1]
    signed = json.loads(feishu.calls.last.request.content)
    assert signed["sign"] == feishu_sign(int(signed["timestamp"]), FAKE_FEISHU_SECRET)
    assert any(r.name == "httpx" for r in caplog.records)  # httpx 自己的请求日志也在检查范围内
    assert_no_secrets(caplog)


@respx.mock
async def test_failures_never_leak_the_address(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    respx.post(FAKE_WECOM_HOOK).mock(
        side_effect=[
            httpx.ConnectError(f"connect failed: {FAKE_WECOM_HOOK}"),
            httpx.ReadTimeout(FAKE_WECOM_HOOK),
            httpx.Response(200, json={"errcode": 93000, "errmsg": f"bad url {FAKE_WECOM_HOOK}"}),
        ]
    )
    (channel,) = build_channels(WECOM_ONLY, CFG)
    lost, unknown, refused = [await channel.send(event()) for _ in range(3)]
    await channel.aclose()
    assert (lost.retryable, lost.uncertain) == (True, False)  # 没连上：肯定没发出去
    assert (unknown.retryable, unknown.uncertain) == (True, True)  # 可能已经送达
    assert (refused.retryable, refused.error) == (
        False,
        "HTTP 200 企业微信错误码 93000 bad url ***",
    )
    assert_no_secrets(caplog, *(r.error for r in (lost, unknown, refused)))


@respx.mock
async def test_post_json_enforces_the_total_time_limit() -> None:
    async def stall(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    respx.post("https://hooks.invalid/x").mock(side_effect=stall)
    async with httpx.AsyncClient(trust_env=False) as client:
        reply = await post_json(client, "https://hooks.invalid/x", {}, timeout_s=0.01)
    assert (reply.status, reply.failure, reply.uncertain) == (None, "TimeoutError", True)


async def test_crash_while_formatting_is_contained(caplog: pytest.LogCaptureFixture) -> None:
    def broken(shown: SentinelEvent) -> dict[str, str]:
        raise ValueError(f"排版出错 {FAKE_WECOM_HOOK}")

    channel = WebhookChannel(
        "wecom",
        build_client(FakeSettings(), 1.0),
        url=FAKE_WECOM_HOOK,
        secrets=secret_parts(FAKE_WECOM_HOOK),
        timeout_s=1.0,
        build_payload=broken,
        judge=wecom_result,
    )
    result = await channel.send(event())
    await channel.aclose()
    assert (result.ok, result.retryable, result.error) == (False, False, "内部错误: ValueError")
    (crashed,) = events_named(caplog, "notify_channel_crashed")
    assert crashed["detail"] == "排版出错 ***"
    assert_no_secrets(caplog, result.error)


# ---------------------------------------------------------------- 请求体与判定（纯函数）
def test_payloads_treat_event_text_literally() -> None:
    tricky = event(title="<b>x</b> & <at user_id=all>", context="背景")
    telegram = telegram_payload(tricky, FAKE_CHAT, CAT_NAMES)
    assert telegram["chat_id"] == FAKE_CHAT
    assert "&lt;b&gt;x&lt;/b&gt; &amp;" in telegram["text"]
    assert "<i>背景：背景</i>" in telegram["text"]
    feishu = feishu_payload(tricky, CAT_NAMES)
    assert "<at" not in json.dumps(feishu, ensure_ascii=False)
    assert "sign" not in feishu
    long = event(lines=["中" * 240] * 10)
    text = wecom_payload(long, CAT_NAMES)["text"]["content"]
    assert len(text.encode()) <= WECOM_TEXT_MAX_BYTES


@pytest.mark.parametrize(
    ("judge", "reply", "ok", "retryable"),
    [
        (telegram_result, HttpReply(200, {"ok": True}), True, False),
        (telegram_result, HttpReply(429, {"parameters": {"retry_after": 3}}), False, True),
        (telegram_result, HttpReply(401, {"description": "Unauthorized"}), False, False),
        (telegram_result, HttpReply(504, None), False, True),
        (feishu_result, HttpReply(200, {"code": 11232, "msg": "busy"}), False, True),
        (feishu_result, HttpReply(200, {"code": 19021}), False, False),
        (feishu_result, HttpReply(200, None), False, False),
        (wecom_result, HttpReply(200, {"errcode": 45009}), False, True),
        (wecom_result, HttpReply(200, {}), False, False),
        (telegram_result, HttpReply(None, None, "ConnectError"), False, True),
        (feishu_result, HttpReply(None, None, "ConnectError"), False, True),
        (wecom_result, HttpReply(None, None, "ReadTimeout", uncertain=True), False, True),
    ],
)
def test_response_judging(judge, reply: HttpReply, ok: bool, retryable: bool) -> None:  # type: ignore[no-untyped-def]
    result = judge(reply)
    assert (result.ok, result.retryable) == (ok, retryable)
    assert (result.error is None) is ok


def test_redaction_helpers() -> None:
    assert secret_parts(FAKE_WECOM_HOOK) == (FAKE_WECOM_HOOK, "test-only-key-0002")
    assert secret_parts("https://[::1/broken") == ("https://[::1/broken",)
    assert redact(f"x {FAKE_WECOM_HOOK} y", secret_parts(FAKE_WECOM_HOOK)) == "x *** y"


# ---------------------------------------------------------------- 自检
def _never() -> EngineCfg:
    raise AssertionError("渠道名不认得就不该去读规则文件")


async def test_selftest_explains_unknown_and_unconfigured_channels() -> None:
    unknown = await run_notify_test(FakeSettings(), "slack", _never)
    assert unknown == NotifyTestReport(
        "slack", False, "没有这个渠道。可选：telegram、feishu、wecom"
    )
    missing = await run_notify_test(FakeSettings(), "feishu", lambda: CFG)
    assert missing.detail == "这个渠道还没有配置。需要设置环境变量：NOTIFY_FEISHU_WEBHOOK"


@respx.mock
async def test_selftest_sends_one_message_and_closes_the_channel() -> None:
    route = respx.post(FAKE_WECOM_HOOK).respond(200, json={"errcode": 0, "errmsg": "ok"})
    report = await run_notify_test(WECOM_ONLY, "wecom", lambda: CFG, now_ms=T0)
    assert (report.ok, report.detail) == (True, "已送达（发送 1 次）")
    assert route.call_count == 1
    broken = FakeChannel("wecom", script=[RuntimeError("boom")])
    failed = await run_notify_test(
        WECOM_ONLY, "wecom", lambda: CFG, sleep=FakeSleep(), channel_override=broken
    )
    assert failed.detail == "没有送达（发送 1 次）：渠道异常: RuntimeError"
    assert broken.closed == 1
