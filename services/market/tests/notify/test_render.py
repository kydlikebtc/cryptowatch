"""事件 → 消息文本的排版（纯函数）：结构、截断、控制字符、按字节收紧。"""

from __future__ import annotations

from market.notify.render import (
    MAX_LINE_CHARS,
    MAX_LINES,
    MAX_TITLE_CHARS,
    Rendered,
    bullet_lines,
    fit_utf8,
    plain_text,
    render,
)

from .fakes import CAT_NAMES, T0, make_event


def test_renders_heading_bullets_context_and_footer() -> None:
    rendered = render(make_event(), CAT_NAMES)

    assert rendered == Rendered(
        heading="【告警 · 结构 · 向上】4H 箱体向上破位",
        bullets=("量能 1.82 倍，温和放量", "TP1 98,500 / TP2 99,300"),
        context="背景：4H 向上破位后第 1 小时",
        footer="现价 97,275 · 12-19 00:00 UTC",
    )
    assert plain_text(rendered) == (
        "【告警 · 结构 · 向上】4H 箱体向上破位\n"
        "· 量能 1.82 倍，温和放量\n"
        "· TP1 98,500 / TP2 99,300\n"
        "背景：4H 向上破位后第 1 小时\n"
        "现价 97,275 · 12-19 00:00 UTC"
    )


def test_neutral_event_without_price_or_context_omits_those_parts() -> None:
    event = make_event(
        "data_health:okx.rest",
        rule_id="data_health",
        cat="system",
        severity="info",
        direction=0,
        price=None,
        context=None,
        lines=(),
        title="OKX 行情接口连续 5 分钟不可用",
        ts_ms=T0 + 3_723_000,
    )
    rendered = render(event, CAT_NAMES)
    assert rendered.heading == "【提示 · 系统】OKX 行情接口连续 5 分钟不可用"
    assert (rendered.bullets, rendered.context) == ((), None)
    assert rendered.footer == "12-19 01:02 UTC"
    assert plain_text(rendered).count("\n") == 1


def test_severity_direction_and_unknown_category_labels() -> None:
    warn_down = render(make_event(severity="warn", direction=-1), CAT_NAMES)
    assert warn_down.heading.startswith("【留意 · 结构 · 向下】")
    assert render(make_event(), {}).heading.startswith("【告警 · structure · 向上】")


def test_overlong_fields_are_clipped_and_extra_lines_folded() -> None:
    event = make_event(
        title="标" * 500,
        lines=[f"第 {i} 行" + "长" * 600 for i in range(30)],
        context="境" * 900,
    )
    rendered = render(event, CAT_NAMES)

    assert len(rendered.heading) <= MAX_TITLE_CHARS + 20
    assert rendered.heading.endswith("…")
    assert len(rendered.bullets) == MAX_LINES
    assert all(len(line) <= MAX_LINE_CHARS and line.endswith("…") for line in rendered.bullets)
    assert rendered.hidden == 30 - MAX_LINES
    assert bullet_lines(rendered)[-1] == f"（另有 {30 - MAX_LINES} 条明细未列出）"
    assert rendered.context is not None
    assert len(rendered.context) <= MAX_LINE_CHARS + 3
    assert len(plain_text(rendered)) < 4_096  # Telegram 的正文上限


def test_control_characters_cannot_break_the_layout() -> None:
    event = make_event(title="标题\r第二段\t\x00尾巴\u202e反转", lines=("要点\x1b[31m红",))
    rendered = render(event, CAT_NAMES)
    text = plain_text(rendered)
    assert text.count("\n") == 3  # 标题、要点、背景、页脚：行数只由结构决定
    for bad in ("\r", "\t", "\x00", "\x1b", "\u202e"):
        assert bad not in text


def test_fit_utf8_drops_trailing_bullets_before_cutting_text() -> None:
    rendered = render(make_event(lines=["要点" * 100 for _ in range(8)]), CAT_NAMES)
    assert len(plain_text(rendered).encode()) > 2_048

    text = fit_utf8(rendered, 2_048)

    assert len(text.encode()) <= 2_048
    lines = text.split("\n")
    assert lines[0] == rendered.heading
    assert lines[-1] == rendered.footer  # 页脚与背景保住，砍的是靠后的要点
    assert lines[-2] == rendered.context
    assert 1 <= sum(line.startswith("· ") for line in lines) < 8
    assert "未列出" in text


def test_fit_utf8_hard_cuts_on_a_character_boundary_when_nothing_else_helps() -> None:
    rendered = render(make_event(title="题" * 120, lines=(), context=None), CAT_NAMES)
    text = fit_utf8(rendered, 100)
    assert len(text.encode()) <= 100
    assert text.endswith("…")
    text.encode().decode()  # 没有切出半个汉字
    assert fit_utf8(rendered, 10_000) == plain_text(rendered)
