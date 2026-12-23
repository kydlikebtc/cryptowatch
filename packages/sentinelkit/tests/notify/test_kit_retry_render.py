"""退避与重试循环（纯逻辑）、消息排版。"""

from __future__ import annotations

import pytest

from sentinelkit.notify.render import (
    MAX_LINE_CHARS,
    MAX_LINES,
    bullet_lines,
    fit_utf8,
    plain_text,
    render,
)
from sentinelkit.notify.retry import backoff_s, pause_s, send_with_retry
from sentinelkit.notify.types import Channel, SendResult

from ..kit_fakes import engine_cfg, event, events_named
from .notify_fakes import BUSY, CAT_NAMES, REJECTED, FakeChannel, FakeSleep

RULES = engine_cfg().notify
UNKNOWN = SendResult(ok=False, retryable=True, error="读超时", uncertain=True)


def test_backoff_doubles_up_to_the_ceiling_and_honours_retry_after() -> None:
    assert [backoff_s(n, RULES) for n in (0, 1, 2, 3, 6, 5000)] == [1, 1, 2, 4, 30, 30]
    assert backoff_s(1, RULES, retry_after_s=7.0) == 7.0
    assert backoff_s(1, RULES, retry_after_s=700.0) == 30.0


def test_pause_waits_as_asked_within_limits() -> None:
    def asked(seconds: float | None) -> SendResult:
        return SendResult(ok=False, retryable=True, retry_after_s=seconds)

    assert [pause_s(asked(s), RULES) for s in (None, 5.0, 90.0, 9_999.0)] == [30, 30, 90, 600]


@pytest.mark.parametrize(
    ("script", "attempts", "ok", "waits"),
    [
        ([], 1, True, []),
        ([BUSY, BUSY], 3, True, [1.0, 2.0]),
        ([BUSY] * 9, 4, False, [1.0, 2.0, 4.0]),
        ([REJECTED], 1, False, []),
        ([UNKNOWN, UNKNOWN, UNKNOWN], 2, False, [1.0]),  # 对方可能已收到：至多重发一次
        ([SendResult(ok=False, retryable=True, retry_after_s=120.0)], 1, False, []),
        ([RuntimeError("内部错误")], 1, False, []),
    ],
)
async def test_send_with_retry(
    script: list[SendResult | Exception], attempts: int, ok: bool, waits: list[float]
) -> None:
    channel, sleep = FakeChannel(script=script), FakeSleep()
    assert isinstance(channel, Channel)
    outcome = await send_with_retry(channel, event(), RULES, sleep)
    assert (outcome.attempts, outcome.result.ok, sleep.calls) == (attempts, ok, waits)


async def test_channel_exception_text_is_not_leaked(caplog: pytest.LogCaptureFixture) -> None:
    channel = FakeChannel(script=[RuntimeError("https://hooks.invalid/secret")])
    outcome = await send_with_retry(channel, event(), RULES, FakeSleep())
    assert outcome.result.error == "渠道异常: RuntimeError"
    assert events_named(caplog, "notify_channel_raised")
    assert "secret" not in caplog.text


# ---------------------------------------------------------------- 排版
def test_render_four_sections() -> None:
    shown = render(event(context="背景一句话", severity="alert"), CAT_NAMES)
    assert plain_text(shown).splitlines() == [
        "【告警 · 类别-positioning · 向上】读数越线",
        "· 第一行",
        "· 第二行",
        "背景：背景一句话",
        "现价 97,275 · 12-19 00:00 UTC",
    ]
    bare = render(event(direction=0, price=None, severity="info"), {})
    assert bare.heading == "【提示 · positioning】读数越线"
    assert (bare.context, bare.footer) == (None, "12-19 00:00 UTC")


def test_long_text_is_clipped_and_extra_lines_folded() -> None:
    lines = ["长" * (MAX_LINE_CHARS + 5), *(f"第 {i} 条" for i in range(MAX_LINES + 2))]
    shown = render(event(lines=lines), CAT_NAMES)
    assert len(shown.bullets) == MAX_LINES
    assert shown.bullets[0].endswith("…")
    assert len(shown.bullets[0]) == MAX_LINE_CHARS
    assert bullet_lines(shown)[-1] == "（另有 3 条明细未列出）"


def test_fit_utf8_folds_bullets_before_cutting_hard() -> None:
    shown = render(event(lines=["中" * 100] * 5), CAT_NAMES)
    folded = fit_utf8(shown, 500)
    assert len(folded.encode()) <= 500
    assert "条明细未列出" in folded
    assert folded.endswith("UTC")
    tiny = fit_utf8(shown, 20)
    assert len(tiny.encode()) <= 20
    assert tiny.endswith("…")
