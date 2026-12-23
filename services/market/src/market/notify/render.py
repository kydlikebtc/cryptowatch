"""哨兵事件 → 消息文本的排版（纯函数；各渠道在此之上套自己的格式与转义）。

结构固定四段：标题行（严重度 · 类别 · 方向 + 事件标题）、要点行、背景行（事件的上下文行）、
页脚（现价与事件时刻）。行数只由事件的结构决定：文案里的控制字符一律换成空格，过长的字段截断，
过多的要点折叠成一句「另有 N 条」——事件文案再怪也撑不破版面。

这里的长度上限是排版常量（由各渠道的正文上限反推），不是业务阈值，所以不进规则文件。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final

from contract import SentinelCat, SentinelEvent, Severity
from market.sentinel.texts import dir_word, fmt_usd

__all__ = [
    "MAX_LINES",
    "MAX_LINE_CHARS",
    "MAX_TITLE_CHARS",
    "SEVERITY_LABELS",
    "Rendered",
    "bullet_lines",
    "fit_utf8",
    "plain_text",
    "render",
]

MAX_TITLE_CHARS: Final = 120
MAX_LINE_CHARS: Final = 240
MAX_LINES: Final = 10
"""标题、单行、要点条数的上限：合计不到 3,000 字，低于 Telegram 正文的 4,096 字上限。"""
SEVERITY_LABELS: Final[Mapping[Severity, str]] = MappingProxyType(
    {"info": "提示", "warn": "留意", "alert": "告警"}
)
_ELLIPSIS: Final = "…"
_BULLET: Final = "· "
_MS_PER_S: Final = 1000


@dataclass(frozen=True, slots=True)
class Rendered:
    """排好版的一条消息（纯文本，未做任何渠道转义）。

    Attributes:
        heading: 标题行，如「【告警 · 结构 · 向上】4H 箱体向上破位」。
        bullets: 要点行（不带项目符号）。
        hidden: 没列出的要点条数（超过上限被折叠的）。
        context: 背景行（「背景：…」）；事件没有上下文为 None。
        footer: 页脚：现价与事件时刻（UTC）。
    """

    heading: str
    bullets: tuple[str, ...]
    context: str | None
    footer: str
    hidden: int = 0


def _clean(text: str) -> str:
    """控制字符、不可见的方向控制符等一律换成空格（契约已禁止换行，这里再兜一层）。"""
    return "".join(ch if ch.isprintable() else " " for ch in text).strip()


def _clip(text: str, limit: int) -> str:
    cleaned = _clean(text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + _ELLIPSIS


def _when(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / _MS_PER_S, tz=UTC).strftime("%m-%d %H:%M UTC")


def render(event: SentinelEvent, cat_names: Mapping[SentinelCat, str]) -> Rendered:
    """把事件排成四段。

    Args:
        cat_names: 类别 → 中文名（规则文件的 `categories`）；查不到就用类别标识本身。
    """
    tags = (
        SEVERITY_LABELS[event.severity],
        cat_names.get(event.cat, event.cat),
        dir_word(event.dir),
    )
    heading = f"【{' · '.join(tag for tag in tags if tag)}】{_clip(event.title, MAX_TITLE_CHARS)}"
    context = None if event.context is None else f"背景：{_clip(event.context, MAX_LINE_CHARS)}"
    price = () if event.price is None else (f"现价 {fmt_usd(event.price)}",)
    return Rendered(
        heading=heading,
        bullets=tuple(_clip(line, MAX_LINE_CHARS) for line in event.lines[:MAX_LINES]),
        context=context,
        footer=" · ".join((*price, _when(event.ts_ms))),
        hidden=max(0, len(event.lines) - MAX_LINES),
    )


def bullet_lines(rendered: Rendered) -> tuple[str, ...]:
    """带项目符号的要点行；有被折叠的要点时末尾加一句说明。"""
    shown = tuple(f"{_BULLET}{line}" for line in rendered.bullets)
    if rendered.hidden == 0:
        return shown
    return (*shown, f"（另有 {rendered.hidden} 条明细未列出）")


def plain_text(rendered: Rendered) -> str:
    """纯文本版：每段一行，用换行连接。"""
    context = () if rendered.context is None else (rendered.context,)
    return "\n".join((rendered.heading, *bullet_lines(rendered), *context, rendered.footer))


def fit_utf8(rendered: Rendered, limit_bytes: int) -> str:
    """不超过 `limit_bytes` 个 UTF-8 字节的纯文本版（企业微信按字节限长）。

    先从后往前折叠要点（标题、背景、页脚保住）；要点折完还超长，才在字符边界上硬截断。
    """
    candidate = rendered
    while len(plain_text(candidate).encode()) > limit_bytes and candidate.bullets:
        candidate = replace(candidate, bullets=candidate.bullets[:-1], hidden=candidate.hidden + 1)
    text = plain_text(candidate)
    encoded = text.encode()
    if len(encoded) <= limit_bytes:
        return text
    room = max(0, limit_bytes - len(_ELLIPSIS.encode()))
    return encoded[:room].decode("utf-8", errors="ignore") + _ELLIPSIS
