"""从官方日程页里取文字：按条件取元素、取表格行。只用标准库 `html.parser`，不执行也不渲染。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from html.parser import HTMLParser
from typing import Final

__all__ = ["Pick", "element_texts", "table_rows"]

Pick = Callable[[str, Mapping[str, str]], str | None]
"""(标签名, 属性) → 要取就返回一个标记名，不取返回 None。"""

_INVISIBLE: Final = frozenset({"script", "style"})
_CELLS: Final = frozenset({"td", "th"})


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _TextParser(HTMLParser):
    """跳过脚本与样式，其余文字交给子类。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _INVISIBLE:
            self._hidden += 1
        else:
            self.on_start(tag, {name: value or "" for name, value in attrs})

    def handle_endtag(self, tag: str) -> None:
        if tag in _INVISIBLE:
            self._hidden = max(0, self._hidden - 1)
        else:
            self.on_end(tag)

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.on_text(data)

    def on_start(self, tag: str, attrs: Mapping[str, str]) -> None:
        raise NotImplementedError

    def on_end(self, tag: str) -> None:
        raise NotImplementedError

    def on_text(self, data: str) -> None:
        raise NotImplementedError


class _Elements(_TextParser):
    def __init__(self, pick: Pick) -> None:
        super().__init__()
        self._pick = pick
        self._open: tuple[str, str] | None = None  # (标签名, 标记名)
        self._depth = 0
        self._parts: list[str] = []
        self.found: list[tuple[str, str]] = []

    def on_start(self, tag: str, attrs: Mapping[str, str]) -> None:
        if self._open is not None:
            self._depth += tag == self._open[0]
            return
        label = self._pick(tag, attrs)
        if label is not None:
            self._open, self._depth, self._parts = (tag, label), 1, []

    def on_end(self, tag: str) -> None:
        if self._open is None or tag != self._open[0]:
            return
        self._depth -= 1
        if self._depth == 0:
            self.flush()

    def on_text(self, data: str) -> None:
        if self._open is not None:
            self._parts.append(data)

    def flush(self) -> None:
        if self._open is not None:
            self.found.append((self._open[1], _clean(self._parts)))
            self._open = None


class _Rows(_TextParser):
    def __init__(self) -> None:
        super().__init__()
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self.found: list[tuple[str, ...]] = []

    def on_start(self, tag: str, attrs: Mapping[str, str]) -> None:
        if tag == "tr":
            self._end_row()
            self._row = []
        elif tag in _CELLS and self._row is not None:
            self._end_cell()
            self._cell = []

    def on_end(self, tag: str) -> None:
        if tag in _CELLS:
            self._end_cell()
        elif tag in ("tr", "table"):
            self._end_row()

    def on_text(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def _end_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append(_clean(self._cell))
        self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row:
            self.found.append(tuple(self._row))
        self._row = None

    def flush(self) -> None:
        self._end_row()


def element_texts(page: str, pick: Pick) -> list[tuple[str, str]]:
    """按文档顺序返回 `(标记名, 元素内全部文字)`；命中的元素内部不再单独匹配。"""
    parser = _Elements(pick)
    parser.feed(page)
    parser.close()
    parser.flush()
    return parser.found


def table_rows(page: str) -> list[tuple[str, ...]]:
    """页面里全部表格的行，每行是各单元格的文字；空行与表格外的内容不要。"""
    parser = _Rows()
    parser.feed(page)
    parser.close()
    parser.flush()
    return parser.found
