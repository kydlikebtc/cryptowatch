"""按配置构造渠道，以及三个真实渠道经调度器走一遍时密钥不外泄（respx 拦截，全程不连网）。"""

from __future__ import annotations

import json
import logging

import httpx
import pytest
import respx

from market.config import Settings
from market.notify.channels import CHANNEL_ENV, build_channel
from market.notify.dispatcher import Dispatcher, build_channels
from market.notify.feishu import feishu_sign
from market.notify.types import Channel
from market.sentinel.types import CHANNEL_NAMES

from .fakes import (
    FAKE_CHAT,
    FAKE_FEISHU_HOOK,
    FAKE_FEISHU_SECRET,
    FAKE_TOKEN,
    FAKE_WECOM_HOOK,
    T0,
    FakeSleep,
    FakeStore,
    assert_no_secrets,
    log_dump,
    make_event,
    rules_cfg,
    running,
    until,
)

BASE = {"RELAY_INGEST_SECRET": "unit-test-secret"}
ALL = {
    **BASE,
    "NOTIFY_TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
    "NOTIFY_TELEGRAM_CHAT_ID": FAKE_CHAT,
    "NOTIFY_FEISHU_WEBHOOK": FAKE_FEISHU_HOOK,
    "NOTIFY_FEISHU_SECRET": FAKE_FEISHU_SECRET,
    "NOTIFY_WECOM_WEBHOOK": FAKE_WECOM_HOOK,
}
# 这个地址只出现在 respx 的拦截规则里：respx 换掉了传输层，请求不会离开本进程。
TG_SEND = f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"


def _settings(values: dict[str, str]) -> Settings:
    return Settings.model_validate(values)


async def _close(channels: tuple[Channel, ...]) -> None:
    for channel in channels:
        await channel.aclose()


async def test_nothing_configured_builds_nothing() -> None:
    assert build_channels(_settings(BASE)) == ()
    for name in CHANNEL_NAMES:
        assert build_channel(name, _settings(BASE), rules_cfg()) is None


async def test_only_configured_channels_are_built_in_fixed_order() -> None:
    everything = build_channels(_settings(ALL))
    only_wecom = build_channels(_settings({**BASE, "NOTIFY_WECOM_WEBHOOK": FAKE_WECOM_HOOK}))
    try:
        assert [c.name for c in everything] == ["telegram", "feishu", "wecom"]
        assert all(isinstance(c, Channel) for c in everything)
        assert [c.name for c in only_wecom] == ["wecom"]
    finally:
        await _close(everything + only_wecom)


def test_every_channel_lists_the_variables_that_enable_it() -> None:
    assert set(CHANNEL_ENV) == set(CHANNEL_NAMES)
    fields = {f.validation_alias for f in Settings.model_fields.values()}
    assert {name for names in CHANNEL_ENV.values() for name in names} <= fields


@respx.mock
async def test_built_channels_talk_to_their_own_endpoints(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    telegram = respx.post(TG_SEND).respond(200, json={"ok": True, "result": {}})
    feishu = respx.post(FAKE_FEISHU_HOOK).respond(200, json={"code": 0, "msg": "success"})
    wecom = respx.post(FAKE_WECOM_HOOK).respond(200, json={"errcode": 0, "errmsg": "ok"})
    channels = build_channels(_settings(ALL))
    try:
        results = [await channel.send(make_event()) for channel in channels]
    finally:
        await _close(channels)
    assert [r.ok for r in results] == [True, True, True]
    assert (telegram.call_count, feishu.call_count, wecom.call_count) == (1, 1, 1)
    assert json.loads(telegram.calls.last.request.content)["chat_id"] == FAKE_CHAT
    signed = json.loads(feishu.calls.last.request.content)
    assert signed["sign"] == feishu_sign(int(signed["timestamp"]), FAKE_FEISHU_SECRET)
    assert abs(int(signed["timestamp"]) - T0 // 1000) < 400 * 86_400  # 用的是系统时钟，秒
    assert telegram.calls.last.request.headers["user-agent"] == "market-collector/0.1"
    assert_no_secrets(log_dump(caplog), caplog.text)


@respx.mock
async def test_secrets_stay_out_of_logs_errors_and_delivery_records(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """三个真实渠道 + 调度器整条链路，渠道以各种方式失败并把密钥回显在响应里。"""
    caplog.set_level(logging.DEBUG)
    respx.post(TG_SEND).mock(
        side_effect=[
            httpx.ConnectError(f"connect failed: {TG_SEND}"),
            httpx.Response(
                429,
                json={
                    "ok": False,
                    "description": f"Too Many Requests for bot{FAKE_TOKEN}",
                    "parameters": {"retry_after": 2},
                },
            ),
            httpx.Response(401, json={"ok": False, "description": f"Unauthorized {FAKE_TOKEN}"}),
        ]
    )
    respx.post(FAKE_FEISHU_HOOK).respond(
        200, json={"code": 19021, "msg": f"sign fail {FAKE_FEISHU_HOOK} {FAKE_FEISHU_SECRET}"}
    )
    respx.post(FAKE_WECOM_HOOK).mock(
        side_effect=[
            httpx.ReadTimeout(FAKE_WECOM_HOOK),
            httpx.Response(200, json={"errcode": 93000, "errmsg": f"bad url {FAKE_WECOM_HOOK}"}),
        ]
    )
    channels = build_channels(_settings(ALL))
    store, sleep = FakeStore(), FakeSleep()
    dispatcher = Dispatcher(
        channels, store.as_store(), rules_cfg(), "info", now_ms=lambda: T0, sleep=sleep
    )
    event = make_event()
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 3)
    await dispatcher.aclose()

    rows = {channel: row for (_, channel), row in store.rows.items()}
    assert {c: r.status for c, r in rows.items()} == dict.fromkeys(CHANNEL_NAMES, "failed")
    assert rows["telegram"].error == "HTTP 401 Unauthorized ***"
    assert rows["telegram"].attempts == 3
    assert rows["feishu"].error == "HTTP 200 飞书错误码 19021 sign fail *** ***"
    assert rows["wecom"].error == "HTTP 200 企业微信错误码 93000 bad url ***"
    assert sorted(sleep.calls) == [1.0, 1.0, 2.0]  # 连不上 1 秒、429 听渠道的 2 秒、企微超时 1 秒
    everything = log_dump(caplog) + caplog.text + repr(list(store.rows.values()))
    assert_no_secrets(everything)
    assert "***" in everything  # 确实有东西被遮住了：这个断言不是空转
    assert any(r.name == "httpx" for r in caplog.records)  # httpx 的请求日志也在检查范围内
