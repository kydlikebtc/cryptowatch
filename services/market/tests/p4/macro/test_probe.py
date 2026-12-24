"""公布值探测：新值首次出现的上下界、配额与错误、休眠与时钟跳变、不带任何密钥。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from market.p4.macro import probe
from market.p4.macro.probe import ProbePlan, main, make_plan, watch
from market.p4.macro.probe_sources import SOURCES, ProbeError, QuotaError, parse_bls, parse_fred
from market.runtime.testing import ManualClock


def utc(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


RELEASE = utc("2027-01-08T13:30")
SEC = 1_000


def bls(*rows: tuple[str, str, str], status: str = "REQUEST_SUCCEEDED", message: str = "") -> Any:
    data = [{"year": y, "period": p, "value": v, "footnotes": [{}]} for y, p, v in rows]
    return {
        "status": status, "message": [message] if message else [],
        "Results": {"series": [{"seriesID": "X", "data": data}]} if data else {},
    }  # fmt: skip


OLD = bls(("2026", "M11", "159209"), ("2026", "M10", "159215"))
NEW = bls(("2026", "M12", "159300"), ("2026", "M11", "159200"))


class Web:
    """假的官方接口：按当前时刻决定回什么；每次请求花 `cost_ms`。"""

    def __init__(self, clock: ManualClock, answer: Callable[[str, int], Any]) -> None:
        self.clock, self.answer, self.cost_ms = clock, answer, 200
        self.server_ahead_ms = 0
        self.seen: list[tuple[str, int]] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.requests.append(request)
        self.seen.append((host, self.clock.ms))
        got = self.answer(host, self.clock.ms)
        self.clock.advance(self.cost_ms)
        if isinstance(got, Exception):
            raise got
        if isinstance(got, httpx.Response):
            return got
        stamp = datetime.fromtimestamp((self.clock.ms + self.server_ahead_ms) / 1000, UTC)
        headers = {"Date": format_datetime(stamp, usegmt=True)}
        if isinstance(got, str):
            return httpx.Response(200, text=got, headers=headers)
        return httpx.Response(200, json=got, headers=headers)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def plan(**changes: Any) -> ProbePlan:
    args: dict[str, Any] = {
        "kind": "nfp", "release_ms": RELEASE, "sources": ("bls",), "lead_s": 60, "follow_s": 300,
    }  # fmt: skip
    return make_plan(**{**args, **changes})


async def run(
    web: Web, what: ProbePlan, *, jumps: dict[int, int] | None = None, save: Any = None
) -> dict[str, Any]:
    """`jumps`：第几次睡眠之后时钟额外跳多少毫秒（合盖休眠为正，往回校时为负）。"""
    naps: list[float] = []

    async def sleep(seconds: float) -> None:
        assert seconds >= 0
        naps.append(seconds)
        web.clock.advance(round(seconds * 1000) + (jumps or {}).get(len(naps), 0))

    async with web.client() as client:
        return await watch(what, client, web.clock, sleep, save=save)


def appears_at(ms: int) -> Callable[[str, int], Any]:
    return lambda host, now: NEW if now >= ms else OLD


# ---------------------------------------------------------------- 解析
def test_bls_answer_is_read_by_month() -> None:
    assert parse_bls(OLD) == {"2026-11": "159209", "2026-10": "159215"}
    yearly = bls(("2026", "M13", "1"), ("2026", "M01", "2"))
    assert parse_bls(yearly) == {"2026-01": "2"}  # M13 是全年平均，不是月份


def test_a_month_without_a_value_is_not_a_reading() -> None:
    """统计局把没有数据的月份写成「-」（2025 年 10 月就是这样）：不能当成新值已经公布。"""
    assert parse_bls(bls(("2025", "M11", "325.063"), ("2025", "M10", "-"))) == {
        "2025-11": "325.063"
    }
    with pytest.raises(ProbeError):
        parse_bls(bls(("2025", "M10", "-")))


def test_bls_refusals_are_told_apart() -> None:
    over = bls(status="REQUEST_NOT_PROCESSED",
               message="Request could not be serviced, as the daily threshold for ...")  # fmt: skip
    with pytest.raises(QuotaError):
        parse_bls(over)
    with pytest.raises(ProbeError, match="no such"):
        parse_bls(bls(status="REQUEST_FAILED", message="no such series"))
    shapes: tuple[object, ...] = ({}, [], {"status": "REQUEST_SUCCEEDED"}, bls(), None)
    for broken in shapes:
        with pytest.raises(ProbeError):
            parse_bls(broken)


def test_fred_answer_is_read_by_month() -> None:
    text = "observation_date,PAYEMS\n2026-10-01,159215\n2026-11-01,159209\n2026-12-01,.\n"
    assert parse_fred(text) == {"2026-10": "159215", "2026-11": "159209"}  # 「.」表示还没有值
    for broken in ("", "<html>", "observation_date,PAYEMS\n"):
        with pytest.raises(ProbeError):
            parse_fred(broken)


# ---------------------------------------------------------------- 主流程
async def test_the_first_sighting_is_bracketed_by_the_last_miss() -> None:
    web = Web(ManualClock(RELEASE - 3_600 * SEC), appears_at(RELEASE + 45 * SEC))
    report = await run(web, plan())
    # 公布前 60 秒开始，每 30 秒一次，见到新值就停
    assert [ms - RELEASE for _, ms in web.seen] == [-60_000, -30_000, 0, 30_000, 60_000]
    (source,) = report["sources"]
    assert (report["expected_period"], source["status"]) == ("2026-12", "seen")
    assert source["last_absent_ms"] == RELEASE + 30 * SEC  # 按发出请求的时刻：那时肯定还没有
    assert source["first_seen_ms"] == RELEASE + 60 * SEC + 200  # 按收到响应的时刻
    assert source["delay_s"] == {"min": 30.0, "max": 60.2}
    assert (source["value"], source["previous_value"]) == ("159300", "159209")
    assert source["previous_revised_to"] == "159200"  # 上月值同时被修订，也记下来
    assert (report["ok"], report["interrupted"], report["missed_ticks"]) == (True, False, 0)
    json.dumps(report)


async def test_a_value_that_is_already_there_gives_no_delay() -> None:
    """对着早已公布的旧数据跑、或启动晚了：只能说已经有了，不编一个延迟出来。"""
    web = Web(ManualClock(RELEASE + 20 * SEC), appears_at(0))
    report = await run(web, plan())
    (source,) = report["sources"]
    assert (source["status"], source["delay_s"], source["requests"]) == ("already_present", None, 1)
    assert report["ok"] is True


async def test_not_seen_within_the_window_is_said_plainly() -> None:
    web = Web(ManualClock(RELEASE - 100 * SEC), appears_at(RELEASE + 9_999 * SEC))
    report = await run(web, plan(follow_s=90))
    (source,) = report["sources"]
    assert (source["status"], source["requests"]) == ("not_seen", 6)
    assert source["first_seen_ms"] is None
    assert source["delay_s"] == {"min": 90.0, "max": None}
    assert report["ok"] is False


async def test_the_daily_quota_is_never_exceeded() -> None:
    web = Web(ManualClock(RELEASE - 100 * SEC), appears_at(RELEASE + 9_999 * SEC))
    report = await run(web, plan(follow_s=3_600))
    (source,) = report["sources"]
    assert (source["requests"], source["stopped"]) == (24, "request_limit")
    assert len(web.seen) == 24  # 接口每天约 25 次：留一次余量
    assert web.clock.ms < RELEASE + 1_000 * SEC  # 没有来源可查了就收工，不空等到窗口结束


@pytest.mark.parametrize(
    "refusal",
    [httpx.Response(429), httpx.Response(403),
     bls(status="REQUEST_NOT_PROCESSED", message="daily threshold for requests reached")],
)  # fmt: skip
async def test_a_refusal_stops_that_source_at_once(refusal: Any) -> None:
    web = Web(ManualClock(RELEASE - 100 * SEC), lambda host, now: refusal)
    (source,) = (await run(web, plan()))["sources"]
    assert (source["status"], source["requests"], source["stopped"]) == ("no_data", 1, "refused")


async def test_a_few_failures_do_not_end_the_watch() -> None:
    def shaky(host: str, now: int) -> Any:
        if now < RELEASE:
            return httpx.ConnectTimeout("超时")
        if now < RELEASE + 30 * SEC:
            return httpx.Response(503)
        return NEW if now >= RELEASE + 90 * SEC else OLD

    web = Web(ManualClock(RELEASE - 100 * SEC), shaky)
    (source,) = (await run(web, plan()))["sources"]
    assert (source["status"], source["requests"]) == ("seen", 6)
    assert [e["error"] for e in source["errors"]] == ["ConnectTimeout"] * 2 + ["HTTP 503"]
    assert source["delay_s"] == {"min": 60.0, "max": 90.2}


async def test_one_failing_source_leaves_the_other_alone() -> None:
    csv = "observation_date,PAYEMS\n2026-11-01,159209\n"

    def answer(host: str, now: int) -> Any:
        if host == "api.bls.gov":
            return NEW if now >= RELEASE else OLD
        return csv + ("2026-12-01,159300\n" if now >= RELEASE + 200 * SEC else "")

    web = Web(ManualClock(RELEASE - 100 * SEC), answer)
    report = await run(web, plan(sources=("bls", "fred")))
    first, second = report["sources"]
    assert (first["name"], first["status"]) == ("bls", "seen")
    assert (second["name"], second["status"]) == ("fred", "seen")
    assert first["requests"] < second["requests"]  # 见到了就不再查
    assert second["delay_s"]["min"] >= 180


async def test_sleep_and_clock_jumps_are_recorded_not_hidden() -> None:
    """公布前合上盖子、公布后 2 分钟才醒：漏掉的次数写明，延迟的下界退回睡着之前。"""
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE + 5 * SEC))
    report = await run(web, plan(), jumps={1: 150 * SEC})
    (source,) = report["sources"]
    assert report["missed_ticks"] == 5  # 公布前 30 秒到公布后 90 秒这五次
    assert source["requests"] == 2  # 醒来只查一次，不把漏掉的补着连发
    assert source["delay_s"]["min"] == -60.0
    assert source["delay_s"]["max"] > 100


async def test_the_clock_going_backwards_does_not_repeat_or_hang() -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE + 60 * SEC))
    report = await run(web, plan(), jumps={2: -20 * SEC})
    times = [ms for _, ms in web.seen]
    assert times == sorted(times)
    assert report["sources"][0]["status"] == "seen"


async def test_the_local_clock_is_checked_against_the_server() -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE))
    web.server_ahead_ms = 90 * SEC  # 本机慢了一分半：延迟读数会差这么多，必须写出来
    (source,) = (await run(web, plan()))["sources"]
    assert source["server_clock_ahead_s"] == pytest.approx(90, abs=1.5)


async def test_an_interrupted_run_still_reports_what_it_saw() -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE + 9_999 * SEC))
    naps = 0

    async def sleep(seconds: float) -> None:
        nonlocal naps
        naps += 1
        if naps == 3:
            raise asyncio.CancelledError
        web.clock.advance(round(seconds * 1000))

    async with web.client() as client:
        report = await watch(plan(), client, web.clock, sleep)
    assert (report["interrupted"], report["ok"]) == (True, False)
    assert report["sources"][0]["requests"] == 3


async def test_every_round_is_saved_so_a_killed_process_loses_little() -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE))
    saved: list[dict[str, Any]] = []
    report = await run(web, plan(), save=saved.append)
    assert [item["sources"][0]["requests"] for item in saved] == [1, 2, 3]
    assert saved[-1]["sources"] == report["sources"]


async def test_nothing_secret_is_sent() -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(0))
    await run(web, plan(sources=("bls", "fred")))
    for request in web.requests:
        text = f"{request.url} {dict(request.headers)}".casefold()
        assert request.method == "GET"
        assert not [w for w in ("key", "token", "authorization", "cookie", "@") if w in text]


def test_every_kind_has_a_series_at_every_source() -> None:
    for source in SOURCES.values():
        assert set(source.series) == {"nfp", "cpi", "ppi"}
        assert source.url("nfp").startswith("https://")


# ---------------------------------------------------------------- 计划与命令行
@pytest.mark.parametrize(
    ("kind", "now", "release", "period"),
    [("nfp", "2026-12-25T00:00", "2027-01-08T13:30", "2026-12"),
     ("cpi", "2027-01-08T13:31", "2027-01-13T13:30", "2026-12"),
     ("ppi", "2027-03-13T00:00", "2027-04-14T12:30", "2027-03"),
     ("nfp", "2027-01-08T13:35", "2027-01-08T13:30", "2026-12")],
)  # fmt: skip
def test_the_next_release_comes_from_the_table(
    kind: str, now: str, release: str, period: str
) -> None:
    """公布后几分钟内启动，仍是这一次；期次是公布月的上一个月。"""
    found = probe.next_release(kind, utc(now), follow_s=600)  # type: ignore[arg-type]
    assert found == utc(release)
    assert plan(kind=kind, release_ms=found).expected_period == period


@pytest.mark.parametrize("changes", [{"interval_s": 29}, {"lead_s": -1}, {"follow_s": -1}])
def test_plans_that_would_hammer_or_never_run_are_rejected(changes: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="_s"):
        plan(**changes)


def cli(monkeypatch: pytest.MonkeyPatch, web: Web, args: Sequence[str]) -> int:
    async def sleep(seconds: float) -> None:
        web.clock.advance(round(seconds * 1000))

    monkeypatch.setattr(probe, "_client", lambda proxy: web.client())
    return main(args, clock=web.clock, sleep=sleep)


def test_command_line_writes_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    web = Web(ManualClock(RELEASE - 60 * SEC), appears_at(RELEASE))
    out = tmp_path / "nfp.json"
    args = ["--kind", "nfp", "--source", "bls", "--out", str(out)]
    assert cli(monkeypatch, web, args) == 0
    assert json.loads(out.read_text("utf-8"))["sources"][0]["status"] == "seen"
    assert capsys.readouterr().out == ""
    assert cli(monkeypatch, web, args[:-2]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "nfp"


def test_a_one_off_check_asks_once_whatever_the_time(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    web = Web(ManualClock(utc("2026-12-25T00:00")), lambda host, now: OLD)
    common = ["--kind", "nfp", "--source", "bls", "--once"]
    assert cli(monkeypatch, web, common) == 0  # 新值还没到公布时候：接口通就算过
    assert json.loads(capsys.readouterr().out)["sources"][0]["status"] == "not_seen"
    assert cli(monkeypatch, web, [*common, "--at", "2026-12-04T08:30"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["expected_period"], report["sources"][0]["status"]) == (
        "2026-11", "already_present",
    )  # fmt: skip
    assert len(web.seen) == 2
    down = Web(ManualClock(utc("2026-12-25T00:00")), lambda host, now: httpx.Response(503))
    assert cli(monkeypatch, down, common) == 1


def test_a_window_that_is_already_over_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    web = Web(ManualClock(utc("2026-12-25T00:00")), lambda host, now: OLD)
    assert cli(monkeypatch, web, ["--kind", "nfp", "--at", "2026-12-04T08:30"]) == 2
    assert web.seen == []
    assert "--once" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli(monkeypatch, web, ["--kind", "nfp", "--at", "昨天"])
