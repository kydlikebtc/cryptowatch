"""REST 测试替身：录制响应逐参数回放、按文档语义模拟的历史接口。单测不连网、不等待。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from chain.collectors.cex.factory import Wiring, build_rest
from chain.collectors.cex.rest_base import CexRestBase
from chain.domain import CexVenue
from chain.testing import ManualClock, default_rules, make_settings

FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "chain"
MINUTE_MS = 60_000
STEP_5M = 5 * MINUTE_MS
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS
NOW_MS = 1_798_016_400_000 + 90_000  # 整 5 分钟之后 90 秒
NO_WAIT = {"http_backoff_base_s": 0.0, "http_backoff_max_s": 0.0, "http_max_retries": 2}

Query = Mapping[str, str]
Reply = tuple[int, Any]
Handler = Callable[[Query], Reply]


@dataclass(slots=True)
class FakeServer:
    """按路径分发的假交易所；没有登记的路径返回 404。"""

    routes: dict[str, Handler]
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.calls.append((request.url.path, params))
        handler = self.routes.get(request.url.path)
        status, body = handler(params) if handler else (404, {"error": "no route"})
        return httpx.Response(status, json=body)

    def queries(self, path: str) -> list[dict[str, str]]:
        """某个路径收到的全部查询参数。"""
        return [params for seen, params in self.calls if seen == path]


async def no_sleep(_seconds: float) -> None:
    """限流与退避都不真的等待。"""


def collector(
    venue: CexVenue, server: Callable[[httpx.Request], httpx.Response], clock: ManualClock
) -> CexRestBase:
    """经正式工厂组装、只把网络换掉的采集器。"""
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    wiring = Wiring(make_settings(**NO_WAIT), clock, client=client, sleep=no_sleep)
    return build_rest(venue, wiring, default_rules().cex)


@dataclass(frozen=True, slots=True)
class Recorded:
    """一次采集器调用的录制：冻结时刻、调用参数、逐条请求与响应。"""

    now_ms: int
    call: Sequence[Any]
    exchanges: Sequence[Mapping[str, Any]]

    def body(self, path_suffix: str) -> Any:
        """路径以 `path_suffix` 结尾的第一条响应。"""
        return next(e["body"] for e in self.exchanges if e["path"].endswith(path_suffix))


def recorded(venue: str, name: str) -> Recorded:
    """读取 `tests/fixtures/chain/<venue>/rest/<name>.json`。"""
    path = FIXTURES / venue / "rest" / f"{name}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Recorded(raw["now_ms"], raw["call"], raw["exchanges"])


async def replay(venue: CexVenue, name: str, *extra: str) -> list[Any]:
    """用录制时的时刻与参数重放一次调用；请求参数与录制不一致就失败。

    `extra` 是另外要用到的录制（如面值查询录在别的文件里）。
    """
    main = recorded(venue, name)
    exchanges = [
        *main.exchanges,
        *(e for other in extra for e in recorded(venue, other).exchanges),
    ]

    def serve(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        for item in exchanges:
            if item["path"] == request.url.path and item["params"] == params:
                return httpx.Response(item["status"], json=item["body"])
        raise AssertionError(f"没有录制过的请求: {request.url.path} {params}")

    method, *args = main.call
    source = collector(venue, serve, ManualClock(main.now_ms))
    result: list[Any] = await getattr(source, method)(*args)
    await source.aclose()
    return result


def ticks(lo: int, hi: int, step_ms: int) -> list[int]:
    """两端都含的网格时刻。"""
    return list(range(-(-lo // step_ms) * step_ms, hi + 1, step_ms))


def newest(values: Sequence[int], limit: int) -> list[int]:
    """三所共同的行为：点数超过 `limit` 时只留较新的一端。"""
    return list(values)[-limit:]
