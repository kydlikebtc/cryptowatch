"""进程内计数：按分钟滚动、用户端请求的分类、登录异常计数，以及「计数出错不影响正事」。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter

from relay.counters import LoginEvent, LoginStats, RequestStats, RollingCounter
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    BASE_URL,
    START_MS,
    AsgiStream,
    ClientFactory,
    MutableClock,
    SettingsFactory,
    issue_code,
    login,
)

MIN_MS = 60_000


# ---------------------------------------------------------------- 滚动计数


def test_only_the_last_minutes_are_kept() -> None:
    counter: RollingCounter[str] = RollingCounter(minutes=60)
    counter.add("a", START_MS)
    counter.add("a", START_MS + 59 * MIN_MS)
    assert counter.totals(START_MS + 59 * MIN_MS) == {"a": 2}
    assert counter.totals(START_MS + 60 * MIN_MS) == {"a": 1}, "满 60 分钟的那一格要让出去"
    assert counter.totals(START_MS + 59 * MIN_MS, minutes=1) == {"a": 1}
    counter.add("b", START_MS + 500 * MIN_MS)
    assert counter.minutes_held == 1, "旧格子随写入清掉，不会越积越多"


def test_window_starts_on_a_whole_minute() -> None:
    counter: RollingCounter[str] = RollingCounter(minutes=60)
    now_ms = START_MS + 30_500
    assert counter.window_start(now_ms) == START_MS - 59 * MIN_MS


def test_a_clock_that_moves_back_does_not_break_counting() -> None:
    counter: RollingCounter[str] = RollingCounter(minutes=5)
    counter.add("a", START_MS + 10 * MIN_MS)
    counter.add("a", START_MS)
    assert counter.totals(START_MS) == {"a": 1}


def test_counting_from_several_threads_loses_nothing() -> None:
    counter: RollingCounter[str] = RollingCounter(minutes=5)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: counter.add("a", START_MS), range(2000)))
    assert counter.totals(START_MS) == {"a": 2000}


# ---------------------------------------------------------------- 用户端请求


def _rows(runtime: Runtime) -> dict[tuple[str, str], int]:
    summary = runtime.request_stats.summary(runtime.clock.now_ms())
    return {(row.route, row.status): row.count for row in summary.rows}


async def test_requests_are_counted_by_route_template_and_status_class(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    issued = issue_code(runtime)
    await login(client, "TEST-AAAA-AAAA")
    await login(client, issued.plaintext)
    await client.get("/api/me")
    await client.get("/api/blocks/core")
    await client.get("/api/blocks/market")
    await client.get("/api/blocks/不存在")
    await client.get("/nope/123")
    await client.get("/healthz")  # 容器探活，不是用户
    assert _rows(runtime) == {
        ("/api/auth/login", "4xx"): 1,
        ("/api/auth/login", "2xx"): 1,
        ("/api/me", "2xx"): 1,
        ("/api/blocks/{name}", "5xx"): 2,
        ("/api/blocks/{name}", "4xx"): 1,
        ("unmatched", "4xx"): 1,
    }


async def test_nothing_personal_is_kept(new_client: ClientFactory, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    device = new_client(ip="198.51.100.77", user_agent="Mozilla/Secret")
    await login(device, issued.plaintext)
    await device.get("/api/price", params={"symbol": "SECRET"})
    kept = repr(runtime.request_stats.summary(runtime.clock.now_ms())) + repr(
        vars(runtime.request_stats)
    )
    for secret in (issued.plaintext, "198.51.100.77", "Mozilla", "SECRET", device.cookies["sid"]):
        assert secret not in kept


async def test_unhandled_errors_and_history_routes_are_counted(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兜底的 500 在最里层产生，计数在最外层，两者都要对得上；另挂的回放路由也有自己的模板。"""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    async def snapshot(name: str) -> dict[str, str]:
        return {"name": name}

    history = APIRouter()
    history.add_api_route("/api/history/{name}", snapshot, methods=["GET"])
    monkeypatch.setattr("relay.auth.AuthService.authenticate", broken)
    transport = httpx.ASGITransport(app=create_public_app(runtime, history), client=("a", 1))
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        assert (await client.get("/api/me")).status_code == 500
        assert (await client.get("/api/history/core")).status_code == 200
    assert _rows(runtime) == {("/api/me", "5xx"): 1, ("/api/history/{name}", "2xx"): 1}


async def test_static_files_and_unknown_api_paths(
    make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> None:
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html></html>")
    runtime = build_runtime(make_settings(static_dir=static), clock)
    transport = httpx.ASGITransport(app=create_public_app(runtime), client=("a", 1))
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        await client.get("/")
        await client.get("/squeeze")
        await client.get("/missing.js")
        await client.get("/api/unknown")
    runtime.close()
    assert _rows(runtime) == {
        ("static", "2xx"): 2,
        ("static", "4xx"): 1,
        ("unmatched", "4xx"): 1,
    }


async def test_an_open_stream_is_counted_when_it_starts(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    """事件流几小时不结束：等结束才计数的话，后台看到的就是 0。"""
    await login(client, issue_code(runtime).plaintext)
    headers = {"cookie": f"sid={client.cookies['sid']}"}
    async with AsgiStream(create_public_app(runtime), "/api/stream", headers) as stream:
        assert stream.status == 200
        assert _rows(runtime)[("/api/stream", "2xx")] == 1


async def test_a_counting_failure_never_reaches_the_user(
    client: httpx.AsyncClient,
    runtime: Runtime,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("计数坏了")

    monkeypatch.setattr(RollingCounter, "add", broken)
    assert (await login(client, issue_code(runtime).plaintext)).status_code == 204
    assert (await client.get("/api/me")).status_code == 200
    failed = [r for r in caplog.records if r.getMessage() == "stats_record_failed"]
    assert len(failed) == 1, "每个请求都打一份堆栈会把日志刷满"


def test_summary_says_since_when() -> None:
    """重启清零：起算时刻不能早于进程启动。"""
    stats = RequestStats(started_ms=START_MS)
    stats.record("/api/me", 200, START_MS + MIN_MS)
    early = stats.summary(START_MS + 5 * MIN_MS)
    assert (early.since_ms, early.window_min) == (START_MS, 60)
    late = stats.summary(START_MS + 90 * MIN_MS)
    assert late.since_ms == START_MS + 31 * MIN_MS
    assert late.rows == ()


# ---------------------------------------------------------------- 登录异常


def test_login_events_can_be_counted_over_any_recent_minutes() -> None:
    stats = LoginStats()
    for minute in (0, 1, 9):
        stats.record(LoginEvent.ADMIN_INVALID_TOKEN, START_MS + minute * MIN_MS)
    now_ms = START_MS + 9 * MIN_MS
    assert stats.count(LoginEvent.ADMIN_INVALID_TOKEN, now_ms, minutes=10) == 3
    assert stats.count(LoginEvent.ADMIN_INVALID_TOKEN, now_ms, minutes=9) == 2
    assert stats.count(LoginEvent.RATE_LIMITED_GLOBAL, now_ms, minutes=10) == 0


async def test_limited_logins_are_counted_by_scope(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    runtime = build_runtime(make_settings(login_ip_limit=1, login_global_limit=2), clock)
    for ip in ("198.51.100.1", "198.51.100.1", "198.51.100.2", "198.51.100.3", "198.51.100.4"):
        runtime.auth.login("TEST-AAAA-AAAA", ip=ip, user_agent="")
    runtime.close()
    now_ms = clock.now_ms()
    assert runtime.login_stats.count(LoginEvent.RATE_LIMITED_IP, now_ms, minutes=1) == 1
    assert runtime.login_stats.count(LoginEvent.RATE_LIMITED_GLOBAL, now_ms, minutes=1) == 2


async def test_lost_client_addresses_are_counted_even_when_the_warning_is_throttled(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    runtime = build_runtime(make_settings(trusted_proxies=("10.0.0.0/8",)), clock)
    transport = httpx.ASGITransport(app=create_public_app(runtime), client=("10.0.0.2", 1))
    async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
        for _ in range(3):
            await login(client, "TEST-AAAA-AAAA")
    runtime.close()
    lost = runtime.login_stats.count(LoginEvent.CLIENT_IP_LOST, clock.now_ms(), minutes=1)
    assert lost == 3
