"""HTML 抽取：按条件取元素文字、取表格行；对没闭合的标签有容忍度。"""

from __future__ import annotations

from collections.abc import Mapping

from market.p4.macro.htmltext import element_texts, table_rows


def _pick(tag: str, attrs: Mapping[str, str]) -> str | None:
    if tag == "h4":
        return "heading"
    return "month" if "m" in attrs.get("class", "").split() else None


def test_element_texts_in_document_order() -> None:
    page = (
        '<h4><a id="1">2027 <b>Meetings</b></a></h4><div class="x m"><strong> Jan\n uary</strong>'
        "</div><div>skip</div><div class='m'><div>nested</div> tail</div>"
    )
    assert element_texts(page, _pick) == [
        ("heading", "2027 Meetings"),
        ("month", "Jan uary"),
        ("month", "nested tail"),
    ]


def test_element_texts_ignores_scripts_and_decodes_entities() -> None:
    page = "<h4>A &amp; B&nbsp;C<script>var x = 1;</script><style>p{}</style></h4>"
    assert element_texts(page, _pick) == [("heading", "A & B C")]


def test_unclosed_element_is_still_reported() -> None:
    assert element_texts("<h4>2027 Meetings", _pick) == [("heading", "2027 Meetings")]


def test_table_rows() -> None:
    page = (
        "<table><tr><th>A</th><th>B</th></tr>"
        "<tr><td>1</td><td><b>2</b>\n</td></tr><tr></tr>"
        "<tr><td>3<td>4<tr><td>5</td></table><td>outside</td>"
    )
    assert table_rows(page) == [("A", "B"), ("1", "2"), ("3", "4"), ("5",)]


def test_no_table() -> None:
    assert table_rows("<p>Access Denied</p>") == []
