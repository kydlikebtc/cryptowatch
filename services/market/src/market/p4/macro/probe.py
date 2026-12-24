"""公布值探测（只读、一次性，不接进服务）：官方接口在公布时刻之后多久才出现新值。

    uv run python -m market.p4.macro.probe --kind nfp --out nfp.json     # 等到下一次公布，自动查
    uv run python -m market.p4.macro.probe --kind nfp --once             # 只问一次，确认接口通

公布时刻默认取兜底日程表里的下一次；从公布前 60 秒起每 30 秒问一次，见到新值、问满次数或窗口结束
就停。不需要密钥、不读服务配置、不碰数据库；需要代理时用标准的 `HTTPS_PROXY` 或 `--proxy`。

延迟只能给出上下界：`min` 是最后一次**没看到**新值的请求发出时刻，`max` 是第一次**看到**它的响应
收到时刻，都减去公布时刻。启动时就已经有新值的，只说「已经有了」，不给延迟。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from statistics import median
from typing import Any, Final, get_args
from zoneinfo import ZoneInfo

import httpx

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from market.p4.macro.ettime import local_date, local_to_utc_ms
from market.p4.macro.probe_sources import (
    SOURCES,
    ProbeError,
    ProbeKind,
    ProbeSource,
    QuotaError,
    Readings,
)
from market.p4.macro.ruleset import load_calendar_fallback
from netkit import build_async_client

__all__ = ["ProbePlan", "main", "make_plan", "next_release", "watch"]

_log = get_logger(__name__)

Sleep = Callable[[float], Awaitable[None]]
Report = dict[str, Any]
_MS: Final = 1000
_EASTERN: Final = ZoneInfo("America/New_York")
_MIN_INTERVAL_S: Final = 30
_LEAD_S: Final = 60
_FOLLOW_S: Final = 45 * 60
_NAP_S: Final = 60.0
"""一次最多睡这么久就回来看一眼钟：合盖休眠时单次长睡会睡过头。"""
_TIMEOUT_S: Final = 10.0
_MAX_CONNECTIONS: Final = 4
"""每个来源同时最多一个请求，留一倍余量。"""
_REFUSED: Final = frozenset({httpx.codes.FORBIDDEN, httpx.codes.TOO_MANY_REQUESTS})
_EXIT_USAGE: Final = 2


# ------------------------------------------------------------------ 计划
@dataclass(frozen=True, slots=True)
class ProbePlan:
    """查什么、什么时候查。

    Attributes:
        expected_period: 等的是哪个月的数据；这三类公布的都是上一个月。
        once: 只问一次，不管公布窗口（自检接口用）。
    """

    kind: ProbeKind
    release_ms: int
    expected_period: str
    sources: tuple[ProbeSource, ...]
    interval_s: int
    lead_s: int
    follow_s: int
    once: bool

    @property
    def end_ms(self) -> int:
        return self.release_ms + self.follow_s * _MS


def make_plan(
    *,
    kind: ProbeKind,
    release_ms: int,
    sources: Sequence[str] = tuple(SOURCES),
    interval_s: int = _MIN_INTERVAL_S,
    lead_s: int = _LEAD_S,
    follow_s: int = _FOLLOW_S,
    once: bool = False,
) -> ProbePlan:
    """拼一份计划。

    Raises:
        ValueError: 间隔短于 30 秒（会打满对方的限额），或窗口长度为负。
    """
    if interval_s < _MIN_INTERVAL_S:
        raise ValueError(f"interval_s 不能小于 {_MIN_INTERVAL_S}")
    if lead_s < 0 or follow_s < 0:
        raise ValueError("lead_s 与 follow_s 不能为负数")
    day = local_date(release_ms, _EASTERN)
    year, month = (day.year, day.month - 1) if day.month > 1 else (day.year - 1, 12)
    return ProbePlan(
        kind=kind,
        release_ms=release_ms,
        expected_period=f"{year}-{month:02d}",
        sources=tuple(SOURCES[name] for name in sources),
        interval_s=interval_s,
        lead_s=lead_s,
        follow_s=follow_s,
        once=once,
    )


def next_release(kind: ProbeKind, now_ms: int, *, follow_s: int) -> int:
    """兜底日程表里的下一次公布；刚公布不久、还在观察窗口内的算这一次。

    Raises:
        ValueError: 表里已经没有后续日程。
    """
    ahead = [
        row.ts_ms
        for row in load_calendar_fallback()
        if row.kind == kind and row.ts_ms + follow_s * _MS >= now_ms
    ]
    if not ahead:
        raise ValueError(f"日程表里没有后续的 {kind}，请用 --at 指定公布时刻")
    return min(ahead)


# ------------------------------------------------------------------ 一个来源的记录
@dataclass(slots=True)
class _Track:
    """一个来源从头到尾看到了什么。"""

    source: ProbeSource
    plan: ProbePlan
    requests: int = 0
    answered: int = 0
    last_absent_ms: int | None = None
    first_seen_ms: int | None = None
    before: Readings = field(default_factory=dict)
    after: Readings = field(default_factory=dict)
    stopped: str | None = None
    errors: list[Report] = field(default_factory=list)
    ahead_ms: list[float] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.first_seen_ms is None and self.stopped is None

    @property
    def status(self) -> str:
        if self.first_seen_ms is not None:
            return "already_present" if self.last_absent_ms is None else "seen"
        return "not_seen" if self.answered else "no_data"

    async def ask(self, client: httpx.AsyncClient, clock: Clock) -> None:
        """问一次并记下结果；任何网络与格式问题都只算这一次失败。"""
        self.requests += 1
        sent_ms = clock.now_ms()
        try:
            response = await client.get(self.source.url(self.plan.kind))
            got_ms = clock.now_ms()
            self._note_clock(response, (sent_ms + got_ms) / 2)
            if response.status_code in _REFUSED:
                raise QuotaError(f"HTTP {response.status_code}")
            if response.status_code != httpx.codes.OK:
                raise ProbeError(f"HTTP {response.status_code}")
            self._note_readings(self.source.parse(response.text), sent_ms, got_ms)
        except QuotaError as exc:
            self.stopped = "refused"
            self._note_error(sent_ms, str(exc))
        except ProbeError as exc:
            self._note_error(sent_ms, str(exc))
        except httpx.HTTPError as exc:
            self._note_error(sent_ms, type(exc).__name__)  # 报错原文可能带代理地址，只记类型
        if self.active and self.requests >= self.source.max_requests:
            self.stopped = "request_limit"
            _log.warning("probe_request_limit", source=self.source.name, requests=self.requests)

    def _note_readings(self, found: Readings, sent_ms: int, got_ms: int) -> None:
        self.answered += 1
        present = self.plan.expected_period in found
        if present:
            self.first_seen_ms, self.after = got_ms, found
        else:
            self.last_absent_ms, self.before = sent_ms, found
        _log.info("probe_answer", source=self.source.name, present=present, sent_ms=sent_ms,
                  latest=max(found), cost_ms=got_ms - sent_ms)  # fmt: skip

    def _note_error(self, at_ms: int, error: str) -> None:
        self.errors.append({"at_ms": at_ms, "error": error})
        _log.warning("probe_request_failed", source=self.source.name, at_ms=at_ms, error=error)

    def _note_clock(self, response: httpx.Response, local_ms: float) -> None:
        """对方响应头里的时间（精确到秒）减本机时间；本机钟不准时延迟读数要按它修正。"""
        try:
            server = parsedate_to_datetime(response.headers["Date"])
        except (KeyError, ValueError):
            return
        self.ahead_ms.append(server.replace(tzinfo=UTC).timestamp() * _MS - local_ms)

    def report(self) -> Report:
        """写进 JSON 的样子。"""
        previous = max(self.before) if self.before else None
        old = self.before.get(previous) if previous else None
        revised = self.after.get(previous) if previous else None
        return {
            "name": self.source.name,
            "url": self.source.url(self.plan.kind),
            "status": self.status,
            "last_absent_ms": self.last_absent_ms,
            "first_seen_ms": self.first_seen_ms,
            "delay_s": self._delay(),
            "value": self.after.get(self.plan.expected_period),
            "latest_period": max(self.after or self.before, default=None),
            "previous_value": old,
            "previous_revised_to": revised if revised != old else None,
            "requests": self.requests,
            "stopped": self.stopped,
            "server_clock_ahead_s": round(median(self.ahead_ms) / _MS, 1)
            if self.ahead_ms
            else None,
            "errors": list(self.errors),
        }

    def _delay(self) -> dict[str, float | None] | None:
        if self.last_absent_ms is None:
            return None

        def since(ms: int | None) -> float | None:
            return None if ms is None else round((ms - self.plan.release_ms) / _MS, 1)

        return {"min": since(self.last_absent_ms), "max": since(self.first_seen_ms)}


# ------------------------------------------------------------------ 主流程
def _report(
    plan: ProbePlan, tracks: Sequence[_Track], started_ms: int, now_ms: int, missed: int,
    interrupted: bool,
) -> Report:  # fmt: skip
    seen = any(track.first_seen_ms is not None for track in tracks)
    return {
        "kind": plan.kind,
        "release_ms": plan.release_ms,
        "release_utc": datetime.fromtimestamp(plan.release_ms / _MS, UTC).isoformat(),
        "expected_period": plan.expected_period,
        "interval_s": plan.interval_s,
        "once": plan.once,
        "started_ms": started_ms,
        "finished_ms": now_ms,
        "interrupted": interrupted,
        "missed_ticks": missed,
        # 自检只问接口通不通；正式探测要真的见到新值才算成
        "ok": all(track.answered for track in tracks) if plan.once else seen,
        "sources": [track.report() for track in tracks],
    }


async def _wait_until(target_ms: int, clock: Clock, sleep: Sleep) -> None:
    while (left_ms := target_ms - clock.now_ms()) > 0:
        await sleep(min(left_ms / _MS, _NAP_S))


async def watch(
    plan: ProbePlan,
    client: httpx.AsyncClient,
    clock: Clock,
    sleep: Sleep = asyncio.sleep,
    *,
    save: Callable[[Report], None] | None = None,
) -> Report:
    """按计划逐次查询，返回报告；被中断（Ctrl-C）时返回已经看到的部分。

    Args:
        save: 每查完一轮就把当时的报告交给它，进程被杀掉也只丢最后一轮。
    """
    started_ms = clock.now_ms()
    first_ms = started_ms if plan.once else plan.release_ms - plan.lead_s * _MS
    last = 0 if plan.once else (plan.lead_s + plan.follow_s) // plan.interval_s
    step_ms = plan.interval_s * _MS
    tracks = [_Track(source, plan) for source in plan.sources]
    missed, tick, interrupted = 0, 0, False
    if (late := (started_ms - first_ms) // step_ms) > 0:  # 启动晚了：从现在这一次开始
        tick = late
    _log.info("probe_started", kind=plan.kind, release_ms=plan.release_ms, first_ms=first_ms,
              expected=plan.expected_period, sources=[s.name for s in plan.sources])  # fmt: skip
    try:
        while tick <= last and any(track.active for track in tracks):
            await _wait_until(first_ms + tick * step_ms, clock, sleep)
            due = (clock.now_ms() - first_ms) // step_ms
            if due > tick:  # 睡过头了（休眠、时钟往前跳）：只查一次，不把漏掉的补着连发
                missed += due - tick
                _log.warning("probe_ticks_missed", missed=due - tick, now_ms=clock.now_ms())
                tick = due
            await asyncio.gather(*(t.ask(client, clock) for t in tracks if t.active))
            tick += 1
            if save is not None:
                save(_report(plan, tracks, started_ms, clock.now_ms(), missed, interrupted=False))
    except asyncio.CancelledError:
        interrupted = True
        _log.warning("probe_interrupted", now_ms=clock.now_ms())
    report = _report(plan, tracks, started_ms, clock.now_ms(), missed, interrupted)
    _log.info("probe_finished", ok=report["ok"], missed_ticks=missed,
              statuses={track.source.name: track.status for track in tracks})  # fmt: skip
    return report


# ------------------------------------------------------------------ 命令行
def _client(proxy: str | None) -> httpx.AsyncClient:
    return build_async_client(
        proxy=proxy,
        timeout_s=_TIMEOUT_S,
        max_connections=_MAX_CONNECTIONS,
        user_agent="macro-release-probe/1",
    )


def _eastern(text: str) -> int:
    try:
        return local_to_utc_ms(datetime.fromisoformat(text), _EASTERN)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"要写成美东当地时间，例如 2027-01-08T08:30: {text}"
        ) from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m market.p4.macro.probe", description="探测官方接口在公布后多久出现新值"
    )
    add = parser.add_argument
    add("--kind", required=True, choices=get_args(ProbeKind), help="非农 / 消费者价格 / 生产者价格")
    add("--at", type=_eastern, help="公布时刻，美东当地时间；缺省取日程表里的下一次")
    add("--source", action="append", choices=tuple(SOURCES), help="可重复；缺省两个都查")
    add("--interval", type=int, default=_MIN_INTERVAL_S, help="查询间隔，秒，不小于 30")
    add("--lead", type=int, default=_LEAD_S, help="公布前多少秒开始查")
    add("--follow", type=int, default=_FOLLOW_S, help="公布后最多查多少秒")
    add("--once", action="store_true", help="只问一次，确认接口可用，不等公布窗口")
    add("--proxy", help="HTTP 代理；缺省按 HTTPS_PROXY 等标准环境变量")
    add("--out", type=Path, help="JSON 写到这个文件；缺省打印到标准输出")
    return parser


def _write(path: Path, report: Report) -> None:
    """先写临时文件再换名：中途被杀也不会留下半截 JSON。"""
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


async def _run(
    plan: ProbePlan, proxy: str | None, out: Path | None, clock: Clock, sleep: Sleep
) -> Report:
    save = None if out is None else lambda report: _write(out, report)
    async with _client(proxy) as client:
        return await watch(plan, client, clock, sleep, save=save)


def main(
    argv: Sequence[str] | None = None, *, clock: Clock | None = None, sleep: Sleep = asyncio.sleep
) -> int:
    """命令行入口：见到新值（或自检接口可用）返回 0，否则 1，用法或时间不对 2。"""
    configure("macro-release-probe", stream=sys.stderr)
    args, now = _parser().parse_args(argv), clock or SystemClock()
    try:
        release_ms = args.at or next_release(args.kind, now.now_ms(), follow_s=args.follow)
        plan = make_plan(
            kind=args.kind, release_ms=release_ms, sources=tuple(args.source or SOURCES),
            interval_s=args.interval, lead_s=args.lead, follow_s=args.follow, once=args.once,
        )  # fmt: skip
    except ValueError as exc:  # 只有计划本身不成立才会到这里
        _log.error("probe_not_started", reason=str(exc))
        return _EXIT_USAGE
    if not plan.once and now.now_ms() > plan.end_ms:
        _log.error(
            "probe_not_started", reason="这次公布的观察窗口已经结束；只想确认接口可用请加 --once"
        )
        return _EXIT_USAGE
    report = asyncio.run(_run(plan, args.proxy, args.out, now, sleep))
    if args.out is None:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        _write(args.out, report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
