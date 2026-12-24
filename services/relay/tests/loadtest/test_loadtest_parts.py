"""压测脚本里不需要起进程的部分：切事件、算分位与丢失、读进程占用、参数与表格。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from relay.loadtest import __main__ as cli
from relay.loadtest import procstat, runner, stack
from relay.loadtest.metrics import Deliveries, summarize
from relay.loadtest.procstat import parse_cpu_time, read_process
from relay.loadtest.report import render_table, to_json
from relay.loadtest.runner import Environment, FetchStats, LevelResult, Options, Report
from relay.loadtest.wire import SseParser
from relay.sse import format_event
from relay.testing import fixture_dir

# ---------------------------------------------------------------- 切事件


def _chunked(*events: bytes) -> bytes:
    head = b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n"
    return head + b"".join(f"{len(e):x}\r\n".encode() + e + b"\r\n" for e in events)


@pytest.mark.parametrize("size", [1, 2, 7, 64, 10_000])
def test_events_are_found_however_the_bytes_are_split(size: int) -> None:
    stream = _chunked(
        b": connected\n\n",
        format_event("block", {"name": "core", "generated_ms": 5}),
        format_event("price", {"symbol": "BTC", "ts_ms": 7}),
        format_event("ping", {"ts_ms": 9}),
    )
    parser = SseParser()
    found = [e for i in range(0, len(stream), size) for e in parser.feed(stream[i : i + size])]
    assert found == [
        ("block", {"name": "core", "generated_ms": 5}),
        ("price", {"symbol": "BTC", "ts_ms": 7}),
        ("ping", {"ts_ms": 9}),
    ]


# ---------------------------------------------------------------- 分位与丢失


def test_percentiles_are_real_samples() -> None:
    found = summarize([float(n) for n in range(100, 0, -1)])
    assert (found.count, found.p50, found.p95, found.p99, found.max) == (100, 50, 95, 99, 100)
    assert summarize([3.0]).p99 == 3
    assert summarize([]).p50 is None


def test_only_events_pushed_while_listening_count() -> None:
    seen = Deliveries()
    seen.sent("a", 10.0, listeners=3)
    seen.sent("b", 11.0, listeners=2)
    seen.received("a", 10.5, listening_since_s=1.0)
    seen.received("a", 12.0, listening_since_s=11.5)  # 后来才连上，这是补发的
    seen.received("b", 11.1, listening_since_s=11.0)
    seen.received("上一级的", 11.2, listening_since_s=1.0)
    summary = seen.summary()
    assert (summary.pushes, summary.expected, summary.received, summary.lost) == (2, 5, 2, 3)
    assert summary.latency.max == 500


# ---------------------------------------------------------------- 进程占用


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0:12.34", 12.34), ("1:02:03", 3723), ("2-00:00:01", 172_801), ("90:00.5", 5400.5)],
)
def test_cpu_time_formats(text: str, seconds: float) -> None:
    assert parse_cpu_time(text) == pytest.approx(seconds)


def test_linux_figures_come_from_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for pid in ("self", "42"):
        (tmp_path / pid).mkdir()
        fields = " ".join(["S", *("0" * 10), "150", "50", *("0" * 8)])
        (tmp_path / pid / "stat").write_text(f"42 (名字 带) 括号) {fields}")
        (tmp_path / pid / "statm").write_text("900 25 3 1 0 5 0")
    monkeypatch.setattr(procstat, "_PROC", tmp_path)
    sample = read_process(42)
    assert sample is not None
    assert sample.rss_bytes == 25 * os.sysconf("SC_PAGE_SIZE")
    assert sample.cpu_s == pytest.approx(200 / os.sysconf("SC_CLK_TCK"))
    assert read_process(43) is None


def test_other_systems_ask_ps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(procstat, "_PROC", tmp_path)
    fake = tmp_path / "ps"
    fake.write_text("#!/bin/sh\necho ' 2048   1:01.50'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert read_process(1) == procstat.ProcSample(2048 * 1024, 61.5)
    fake.write_text("#!/bin/sh\nexit 1\n")
    assert read_process(1) is None


# ---------------------------------------------------------------- 与真环境隔离


def test_the_relay_under_test_never_sees_the_real_settings(tmp_path: Path) -> None:
    inherited = {
        "PATH": "/bin",
        "RELAY_DB_URL": "sqlite:///real.db",
        "relay_ops_wecom_webhook": "https://real.example",
        "RELAY_ADMIN_TOKEN": "real",
    }
    env = stack._environment(tmp_path, 1, 2, 10, inherited)
    assert "real" not in json.dumps(env).replace(str(tmp_path), "")
    assert env["PATH"] == "/bin"
    paths = [env[f"RELAY_{key}"] for key in ("DB_URL", "ARCHIVE_DB_URL", "DATA_DIR")]
    assert all(str(tmp_path) in path for path in paths)
    assert "RELAY_ADMIN_TOKEN" not in env
    other = stack._environment(tmp_path, 1, 2, 10, inherited)
    assert env["RELAY_INGEST_SECRET"] != other["RELAY_INGEST_SECRET"]


def test_seeded_sessions_respect_the_device_limit(tmp_path: Path) -> None:
    path = tmp_path / "relay.db"
    tokens = stack._seed_sessions(f"sqlite:///{path}", 7, 1)
    assert len(set(tokens)) == 7
    with closing(sqlite3.connect(path)) as raw:
        per_code = raw.execute("SELECT count(*) FROM sessions GROUP BY code_id").fetchall()
        assert raw.execute("SELECT max(max_devices) FROM subscription_codes").fetchone() == (3,)
        stored = {row[0] for row in raw.execute("SELECT token_hash FROM sessions")}
    assert sorted(per_code) == [(1,), (3,), (3,)]
    assert not stored & set(tokens), "库里只有哈希"


def test_warnings_are_counted_by_name_only(tmp_path: Path) -> None:
    log = tmp_path / "relay.log"
    lines = (
        {"level": "info", "event": "ok"},
        {"level": "warning", "event": "slow", "ip": "203.0.113.1"},
        {"level": "warning", "event": "slow"},
        {"level": "error", "event": "boom"},
    )
    log.write_text("\n".join(map(json.dumps, lines)) + "\nnot json\n[1]\n")
    assert stack.log_levels(log) == {"slow": 2, "boom": 1}


# ---------------------------------------------------------------- 参数


@pytest.mark.parametrize(
    "argv",
    [
        ["--levels", "a"],
        ["--levels", ""],
        ["--levels", "0,5"],
        ["--levels", "20,10"],
        ["--levels", "10,10"],
        ["--levels", "20001"],
        ["--hold-s", "0"],
        ["--hold-s", "x"],
        ["--hold-s", "nan"],
        ["--url", "http://example.com"],
    ],
)
def test_bad_arguments_exit_with_two(argv: list[str]) -> None:
    assert cli.main(argv) == cli.EXIT_USAGE


def _script(outcome: Report | Exception) -> Callable[[Options], object]:
    async def fake(_options: Options) -> Report:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return fake


def _report(*levels: LevelResult) -> Report:
    env = Environment("Linux x86_64", "3.13.0", 8, (1.0, 2.0, 3.0), (4.0, 5.0, 6.0))
    return Report(env, 20, 287_150, 80.0, levels, (("sse_slow_subscribers_dropped", 2),))


def _level(fetch: FetchStats | None = None) -> LevelResult:
    prices, blocks = Deliveries(), Deliveries()
    prices.sent(1, 1.0, listeners=500)
    prices.received(1, 1.0125, listening_since_s=0.5)
    return LevelResult(
        target=500, connected=499, refused=1, cut=0, connect_s=1.5, hold_s=125.0,
        price=prices.summary(), blocks=blocks.summary(), api=summarize([2.0]), fetch=fetch,
        rss_mib=None, cpu_pct=12.5, generator_lag=summarize([0.4]),
    )  # fmt: skip


def test_the_table_and_the_json_carry_the_same_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = FetchStats(summarize([5.0, 9.0]), failed=3, mib=1.5, drained=False)
    monkeypatch.setattr(cli, "run", _script(_report(_level(fetch))))
    out, target = io.StringIO(), tmp_path / "result.json"
    assert cli.main(["--json", str(target)], out=out) == cli.EXIT_OK
    text = out.getvalue()
    for expected in ("500 路", "499 / 500", "12.5", "12.5%", "499 / 500", "3 / 2", "没取完", "×2"):
        assert expected in text
    assert "| 中继内存（MiB，最大） | — |" in text
    level = json.loads(target.read_text())["levels"][0]
    assert (level["price"]["lost"], level["blocks"]["lost"]) == (499, 0)
    assert level["price"]["latency"]["p99"] == 12.5


def test_a_run_without_fetching_leaves_those_rows_blank() -> None:
    report = _report(_level())
    assert "| 取块流量（MiB） | — |" in render_table(report)
    assert to_json(report)["levels"][0]["fetch"] is None


def test_failures_exit_with_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "run", _script(runner.LoadTestError("起不来")))
    assert cli.main([], out=io.StringIO()) == cli.EXIT_FAILED
    monkeypatch.setattr(cli, "run", _script(_report()))
    assert cli.main(["--json", "/nonexistent/x.json"], out=io.StringIO()) == cli.EXIT_FAILED


# ---------------------------------------------------------------- 块与节拍


def test_blocks_can_come_from_a_directory(tmp_path: Path) -> None:
    source = (fixture_dir() / "core.envelope.json").read_bytes()
    (tmp_path / "core.json").write_bytes(source)
    (tmp_path / "别的.json").write_text("{}")
    assert [item.block for item in runner.load_payloads(tmp_path)] == ["core"]
    with pytest.raises(runner.LoadTestError, match="没有块文件"):
        runner.load_payloads(tmp_path / "空")


def test_an_outdated_block_file_is_named_with_the_reason(tmp_path: Path) -> None:
    """契约升版本后，升级前存下的块用不了：20 个文件里得知道是哪一个、差在哪。"""
    old = json.loads((fixture_dir() / "core.envelope.json").read_bytes())
    (tmp_path / "core.json").write_text(json.dumps({**old, "schema_version": "core-0.1"}))
    with pytest.raises(runner.LoadTestError, match=r"core\.json.*core-0\.1"):
        runner.load_payloads(tmp_path)


def test_an_unreadable_block_file_is_reported_without_its_path(tmp_path: Path) -> None:
    (tmp_path / "core.json").write_bytes((fixture_dir() / "core.envelope.json").read_bytes())
    (tmp_path / "core.json").chmod(0)
    with pytest.raises(runner.LoadTestError, match=r"core\.json") as failed:
        runner.load_payloads(tmp_path)
    assert str(tmp_path) not in str(failed.value)


async def test_a_slow_round_skips_beats_instead_of_catching_up() -> None:
    seen: list[int] = []

    async def action(index: int) -> None:
        seen.append(index)
        if index == 0:
            await asyncio.sleep(0.25)

    await runner._repeat(action, 0.1, time.monotonic() + 0.5, first_after_s=0)
    assert seen == list(range(len(seen)))
    assert len(seen) <= 4
