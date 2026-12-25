"""传输层：HTML 走文字、JSON 原样；4xx 一律算数据源失败；自报联系方式的校验。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.config import Settings
from market.p4.macro.transport import (
    GROUP,
    MacroHttp,
    NotConnectedError,
    build_macro_http,
    contact_user_agent,
)
from netkit import HttpRequestError, HttpStatusError, RateLimitedError, ResponseFormatError

URL = "https://example.test/page.htm"


@pytest.fixture
async def http(settings: Settings, clock: FixedClock, fake_sleep: Any) -> Any:
    built = build_macro_http(
        MacroHttp(settings, clock, fake_sleep), "fed", source="fed.web", cycle_s=86_400
    )
    yield built
    await built.aclose()


@respx.mock
async def test_html_comes_back_as_text(http: Any) -> None:
    body = '\ufeff<html>"引号" \\ 与\n换行</html>'
    respx.get(URL).respond(content=body.encode(), content_type="text/html")
    assert await http.get_json(URL, group=GROUP) == body
    assert http.health().ok is True


@respx.mock
async def test_json_is_parsed_even_with_bom(http: Any) -> None:
    respx.get(URL).respond(content=b'\xef\xbb\xbf{"a": 1}', content_type="application/json")
    assert await http.get_json(URL, group=GROUP) == {"a": 1}


@respx.mock
async def test_user_agent_is_the_default_one(http: Any, settings: Settings) -> None:
    route = respx.get(URL).respond(json={})
    await http.get_json(URL, group=GROUP)
    assert route.calls.last.request.headers["User-Agent"] == settings.http_user_agent


@pytest.mark.parametrize("status", [403, 404])
@respx.mock
async def test_client_errors_count_against_health(http: Any, status: int) -> None:
    # 这里没有「单个标的不存在」这种 4xx：404 说明路径或序列改名，必须在健康里看得见。
    route = respx.get(URL).respond(status, text="denied")
    with pytest.raises(HttpStatusError):
        await http.get_json(URL, group=GROUP)
    assert route.call_count == 1
    assert "HTTP" in (http.health().error or "")


@respx.mock
async def test_redirect_is_not_mistaken_for_content(http: Any) -> None:
    respx.get(URL).respond(301, headers={"Location": "https://example.test/new"}, text="moved")
    with pytest.raises(ResponseFormatError):
        await http.get_json(URL, group=GROUP)


@respx.mock
async def test_network_errors_are_retried(http: Any) -> None:
    route = respx.get(URL).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(HttpRequestError):
        await http.get_json(URL, group=GROUP)
    assert route.call_count == 2


@pytest.mark.parametrize(
    "error", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError]
)
@respx.mock
async def test_never_reaching_the_other_side_is_told_apart(http: Any, error: Any) -> None:
    """每次尝试都停在建立连接这一步：请求没送出去，对方那边不占额度。"""
    respx.get(URL).mock(side_effect=error("down"))
    with pytest.raises(NotConnectedError) as caught:
        await http.get_json(URL, group=GROUP)
    assert (caught.value.path, caught.value.attempts) == ("/page.htm", 2)
    assert str(caught.value) == str(caught.value.__cause__)


@pytest.mark.parametrize(
    "outcomes",
    [
        [httpx.Response(503), httpx.ConnectError("down")],
        [httpx.ConnectError("down"), httpx.Response(503)],
        [httpx.ConnectError("down"), httpx.ReadTimeout("slow")],
        [httpx.ReadError("reset"), httpx.ConnectTimeout("down")],
    ],
)
@respx.mock
async def test_one_attempt_that_got_through_is_enough(http: Any, outcomes: list[Any]) -> None:
    """有一次送出去了就可能占了额度，读超时也算；分不清的一律当送到了。"""
    respx.get(URL).mock(side_effect=outcomes)
    with pytest.raises(HttpRequestError) as caught:
        await http.get_json(URL, group=GROUP)
    assert not isinstance(caught.value, NotConnectedError)


@respx.mock
async def test_being_rate_limited_is_not_a_connection_problem(http: Any) -> None:
    route = respx.get(URL).respond(429, headers={"Retry-After": "3600"})
    for _ in range(2):  # 第二次还在封禁期里，没出网，但原因是限流
        with pytest.raises(RateLimitedError):
            await http.get_json(URL, group=GROUP)
    assert route.call_count == 1


def test_contact_user_agent() -> None:
    assert contact_user_agent("desk/0.1", " ops@example.test ") == "desk/0.1 (ops@example.test)"
    assert contact_user_agent("desk/0.1", "https://example.test/about").endswith("/about)")


@pytest.mark.parametrize(
    "contact",
    ["", "  ", "CHANGE_ME", "张三", "just-a-name", "a@b.test\r\nX-Evil: 1", "运维@b.test"],
)
def test_unusable_contacts_are_rejected_without_echoing_them(contact: str) -> None:
    with pytest.raises(ValueError, match="MARKET_HTTP_CONTACT") as caught:
        contact_user_agent("desk/0.1", contact)
    if contact.strip():
        assert contact not in str(caught.value)
