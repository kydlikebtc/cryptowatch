"""命令行：once / run / replay 端到端（采集器用替身，中继用 respx）。"""

import asyncio
import dataclasses
import os
import signal
import sqlite3
import sys
import types
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
import respx

from common.clock import FixedClock, SystemClock
from common.signing import verify
from contract import parse_core_envelope, parse_squeeze_envelope
from squeeze import __main__ as cli
from squeeze import app as app_module
from squeeze import wiring
from squeeze.config import load_settings
from squeeze.domain import DeepRow
from squeeze.storage import SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_scenario

SECRET = "cli-test-secret"
RELAY = "http://relay.test"
NOW = 1_800_000_000_000


class _ClosableCollector(FakeCollector):
    closed = False

    async def aclose(self) -> None:
        type(self).closed = True


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db = tmp_path / "data" / "squeeze.db"
    monkeypatch.setenv("RELAY_INGEST_SECRET", SECRET)
    monkeypatch.setenv("RELAY_INGEST_URL", RELAY)
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{db}")
    monkeypatch.setenv("SQUEEZE_PUBLISH_BACKOFF_S", "0")
    monkeypatch.setenv("SQUEEZE_PUBLISH_RETRIES", "1")
    monkeypatch.delenv("SQUEEZE_RULES_PATH", raising=False)
    monkeypatch.delenv("SQUEEZE_INTERVAL_S", raising=False)
    monkeypatch.chdir(tmp_path)
    return db


@pytest.fixture
def fake_collectors(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(clock: object) -> tuple[FakeCollector, ...]:
        binance, okx = make_scenario(NOW)
        closable = _ClosableCollector(
            name="binance",
            universe=binance.universe,
            spot_bases=binance.spot_bases,
            deep=binance.deep,
        )
        return closable, okx

    _ClosableCollector.closed = False
    monkeypatch.setattr(cli, "build_collectors", build)


def _routes(router: respx.MockRouter, status: int = 204) -> tuple[respx.Route, respx.Route]:
    squeeze = router.post(f"{RELAY}/ingest/blocks/squeeze").mock(
        return_value=httpx.Response(status)
    )
    core = router.post(f"{RELAY}/ingest/blocks/core").mock(return_value=httpx.Response(status))
    return squeeze, core


def _assert_signed(request: httpx.Request, block: str) -> None:
    ts_s = int(request.headers["X-Timestamp"])
    assert verify(SECRET, ts_s, block, request.content, request.headers["X-Signature"], ts_s, 60)


@pytest.mark.usefixtures("fake_collectors")
def test_once_scans_persists_and_publishes(env: Path, respx_mock: respx.MockRouter) -> None:
    squeeze_route, core_route = _routes(respx_mock)
    assert cli.main(["once"]) == cli.EXIT_OK

    envelope = parse_squeeze_envelope(squeeze_route.calls.last.request.content)
    assert [c.sym for c in envelope.payload.candidates] == ["HOT", "HOT", "PUMP"]
    assert envelope.cadence_s == 600
    _assert_signed(squeeze_route.calls.last.request, "squeeze")
    core = parse_core_envelope(core_route.calls.last.request.content)
    assert [h.source for h in core.payload.data_health] == ["binance.rest", "okx.rest"]
    _assert_signed(core_route.calls.last.request, "core")

    repo = SqueezeRepo(create_db_engine(f"sqlite:///{env}"))
    signals, spells = repo.recent_signals(10), repo.stage_spells()
    repo.close()
    # 全新的库：第一轮只记下各合约现在处于什么阶段，不知道何时进入，也不产生信号。
    assert signals == ()
    assert [(s.sym, s.stage_entered_ms) for s in envelope.payload.candidates] == [
        ("HOT", None),
        ("HOT", None),
        ("PUMP", None),
    ]
    assert len(spells) == 4
    assert _ClosableCollector.closed is True


@pytest.mark.usefixtures("fake_collectors", "env")
def test_once_returns_failure_when_relay_rejects(respx_mock: respx.MockRouter) -> None:
    squeeze_route, _ = _routes(respx_mock, status=503)
    assert cli.main(["once"]) == cli.EXIT_FAILED
    assert squeeze_route.call_count == 2  # 首次 + 1 次重试


@pytest.mark.usefixtures("fake_collectors", "env")
def test_once_survives_bad_rules_and_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SQUEEZE_RULES_PATH", str(tmp_path / "missing.json"))
    assert cli.main(["once"]) == cli.EXIT_CONFIG
    monkeypatch.delenv("SQUEEZE_RULES_PATH")
    monkeypatch.setenv("SQUEEZE_DB_URL", "bogus-url")
    assert cli.main(["once"]) == cli.EXIT_FAILED


def test_missing_secret_is_a_config_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["once"]) == cli.EXIT_CONFIG


@pytest.mark.usefixtures("env")
def test_unexpected_crash_is_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(clock: object) -> tuple[FakeCollector, ...]:
        raise RuntimeError("采集器装配失败")

    monkeypatch.setattr(cli, "build_collectors", boom)
    assert cli.main(["once"]) == cli.EXIT_FAILED


def test_unknown_command_exits_with_usage_error() -> None:
    with pytest.raises(SystemExit):
        cli.main(["nope"])
    with pytest.raises(SystemExit):
        cli.main(["replay"])  # 缺 --fixtures


@pytest.mark.usefixtures("fake_collectors", "env")
async def test_run_loops_until_stopped(respx_mock: respx.MockRouter) -> None:
    stop = asyncio.Event()
    squeeze_route, core_route = _routes(respx_mock)

    def stop_after_second(request: httpx.Request) -> httpx.Response:
        if core_route.call_count >= 1:
            stop.set()
        return httpx.Response(204)

    core_route.mock(side_effect=stop_after_second)
    settings = load_settings().model_copy(update={"interval_s": 1})
    code = await asyncio.wait_for(
        cli.serve(settings, forever=True, clock=SystemClock(), stop=stop), timeout=10
    )
    assert code == cli.EXIT_OK
    assert squeeze_route.call_count == 2
    assert _ClosableCollector.closed is True


def _dead_scenario() -> tuple[FakeCollector, ...]:
    return tuple(
        dataclasses.replace(c, fail=frozenset({"fetch_universe"})) for c in make_scenario(NOW)
    )


@pytest.mark.usefixtures("env")
async def test_run_recovers_from_an_outage_without_waiting_a_whole_interval(
    monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    """间隔用默认的 600 秒：第二轮能在几秒内跑完，说明走的是提前重试。"""
    stop = asyncio.Event()
    squeeze_route, core_route = _routes(respx_mock)
    collectors = _dead_scenario()

    def network_is_back(_request: httpx.Request) -> httpx.Response:
        if core_route.call_count == 0:
            for collector in collectors:
                collector.fail = frozenset()
        else:
            stop.set()
        return httpx.Response(204)

    core_route.mock(side_effect=network_is_back)
    monkeypatch.setattr(cli, "build_collectors", lambda clock: collectors)
    monkeypatch.setattr(app_module, "OUTAGE_RETRY_S", 0.01)
    code = await asyncio.wait_for(
        cli.serve(load_settings(), forever=True, clock=SystemClock(), stop=stop), timeout=10
    )
    assert code == cli.EXIT_OK
    assert (squeeze_route.call_count, core_route.call_count) == (1, 2)


@pytest.mark.usefixtures("env")
def test_once_fails_when_no_exchange_could_be_reached(
    monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    """中继好好的，发出去的只有「数据源断开」：不能当成跑成了。"""
    route = respx_mock.post(url__startswith=RELAY).mock(return_value=httpx.Response(204))
    monkeypatch.setattr(cli, "build_collectors", lambda clock: _dead_scenario())
    assert cli.main(["once"]) == cli.EXIT_FAILED
    assert [call.request.url.path for call in route.calls] == ["/ingest/blocks/core"]


class _HangingCollector(_ClosableCollector):
    """深扫一直不回来：停机信号总是落在一轮的半路上。"""

    entered: asyncio.Event

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        self.entered.set()
        await asyncio.Event().wait()
        return []


def _run_rows(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return int(conn.execute("SELECT count(*) FROM runs").fetchone()[0])
    finally:
        conn.close()


async def test_sigterm_in_the_middle_of_a_scan_stops_cleanly_and_leaves_no_half_round(
    env: Path, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    squeeze_route, _ = _routes(respx_mock)
    healthy, okx = make_scenario(NOW)
    hanging = _HangingCollector(
        name="binance", universe=healthy.universe, spot_bases=healthy.spot_bases
    )
    hanging.entered = asyncio.Event()
    monkeypatch.setattr(_HangingCollector, "closed", False)
    monkeypatch.setattr(cli, "build_collectors", lambda clock: (hanging, okx))
    closed_repos: list[SqueezeRepo] = []
    real_close = SqueezeRepo.close

    def close(self: SqueezeRepo) -> None:
        closed_repos.append(self)
        real_close(self)

    monkeypatch.setattr(SqueezeRepo, "close", close)
    task = asyncio.create_task(cli.serve(load_settings(), forever=True, clock=SystemClock()))
    await asyncio.wait_for(hanging.entered.wait(), timeout=5)
    os.kill(os.getpid(), signal.SIGTERM)

    assert await asyncio.wait_for(task, timeout=5) == cli.EXIT_OK
    assert _HangingCollector.closed is True
    assert len(closed_repos) == 1
    assert squeeze_route.call_count == 0
    assert _run_rows(env) == 0  # 被打断的一轮什么都没写，不存在「进行中」的记录

    monkeypatch.setattr(cli, "build_collectors", lambda clock: make_scenario(NOW))
    assert await cli.serve(load_settings(), forever=False, clock=SystemClock()) == cli.EXIT_OK
    assert _run_rows(env) == 1
    assert squeeze_route.call_count == 1


# ---------------------------------------------------------------- replay


@pytest.mark.usefixtures("env")
def test_replay_publishes_fixture_envelopes_with_fresh_times(
    respx_mock: respx.MockRouter, contract_fixtures_dir: Path
) -> None:
    squeeze_route, core_route = _routes(respx_mock)
    original = parse_squeeze_envelope(
        (contract_fixtures_dir / "squeeze.envelope.json").read_bytes()
    )
    before_ms = SystemClock().now_ms()

    assert cli.main(["replay", "--fixtures", str(contract_fixtures_dir)]) == cli.EXIT_OK

    sent = parse_squeeze_envelope(squeeze_route.calls.last.request.content)  # 含 content_hash 校验
    _assert_signed(squeeze_route.calls.last.request, "squeeze")
    _assert_signed(core_route.calls.last.request, "core")
    delta = sent.generated_ms - original.generated_ms
    assert sent.generated_ms >= before_ms
    assert sent.content_hash != original.content_hash
    assert sent.payload.run.finished_ms == original.payload.run.finished_ms + delta
    assert sent.payload.run.duration_ms == original.payload.run.duration_ms
    assert sent.payload.signals[0].triggered_ms == original.payload.signals[0].triggered_ms + delta
    assert sent.payload.rules == original.payload.rules
    assert [c.sym for c in sent.payload.candidates] == [c.sym for c in original.payload.candidates]
    core = parse_core_envelope(core_route.calls.last.request.content)
    assert core.generated_ms == sent.generated_ms


@pytest.mark.usefixtures("env")
def test_replay_age_backdates_generated_ms(
    respx_mock: respx.MockRouter, contract_fixtures_dir: Path
) -> None:
    squeeze_route, core_route = _routes(respx_mock)
    before_ms = SystemClock().now_ms()
    args = ["replay", "--fixtures", str(contract_fixtures_dir), "--age-s", "1000"]
    assert cli.main(args) == cli.EXIT_OK
    after_ms = SystemClock().now_ms()
    sent = parse_squeeze_envelope(squeeze_route.calls.last.request.content)
    assert before_ms - 1_000_000 <= sent.generated_ms <= after_ms - 1_000_000
    assert sent.payload.run.finished_ms <= sent.generated_ms
    assert parse_core_envelope(core_route.calls.last.request.content).generated_ms == (
        sent.generated_ms
    )
    with pytest.raises(SystemExit):
        cli.main(["replay", "--fixtures", str(contract_fixtures_dir), "--age-s", "-1"])


@pytest.mark.usefixtures("env")
def test_replay_keep_times_only_restamps_envelope(
    respx_mock: respx.MockRouter, contract_fixtures_dir: Path
) -> None:
    squeeze_route, _ = _routes(respx_mock)
    original = parse_squeeze_envelope(
        (contract_fixtures_dir / "squeeze.envelope.json").read_bytes()
    )
    args = ["replay", "--fixtures", str(contract_fixtures_dir), "--keep-times"]
    assert cli.main(args) == cli.EXIT_OK
    sent = parse_squeeze_envelope(squeeze_route.calls.last.request.content)
    assert sent.payload == original.payload
    assert sent.content_hash == original.content_hash
    assert sent.generated_ms != original.generated_ms  # 只有信封时刻换成了现在


@pytest.mark.usefixtures("env")
def test_replay_failures(
    respx_mock: respx.MockRouter, contract_fixtures_dir: Path, tmp_path: Path
) -> None:
    assert cli.main(["replay", "--fixtures", str(tmp_path / "nope")]) == cli.EXIT_FAILED
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "squeeze.envelope.json").write_text("{}", encoding="utf-8")
    assert cli.main(["replay", "--fixtures", str(broken)]) == cli.EXIT_FAILED
    _routes(respx_mock, status=401)
    assert cli.main(["replay", "--fixtures", str(contract_fixtures_dir)]) == cli.EXIT_FAILED


# ---------------------------------------------------------------- wiring


def test_build_collectors_uses_the_collectors_package_lazily(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[tuple[str, object, object]] = []

    def factory(name: str) -> object:
        def build(settings: object, *, clock: object) -> FakeCollector:
            built.append((name, settings, clock))
            return FakeCollector(name=name)

        return build

    package = types.ModuleType("squeeze.collectors")
    vars(package).update(
        CollectorSettings=lambda: "collector-settings",
        build_binance_collector=factory("binance"),
        build_okx_collector=factory("okx"),
    )
    monkeypatch.setitem(sys.modules, "squeeze.collectors", package)

    clock = FixedClock(NOW)
    binance, okx = wiring.build_collectors(clock)
    assert (binance.name, okx.name) == ("binance", "okx")
    assert built == [
        ("binance", "collector-settings", clock),
        ("okx", "collector-settings", clock),
    ]


def test_real_collectors_satisfy_the_protocol_without_network() -> None:
    from squeeze.collectors import BinanceCollector, OkxCollector
    from squeeze.domain import ExchangeCollector

    binance, okx = wiring.build_collectors(FixedClock(NOW))
    try:
        assert isinstance(binance, BinanceCollector)
        assert isinstance(okx, OkxCollector)
        assert isinstance(binance, ExchangeCollector)
        assert (binance.name, okx.name) == ("binance", "okx")
    finally:
        asyncio.run(wiring.close_collectors((binance, okx)))


async def test_close_collectors_tolerates_missing_and_failing_aclose() -> None:
    class Failing(FakeCollector):
        async def aclose(self) -> None:
            raise RuntimeError("close failed")

    class SyncClose(FakeCollector):
        closed = False

        def aclose(self) -> None:
            self.closed = True

    sync = SyncClose(name="okx")
    await wiring.close_collectors((FakeCollector(name="binance"), Failing(name="okx"), sync))
    assert sync.closed is True
