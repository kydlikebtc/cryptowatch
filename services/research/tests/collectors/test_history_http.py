"""网络层：临时故障退避重试；限流 / 封禁后整个来源停用，不再出网。"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest
import respx

from netkit import RetryableResponseError
from research.collectors._http import HistoryHttp, SourceBlockedError, bucket
from research.errors import BackfillError

Serve = Callable[..., respx.Route]
MakeHttp = Callable[..., HistoryHttp]

URL = "https://example.test/data"


async def test_transient_failures_back_off_exponentially_then_succeed(
    serve: Serve, make_http: MakeHttp, sleeps: list[float]
) -> None:
    route = serve(URL, httpx.Response(500), httpx.Response(502), {"ok": 1})
    http = make_http("x", ["g"])
    assert await http.get(URL, group="g") == {"ok": 1}
    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]
    await http.aclose()


async def test_gives_up_after_five_attempts(
    api: respx.MockRouter, make_http: MakeHttp, sleeps: list[float]
) -> None:
    route = api.get(URL).mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(BackfillError, match="重试用尽") as caught:
        await make_http("x", ["g"]).get(URL, group="g")
    assert not isinstance(caught.value, SourceBlockedError)
    assert route.call_count == 5
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


@pytest.mark.parametrize("status", [429, 418, 403, 401, 451])
async def test_rate_limit_or_ban_stops_the_source_without_further_requests(
    serve: Serve, make_http: MakeHttp, sleeps: list[float], status: int
) -> None:
    route = serve(URL, httpx.Response(status, headers={"Retry-After": "1"}), {"ok": 1})
    http = make_http("x", ["g"])
    for _ in range(2):
        with pytest.raises(SourceBlockedError, match="停用"):
            await http.get(URL, group="g")
    assert route.call_count == 1, "被封禁后不许再发请求"
    assert sleeps == []


async def test_other_client_errors_fail_the_request_but_not_the_source(
    serve: Serve, make_http: MakeHttp
) -> None:
    route = serve(URL, httpx.Response(400, text="bad symbol"), {"ok": 1})
    http = make_http("x", ["g"])
    with pytest.raises(BackfillError) as caught:
        await http.get(URL, group="g")
    assert not isinstance(caught.value, SourceBlockedError)
    assert await http.get(URL, group="g") == {"ok": 1}
    assert route.call_count == 2


async def test_body_check_decides_between_retry_and_block(
    serve: Serve, make_http: MakeHttp, sleeps: list[float]
) -> None:
    def check(body: object) -> None:
        if body == "busy":
            raise RetryableResponseError("busy")
        if body == "limit":
            raise SourceBlockedError("limit")
        if body == "bad":
            raise BackfillError("bad")

    http = make_http("x", ["g"])
    route = serve(URL, "busy", "fine", "bad", "limit", "fine")
    assert await http.get(URL, group="g", check=check) == "fine"
    assert sleeps == [1.0]
    with pytest.raises(BackfillError, match=r"^bad$"):
        await http.get(URL, group="g", check=check)
    with pytest.raises(SourceBlockedError):
        await http.get(URL, group="g", check=check)
    with pytest.raises(SourceBlockedError):
        await http.get(URL, group="g", check=check)
    assert route.call_count == 4


async def test_post_mode_sends_params_as_json_body(serve: Serve, make_http: MakeHttp) -> None:
    route = serve(URL, {"ok": 1}, method="POST")
    await make_http("x", ["g"], post_json=True).get(URL, {"type": "t", "n": 1}, group="g")
    assert json.loads(route.calls[0].request.content) == {"type": "t", "n": 1}


async def test_bucket_spaces_requests_at_the_configured_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    limiter = bucket(10.0, 0.2, max_cost=5)
    monkeypatch.setattr(limiter, "_sleep", sleep)
    monkeypatch.setattr(limiter, "_monotonic", lambda: limiter._updated)
    await limiter.acquire(5)
    await limiter.acquire(5)
    assert waits == [pytest.approx(2.5)], "10/s × 0.2 = 2/s，5 个额度要等 2.5 秒"
