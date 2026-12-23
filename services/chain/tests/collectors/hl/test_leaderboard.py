"""排行榜：流式解析、条件请求、坏行容忍、重试与健康。"""

from __future__ import annotations

import json
import tracemalloc
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
import pytest

from chain.collectors.hl.leaderboard import HlLeaderboardClient
from chain.collectors.hl.leaderboard_parse import LeaderRowScanner, parse_leader_row
from chain.domain import SRC_HL_LEADERBOARD
from chain.ports import HlLeaderboardSource
from chain.testing import NOW_MS, ManualClock, synthetic_address
from netkit import (
    HealthTracker,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    RetryPolicy,
)

from .hl_replay import FIXTURES

SAMPLE = (FIXTURES / "leaderboard" / "leaderboard_sample.json").read_text(encoding="utf-8")
ETAG = '"abc-5"'
MODIFIED = "Wed, 23 Dec 2026 08:44:15 GMT"
Handler = Callable[[httpx.Request], httpx.Response]


def _row(index: int = 1, **overrides: Any) -> dict[str, Any]:
    window = {"pnl": "1.5", "roi": "0.02", "vlm": "300"}
    base = {
        "ethAddress": synthetic_address(index),
        "accountValue": "1000.5",
        "displayName": None,
        "prize": 0,
        "windowPerformances": [[n, window] for n in ("day", "week", "month", "allTime")],
    }
    return {**base, **overrides}


def _file(rows: list[Any]) -> str:
    return json.dumps({"leaderboardRows": rows})


def _client(handler: Handler, *, retries: int = 2) -> HlLeaderboardClient:
    clock = ManualClock(NOW_MS)
    return HlLeaderboardClient(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        policy=RetryPolicy(retries, 0.0, 0.0, 0.0, 0.0),
        health=HealthTracker(SRC_HL_LEADERBOARD, fail_threshold=2),
        clock=clock,
        rng=lambda: 0.0,
    )


# ---------------------------------------------------------------- 增量解析
@pytest.mark.parametrize("size", [1, 7, 997, 10**6])
def test_recorded_sample_parses_the_same_for_any_chunk_size(size: int) -> None:
    scanner = LeaderRowScanner()
    rows = [r for i in range(0, len(SAMPLE), size) for r in scanner.feed(SAMPLE[i : i + size])]
    scanner.close()
    expected = json.loads(SAMPLE)["leaderboardRows"]
    assert [r.address for r in rows] == [r["ethAddress"] for r in expected]
    assert (scanner.ok_rows, scanner.bad_rows, scanner.done) == (40, 0, True)
    first = rows[0]
    assert first.account_value_usd == pytest.approx(52216397.8422770053)
    assert first.day.pnl_usd == pytest.approx(-1217194.2739349999)
    assert first.day.roi_pct == pytest.approx(-2.18432286)
    assert first.month.vlm_usd == pytest.approx(42314483657.72000885)
    assert first.all_time.pnl_usd == pytest.approx(5595412.5075820005)


def test_row_details() -> None:
    row = _row(displayName="  大户  ", extra=1)
    row["ethAddress"] = "0x" + row["ethAddress"][2:].upper()
    row["windowPerformances"].append(["hour", {}])
    parsed = parse_leader_row(row)
    assert (parsed.address, parsed.display_name) == (synthetic_address(1), "大户")
    assert parsed.week.roi_pct == pytest.approx(2.0)
    assert parse_leader_row(_row(displayName=" ")).display_name is None


@pytest.mark.parametrize(
    "bad",
    [
        1,
        _row(ethAddress="0x12"),
        _row(accountValue=None),
        _row(windowPerformances=[["day", {"pnl": "1", "roi": "0", "vlm": "1"}]]),
        _row(windowPerformances={}),
    ],
)
def test_bad_rows_are_skipped_and_counted(bad: object) -> None:
    scanner = LeaderRowScanner()
    rows = scanner.feed(_file([_row(1), bad, _row(2)]))
    scanner.close()
    assert [r.address for r in rows] == [synthetic_address(1), synthetic_address(2)]
    assert (scanner.ok_rows, scanner.bad_rows, len(scanner.errors)) == (2, 1, 1)


def test_truncated_file_and_unknown_layout() -> None:
    scanner = LeaderRowScanner()
    scanner.feed(_file([_row(1), _row(2)])[:-60])
    with pytest.raises(ResponseFormatError, match="不完整"):
        scanner.close()
    with pytest.raises(ResponseFormatError, match="没有 leaderboardRows"):
        LeaderRowScanner().feed('{"rows": [' + " " * 300_000)
    stuck = LeaderRowScanner()
    with pytest.raises(ResponseFormatError, match="切不出"):
        stuck.feed('{"leaderboardRows": [{"a": "' + "x" * 300_000)
    done = LeaderRowScanner()
    done.feed(_file([_row(1)]))
    assert done.feed("trailing") == []


# ---------------------------------------------------------------- 条件请求
async def test_full_then_not_modified() -> None:
    seen: list[httpx.Headers] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        if request.headers.get("If-None-Match") == ETAG:
            return httpx.Response(304)
        return httpx.Response(200, text=SAMPLE, headers={"ETag": ETAG, "Last-Modified": MODIFIED})

    client = _client(_handler)
    assert isinstance(client, HlLeaderboardSource)
    first = await client.fetch(None)
    assert (len(first.rows), first.validator, first.not_modified) == (40, ETAG, False)
    second = await client.fetch(first.validator)
    assert (second.rows, second.validator, second.not_modified) == ((), ETAG, True)
    assert "If-None-Match" not in seen[0]
    health = client.health()
    assert (health.source, health.ok, health.last_ok_ms) == (SRC_HL_LEADERBOARD, True, NOW_MS)
    await client.aclose()
    await client.aclose()


async def test_last_modified_is_used_when_there_is_no_etag() -> None:
    seen: list[httpx.Headers] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, text=SAMPLE, headers={"Last-Modified": MODIFIED})

    client = _client(_handler)
    assert (await client.fetch(None)).validator == MODIFIED
    await client.fetch(MODIFIED)
    assert seen[1]["If-Modified-Since"] == MODIFIED
    assert "If-None-Match" not in seen[1]
    bare = _client(lambda _: httpx.Response(200, text=SAMPLE))
    assert (await bare.fetch(None)).validator is None


# ---------------------------------------------------------------- 失败
async def test_transient_failures_are_retried() -> None:
    replies = iter([httpx.Response(503), httpx.Response(200, text=SAMPLE)])
    client = _client(lambda _: next(replies))
    assert len((await client.fetch(None)).rows) == 40


@pytest.mark.parametrize(
    ("status", "error"),
    [(500, HttpRequestError), (429, RateLimitedError), (403, HttpStatusError)],
)
async def test_final_failures(status: int, error: type[Exception]) -> None:
    calls: list[int] = []

    def _handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status)

    client = _client(_handler)
    for _ in range(2):
        with pytest.raises(error):
            await client.fetch(None)
    assert not client.health().ok
    assert len(calls) == (2 if status == 403 else 6)


async def test_connection_dropped_midway_is_retried() -> None:
    attempts: list[int] = []

    async def _broken() -> AsyncIterator[bytes]:
        yield SAMPLE[:500].encode()
        raise httpx.ReadError("dropped")

    def _handler(_: httpx.Request) -> httpx.Response:
        attempts.append(1)
        content: Any = _broken() if len(attempts) == 1 else SAMPLE.encode()
        return httpx.Response(200, content=content)

    result = await _client(_handler).fetch(None)
    assert (len(result.rows), len(attempts)) == (40, 2)


async def test_few_bad_rows_pass_but_many_fail() -> None:
    good = [_row(i) for i in range(100)]
    tolerated = _client(lambda _: httpx.Response(200, text=_file([*good, 1, 2])))
    assert len((await tolerated.fetch(None)).rows) == 100
    for rows in ([*good, 1, 2, 3], [], [1]):
        text = _file(rows)
        client = _client(lambda _, text=text: httpx.Response(200, text=text))  # type: ignore[misc]
        with pytest.raises(ResponseFormatError, match="无法解析"):
            await client.fetch(None)


async def test_sample_reads_only_the_head() -> None:
    seen: list[str] = []

    async def _endless() -> AsyncIterator[bytes]:
        yield SAMPLE[:4000].encode()
        raise AssertionError("不该继续往下读")

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Range"])
        return httpx.Response(206, content=_endless())

    assert len(await _client(_handler).sample()) >= 1
    assert seen == ["bytes=0-65535"]
    empty = _client(lambda _: httpx.Response(200, text='{"leaderboardRows": ['))
    with pytest.raises(ResponseFormatError, match="没有可解析的行"):
        await empty.sample()


# ---------------------------------------------------------------- 内存
def _big_file(rows: int) -> Iterator[bytes]:
    yield b'{"leaderboardRows": ['
    for index in range(rows):
        head = b"" if index == 0 else b","
        yield head + json.dumps(_row(index), indent=4).encode()
    yield b"]}"


async def test_peak_memory_stays_far_below_the_limit() -> None:
    """按真实规模（约 4.9 万行）折算，解析的峰值内存要远低于 150 MB。"""
    count = 5_000

    async def _content() -> AsyncIterator[bytes]:
        for chunk in _big_file(count):
            yield chunk

    client = _client(lambda _: httpx.Response(200, content=_content()))
    tracemalloc.start()
    try:
        result = await client.fetch(None)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(result.rows) == count
    assert peak / count * 49_000 < 100 * 1024 * 1024
