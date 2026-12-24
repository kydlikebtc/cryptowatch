"""P4 接进主循环（真实计算器，不用替身）：

- 开关关闭、以及打开但没有任务出东西时，发出去的每个信封与只有 P2 时逐字节相同；
- P4 的任务抛异常、交坏数据，都不影响 P1 / P2 的块；
- 补丁、新增块、周期真的进了信封，没发成的新增块下一轮重发；
- 高周期 K 线表里 `symbol="QQQ"` 的行不会混进 BTC 的任何计算。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from contract import SentinelEvent, parse_envelope, samples
from market.config import Settings
from market.domain import BarHtf, HtfInterval, SourceHealth, Venue
from market.p4 import wiring as p4_wiring
from market.p4.api import CycleCtx, JobResult, P4Deps
from market.p4.storage import P4Store
from market.p4.structure_feed import CURSOR_KEY
from market.p4.wiring import P4Inputs, P4Link, connect_p4
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime import cli
from market.runtime.cycle import CycleReport, Service
from market.runtime.p2.history import HistoryParams, load_history
from market.runtime.sources import Sources
from market.runtime.testing import (
    FakeFullVenue,
    FakeHl,
    FakeMacro,
    FakeOiVenue,
    FakeOptions,
    FakePerpVenue,
    FakeSpotVenue,
    ManualClock,
)
from market.runtime.tuning import Tuning
from market.runtime.wiring import P2Rules, build_service
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo, open_repo
from publish import PublishConfig, Publisher

from .conftest import NOW_MS, RELAY, SECRET, Relay
from .p2_fakes import HOUR, MIN, T0, seed_bars

MAIN_MS = 60_000
SEEDED_MIN = (NOW_MS - T0) // MIN
HTF_STEP: dict[HtfInterval, int] = {
    "1h": HOUR, "4h": 4 * HOUR, "1d": 24 * HOUR, "1w": 168 * HOUR,
}  # fmt: skip
NINE = {"options", "derivatives", "structure", "market", "range", "pivots", "sentinels",
        "ladder", "macro"}  # fmt: skip
LinkMaker = Callable[[P4Inputs], P4Link]


def no_p4(_inputs: P4Inputs) -> P4Link:
    """只有 P2 时的样子：`Service` 的缺省值。"""
    return P4Link()


def full_sources(clock: ManualClock) -> Sources:
    return Sources(
        rest=(FakeFullVenue("binance", clock), FakeOiVenue("binance_coinm", clock),
              FakePerpVenue("bybit", clock), FakePerpVenue("okx", clock),
              FakeSpotVenue("coinbase", clock)),
        hl=FakeHl("hyperliquid", clock),
        options=FakeOptions("deribit", clock),
        macro=FakeMacro("defillama", clock),  # type: ignore[arg-type]
    )  # fmt: skip


@dataclass
class Stage:
    """每次 `open` 都是全新的一套（时钟、采集器、服务），只有库由调用方给。"""

    settings: Settings
    rules: MarketRules
    p2_rules: P2Rules
    relay: Relay
    client: httpx.AsyncClient
    links: list[P4Link] = field(default_factory=list)

    def open(self, repo: MarketRepo, make_link: LinkMaker) -> tuple[Service, ManualClock]:
        clock = ManualClock(NOW_MS)
        cfg = PublishConfig(base_url=RELAY, secret=SECRET, retries=0, backoff_s=0)
        service = build_service(
            self.settings, self.rules, full_sources(clock), repo,
            Publisher(self.client, cfg, clock), clock, Tuning(catchup_max_min=30),
            p2_rules=self.p2_rules,
        )  # fmt: skip
        service.p2_wait = True
        structure = self.p2_rules.structure
        link = make_link(P4Inputs(self.settings, self.rules, structure, repo, clock, None))
        self.links.append(link)
        service.p4 = link
        return service, clock

    async def play(
        self, repo: MarketRepo, make_link: LinkMaker, cycles: int = 4
    ) -> tuple[list[str], list[CycleReport]]:
        """跑几轮，返回发出去的全部信封（规范化的 JSON 文本，按块名排序）与每轮的报告。"""
        service, clock = self.open(repo, make_link)
        sent, reports = [], []
        for _ in range(cycles):
            self.relay.blocks.clear()
            reports.append(await service.run_cycle())
            sent += sorted(json.dumps(b, sort_keys=True) for b in self.relay.blocks)
            clock.advance(MAIN_MS)
        return sent, reports


@pytest.fixture
async def stage(
    clean_env: pytest.MonkeyPatch, tmp_path: Path, rules: MarketRules, relay: Relay,
    structure_rules: StructureRules, sentinel_cfg: EngineCfg,
) -> AsyncIterator[Stage]:  # fmt: skip
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_STATUS_PATH", str(tmp_path / "market.status.json"))
    async with httpx.AsyncClient() as client:
        made = Stage(Settings(), rules, P2Rules(structure_rules, sentinel_cfg), relay, client)
        yield made
        for link in made.links:
            await link.aclose()


def seeded() -> MarketRepo:
    store = open_repo("sqlite://")
    seed_bars(store, SEEDED_MIN)
    return store


@pytest.fixture
def seeded_repo() -> Iterator[MarketRepo]:
    with closing(seeded()) as store:
        yield store


def blocks_of(sent: list[str]) -> set[str]:
    return {json.loads(text)["block"] for text in sent}


# ---------------------------------------------------------------- 与 P2 相同
async def test_switched_off_or_idle_p4_leaves_every_envelope_exactly_as_p2(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_jobs(monkeypatch)

    def switched_off(inputs: P4Inputs) -> P4Link:
        off = inputs.settings.model_copy(update={"p4_enabled": False})
        return connect_p4(P4Inputs(off, *_rest(inputs)))

    runs = {}
    for name, link in (("p2", no_p4), ("off", switched_off), ("idle", connect_p4)):
        with closing(seeded()) as store:
            runs[name], reports = await stage.play(store, link)
            assert all(report.ok for report in reports)
    assert blocks_of(runs["p2"]) == NINE
    assert runs["off"] == runs["p2"]
    assert runs["idle"] == runs["p2"]


def _rest(inputs: P4Inputs) -> tuple[Any, ...]:
    return (inputs.rules, inputs.structure, inputs.store, inputs.clock, inputs.rest)


# ---------------------------------------------------------------- 失败不外溢
class Job:
    """占一个任务位；`act` 决定它交什么、抛什么。"""

    def __init__(self, name: str, act: Callable[[CycleCtx], JobResult]) -> None:
        self.name = name
        self.act = act
        self.seen: list[CycleCtx] = []

    def due(self, now_ms: int) -> bool:
        return True

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        self.seen.append(ctx)
        return self.act(ctx)


def with_jobs(monkeypatch: pytest.MonkeyPatch, *jobs: Job) -> None:
    factories = tuple((job.name, lambda settings, store, job=job: job) for job in jobs)
    monkeypatch.setattr(p4_wiring, "JOB_FACTORIES", factories)


def explode(ctx: CycleCtx) -> JobResult:
    raise RuntimeError("任务坏了")


def rotten(ctx: CycleCtx) -> JobResult:
    broken = samples.build_range_block().model_copy(update={"range_4h": None})
    return JobResult(patched={"range": broken})


@pytest.mark.filterwarnings("ignore:Pydantic serializer")
async def test_broken_jobs_never_touch_p1_or_p2(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(seeded()) as store:
        expected, _ = await stage.play(store, no_p4, cycles=2)
    with_jobs(monkeypatch, Job("a", explode), Job("b", rotten))
    with closing(seeded()) as store:
        sent, reports = await stage.play(store, connect_p4, cycles=2)
    assert sent == expected
    assert all(report.ok for report in reports)  # P4 的失败不算这一轮失败


class SickLink(P4Link):
    """有一个采集源不可用。"""

    def health(self) -> tuple[SourceHealth, ...]:
        return (SourceHealth("binance.lsratio", False, None, None, "超时"),)


async def test_source_health_reaches_the_market_block(
    stage: Stage, seeded_repo: MarketRepo
) -> None:
    await stage.play(seeded_repo, lambda _inputs: SickLink(), cycles=1)
    health = stage.relay.last("market")["payload"]["data_health"]
    assert {"source": "binance.lsratio", "ok": False} in [
        {"source": item["source"], "ok": item["ok"]} for item in health
    ]


# ---------------------------------------------------------------- 补丁与新增块
async def test_patches_and_extra_blocks_go_out_in_their_envelopes(
    stage: Stage, seeded_repo: MarketRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def act(ctx: CycleCtx) -> JobResult:
        patched = ctx.blocks["range"].model_copy(update={"rule_version": "p4-test"})
        extra = {"score": samples.build_score_block()}
        return JobResult(patched={"range": patched}, extra=extra, cadences={"score": 1_800})

    job = Job("panel", act)
    with_jobs(monkeypatch, job)
    _, (report,) = await stage.play(seeded_repo, connect_p4, cycles=1)
    assert set(report.blocks) == NINE | {"score"} == set(stage.relay.names())
    assert stage.relay.last("range")["payload"]["rule_version"] == "p4-test"
    assert stage.relay.last("range")["cadence_s"] == 60  # 补丁不改原来的周期
    assert stage.relay.last("score")["cadence_s"] == 1_800
    for body in stage.relay.blocks:
        parse_envelope(body["block"], body)
    (ctx,) = job.seen
    assert set(ctx.blocks) == NINE
    assert ctx.step is not None  # P2 这一步的输出真的递过来了
    assert ctx.step.now_ms == NOW_MS
    assert all(isinstance(event, SentinelEvent) for event in ctx.new_events)


async def test_an_extra_block_lost_by_the_relay_is_sent_again(
    stage: Stage, seeded_repo: MarketRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = [JobResult(extra={"score": samples.build_score_block()})]
    with_jobs(monkeypatch, Job("scorer", lambda ctx: results.pop() if results else JobResult()))
    service, clock = stage.open(seeded_repo, connect_p4)
    published = []
    for status in (500, 200, 200):
        stage.relay.status = status
        stage.relay.blocks.clear()
        await service.run_cycle()
        published.append("score" in stage.relay.names())
        clock.advance(MAIN_MS)
    assert published == [False, True, False]


# ---------------------------------------------------------------- QQQ 隔离
def qqq_bars(venue: Venue) -> list[BarHtf]:
    """每个周期 300 根，盖住 BTC 也会用到的那些开盘时刻，价格差两个数量级。"""
    return [
        BarHtf(venue, "perp", "QQQ", interval, NOW_MS // step * step - n * step,
               600.0, 650.0, 550.0, 600.0 + n % 7, 9e6)
        for interval, step in HTF_STEP.items()
        for n in range(300)
    ]  # fmt: skip


def p2_series(repo: MarketRepo) -> dict[str, Any]:
    from quant.factors.metrics import METRICS

    store = P4Store(repo._db, "BTC")
    names = [spec.name for spec in METRICS if spec.name.startswith("p2.")]
    return {name: store.points(name, 0, 2**60) for name in names}


async def test_qqq_rows_never_leak_into_btc_calculations(
    stage: Stage, structure_rules: StructureRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只看 P1 / P2 的块与 `p2.*` 序列；本来就要用 QQQ 的宏观任务不参与。"""
    with_jobs(monkeypatch)
    runs = []
    for with_qqq in (False, True):
        with closing(seeded()) as store:
            if with_qqq:
                assert store.upsert_bars_htf([*qqq_bars("binance"), *qqq_bars("bybit")]) > 0
            sent, _ = await stage.play(store, connect_p4)
            params = HistoryParams(NOW_MS, 10 * MIN, HOUR)
            htf = load_history(store, structure_rules, "BTC", params).htf
            cursor = P4Store(store._db, "BTC").kv_get(CURSOR_KEY)
            runs.append((sent, p2_series(store), htf, cursor))
    clean, mixed = runs
    assert blocks_of(clean[0]) == NINE
    assert any(clean[1].values())  # 结构序列确实写了，不是两边都空
    assert set(clean[2]) == {"1d", "1w"}
    assert clean[3] is not None
    assert mixed == clean


# ---------------------------------------------------------------- 进程装配
async def test_serve_with_injected_collectors_builds_p4_without_any_network_source(
    stage: Stage, clean_env: pytest.MonkeyPatch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_jobs(monkeypatch)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    clean_env.setenv("MARKET_BACKFILL_DAYS", "1")
    settings = Settings()
    with closing(open_repo(settings.db_url)) as store:
        seed_bars(store, SEEDED_MIN)
    seen: list[P4Inputs] = []
    closed: list[P4Link] = []

    class Tracked(P4Link):
        async def aclose(self) -> None:
            closed.append(self)
            await super().aclose()

    def spy(inputs: P4Inputs) -> P4Link:
        seen.append(inputs)
        return Tracked(p4_wiring.build_p4_runtime(inputs))

    monkeypatch.setattr(cli, "connect_p4", spy)
    clock = ManualClock(NOW_MS)
    code = await asyncio.wait_for(
        cli.serve(settings, forever=False, clock=clock, sources=full_sources(clock)), 60
    )
    assert code == cli.EXIT_OK
    assert set(stage.relay.names()) == NINE
    (inputs,) = seen
    assert inputs.rest is None
    assert inputs.structure is not None
    assert len(closed) == 1


async def test_hours_missed_while_the_process_was_down_are_filled_before_the_panel(
    stage: Stage, clean_env: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """停机从 10:00 到 13:10：11 / 12 / 13 点的 `p2.*` 都补上，随后才算 12 点与 13 点的面板。"""
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    settings = Settings()
    back_ms = NOW_MS + 3 * HOUR + 10 * MIN
    with closing(open_repo(settings.db_url)) as store:
        seed_bars(store, (back_ms - T0) // MIN)
    for now_ms in (NOW_MS, back_ms):
        caplog.clear()
        clock = ManualClock(now_ms)
        with caplog.at_level("INFO"):
            code = await asyncio.wait_for(
                cli.serve(settings, forever=False, clock=clock, sources=full_sources(clock)), 60
            )
        assert code == cli.EXIT_OK
    ten = NOW_MS // HOUR * HOUR
    hours = [ten + n * HOUR for n in (1, 2, 3)]
    with closing(open_repo(settings.db_url)) as store:
        series = p2_series(store)
        p4 = P4Store(store._db, "BTC")
        rows = {ts_ms: p4.factor_row(ts_ms) for ts_ms in hours}
    assert [point.ts_ms for point in series["p2.range4h.in_range"]][-3:] == hours
    assert [bool(rows[ts_ms]) for ts_ms in hours] == [False, True, True]  # 面板只算正式格与当前
    said = [record.getMessage() for record in caplog.records]
    assert said.index("structure_feed_filled") < said.index("panel_stored")
    assert "structure_feed_gap" not in said
