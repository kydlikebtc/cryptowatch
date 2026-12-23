"""哨兵事件 → 消息文本的排版。实现在 `sentinelkit.notify.render`，这里原样再导出。"""

from __future__ import annotations

from sentinelkit.notify.render import (
    MAX_LINE_CHARS,
    MAX_LINES,
    MAX_TITLE_CHARS,
    SEVERITY_LABELS,
    Rendered,
    bullet_lines,
    fit_utf8,
    plain_text,
    render,
)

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
