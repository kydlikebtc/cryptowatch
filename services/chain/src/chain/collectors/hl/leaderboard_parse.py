"""排行榜文件的增量解析：边下载边切出一行一行，任何时候内存里都只有还没切完的那一小段原文。

文件是一个对象 `{"leaderboardRows": [行, 行, ...]}`（约 40 MB、约 4.9 万行，未文档化）。
整份 `json.loads` 会同时持有原文与全部嵌套字典，峰值超过规格的 150 MB。
"""

from __future__ import annotations

import json
from typing import Any, Final

from chain.collectors.hl.values import (
    PCT,
    as_list,
    as_mapping,
    need_address,
    need_float,
    need_non_negative,
)
from chain.domain import HlLeaderRow, LeaderWindow
from netkit import ResponseFormatError

__all__ = ["LeaderRowScanner", "parse_leader_row"]

_ROWS_KEY: Final = '"leaderboardRows"'
_SKIP: Final = " \t\r\n,"
_WINDOWS: Final = ("day", "week", "month", "allTime")
_WINDOW_PARTS: Final = 2
_MAX_PENDING_CHARS: Final = 262_144
"""切不出一行时最多攒这么多字符（一行实际不到 1 KB）；超过说明格式已经变了。"""
_MAX_ERROR_SAMPLES: Final = 3


class LeaderRowScanner:
    """喂进去文本片段，吐出解析好的行；坏行跳过并计数。"""

    def __init__(self) -> None:
        self._decoder = json.JSONDecoder()
        self._pending = ""
        self._in_rows = False
        self._done = False
        self.ok_rows = 0
        self.bad_rows = 0
        self.errors: tuple[str, ...] = ()

    @property
    def done(self) -> bool:
        """数组已经闭合。"""
        return self._done

    def feed(self, text: str) -> list[HlLeaderRow]:
        """处理下一段文本，返回这一段里新切出来的行。

        Raises:
            ResponseFormatError: 找不到行数组，或长时间切不出一行。
        """
        if self._done:
            return []
        self._pending += text
        if not self._in_rows and not self._enter_rows():
            return []
        rows = self._drain()
        if len(self._pending) > _MAX_PENDING_CHARS:
            raise ResponseFormatError("排行榜: 切不出完整的行，格式可能已改变")
        return rows

    def close(self) -> None:
        """文本已经喂完；数组没有闭合说明文件不完整，抛 `ResponseFormatError`。"""
        if not self._done:
            raise ResponseFormatError(f"排行榜: 文件不完整，只读到 {self.ok_rows} 行")

    def _enter_rows(self) -> bool:
        """定位到行数组的 `[` 之后；还没出现返回 False。"""
        key = self._pending.find(_ROWS_KEY)
        start = self._pending.find("[", key + len(_ROWS_KEY)) if key >= 0 else -1
        if start < 0:
            if len(self._pending) > _MAX_PENDING_CHARS:
                raise ResponseFormatError("排行榜: 没有 leaderboardRows 数组")
            return False
        self._pending = self._pending[start + 1 :]
        self._in_rows = True
        return True

    def _drain(self) -> list[HlLeaderRow]:
        rows: list[HlLeaderRow] = []
        text, pos = self._pending, 0
        while True:
            while pos < len(text) and text[pos] in _SKIP:
                pos += 1
            if pos >= len(text):
                break
            if text[pos] == "]":
                self._done = True
                text, pos = "", 0
                break
            try:
                raw, pos = self._decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                break  # 这一行还没收全，等下一段
            row = self._parse(raw)
            if row is not None:
                rows.append(row)
        self._pending = text[pos:]
        return rows

    def _parse(self, raw: Any) -> HlLeaderRow | None:
        try:
            row = parse_leader_row(raw)
        except ResponseFormatError as exc:
            self.bad_rows += 1
            if len(self.errors) < _MAX_ERROR_SAMPLES:
                self.errors = (*self.errors, str(exc))
            return None
        self.ok_rows += 1
        return row


def parse_leader_row(raw: object) -> HlLeaderRow:
    """一行：`{ethAddress, accountValue, displayName, windowPerformances}`。

    `windowPerformances` 是 `[[窗口名, {pnl, roi, vlm}], ...]`；`roi` 是小数，换成百分数。
    多出来的字段与窗口忽略。
    """
    row = as_mapping(raw, "leaderboardRows[]")
    windows: dict[str, LeaderWindow] = {}
    for item in as_list(row.get("windowPerformances"), "windowPerformances"):
        pair = as_list(item, "windowPerformances[]")
        if len(pair) == _WINDOW_PARTS and pair[0] in _WINDOWS:
            windows[pair[0]] = _parse_window(pair[1])
    missing = [name for name in _WINDOWS if name not in windows]
    if missing:
        raise ResponseFormatError(f"windowPerformances: 缺少窗口 {missing}")
    name = row.get("displayName")
    return HlLeaderRow(
        address=need_address(row.get("ethAddress"), "ethAddress"),
        account_value_usd=need_float(row, "accountValue"),
        display_name=name.strip() or None if isinstance(name, str) else None,
        day=windows["day"],
        week=windows["week"],
        month=windows["month"],
        all_time=windows["allTime"],
    )


def _parse_window(raw: object) -> LeaderWindow:
    window = as_mapping(raw, "windowPerformances[][1]")
    return LeaderWindow(
        pnl_usd=need_float(window, "pnl"),
        roi_pct=need_float(window, "roi") * PCT,
        vlm_usd=need_non_negative(window, "vlm"),
    )
