"""采集器测试的共享夹具：把录制的响应挂到真实地址上，请求参数留给用例核对。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import httpx
import pytest
import respx

from netkit import TokenBucket
from research.collectors._http import HistoryHttp

Serve = Callable[..., respx.Route]


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    """没有登记的地址一律报错，保证单测不出网。"""
    with respx.mock(assert_all_called=False) as router:
        yield router


@pytest.fixture
def serve(api: respx.MockRouter) -> Serve:
    """`serve(地址, 响应体, ...)`：依次返回给出的响应体（或 `httpx.Response`）。"""

    def register(url: str, *bodies: Any, method: str = "GET") -> respx.Route:
        replies = [
            body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)
            for body in bodies
        ]
        return api.route(method=method, url__startswith=url).mock(side_effect=replies)

    return register


@pytest.fixture
def sleeps() -> list[float]:
    """重试等待的秒数，按发生顺序。"""
    return []


@pytest.fixture
def make_http(sleeps: list[float]) -> Callable[..., HistoryHttp]:
    """不限速、不真等的 `HistoryHttp`。"""

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def make(source: str, groups: Sequence[str], *, post_json: bool = False) -> HistoryHttp:
        limiters: Mapping[str, TokenBucket] = {name: TokenBucket(1e9, 1e9) for name in groups}
        return HistoryHttp(source, limiters=limiters, post_json=post_json, sleep=sleep)

    return make


@pytest.fixture
def sent() -> Callable[..., dict[str, Any]]:
    """第 `index` 次请求的查询参数；POST 则是 JSON 请求体。"""

    def params(route: respx.Route, index: int = -1) -> dict[str, Any]:
        request = route.calls[index].request
        if request.method == "POST":
            return dict(json.loads(request.content))
        return dict(request.url.params)

    return params
