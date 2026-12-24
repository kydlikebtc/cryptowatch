"""运行时测试的共享夹具：内存库、假采集器、被替换的计算器、被拦截的中继。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from contract import (
    DataHealth,
    DerivativesBlock,
    LadderBlock,
    MacroBlock,
    MarketBlock,
    OptionsBlock,
    StructureBlock,
    samples,
)
from market.config import Settings
from market.rules import MarketRules, load_rules
from market.rules.p2 import load_sentinel_rules, load_structure_rules
from market.rules.structure_model import StructureRules
from market.runtime import compute
from market.runtime.cycle import Service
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

from .p2_fakes import MIN, T0, FakeCalcs, seed_bars

NOW_MS = 1_797_674_430_000  # 2026-12-17 某个整分钟过 30 秒
RELAY = "http://relay.test"
SECRET = "unit-test-secret"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW_MS)


@pytest.fixture
def repo() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


@pytest.fixture(scope="session")
def rules() -> MarketRules:
    return load_rules()


@pytest.fixture(scope="session")
def structure_rules() -> StructureRules:
    return load_structure_rules()


@pytest.fixture(scope="session")
def sentinel_cfg() -> EngineCfg:
    return load_sentinel_rules()


@pytest.fixture
def fake(structure_rules: StructureRules) -> FakeCalcs:
    """一组假计算器与假哨兵引擎（P2 运行时的测试只验证编排）。"""
    return FakeCalcs(structure_rules)


@dataclass
class Venues:
    """一整套假采集器（可单独拿出来改 `fail` / `hang`）。"""

    binance: FakeFullVenue
    coinm: FakeOiVenue
    bybit: FakePerpVenue
    okx: FakePerpVenue
    coinbase: FakeSpotVenue
    hl: FakeHl
    deribit: FakeOptions
    defillama: FakeMacro

    def sources(self) -> Sources:
        return Sources(
            rest=(self.binance, self.coinm, self.bybit, self.okx, self.coinbase),
            hl=self.hl,
            options=self.deribit,
            macro=self.defillama,
        )


@pytest.fixture
def venues(clock: ManualClock) -> Venues:
    return Venues(
        binance=FakeFullVenue("binance", clock),
        coinm=FakeOiVenue("binance_coinm", clock),
        bybit=FakePerpVenue("bybit", clock),
        okx=FakePerpVenue("okx", clock),
        coinbase=FakeSpotVenue("coinbase", clock),
        hl=FakeHl("hyperliquid", clock),
        deribit=FakeOptions("deribit", clock),
        defillama=FakeMacro("defillama", clock),  # type: ignore[arg-type]
    )


@dataclass
class CalcSpy:
    """替换掉的计算器：记录收到的输入，返回契约样例；`broken` 里的块会抛异常。"""

    seen: dict[str, Any] = field(default_factory=dict)
    broken: set[str] = field(default_factory=set)
    order: list[str] = field(default_factory=list)

    def _enter(self, name: str, value: Any) -> None:
        self.order.append(name)
        self.seen[name] = value
        if name in self.broken:
            raise RuntimeError(f"{name} 计算器坏了")

    def market(self, inputs: Any, rules: Any) -> MarketBlock:
        self._enter("market", inputs)
        health = tuple(
            DataHealth(source=h.source, ok=h.ok, last_ok_ms=h.last_ok_ms,
                       latency_ms=h.latency_ms, error=h.error)
            for h in inputs.health
        )  # fmt: skip
        return samples.build_market_block().model_copy(update={"data_health": health})

    def structure(self, inputs: Any, now_ms: int, rules: Any) -> StructureBlock:
        self._enter("structure", inputs)
        return samples.build_structure_block()

    def options(self, chain: Any, dvol: Any, now_ms: int, rules: Any, version: str) -> OptionsBlock:
        self._enter("options", (chain, dvol))
        return samples.build_options_block()

    def ladder(
        self, price: Any, structure: Any, options: Any, deriv: Any, rules: Any, version: str
    ) -> LadderBlock:
        self._enter("ladder", (price, structure, options, deriv))
        return samples.build_ladder_block()

    def macro(self, inputs: Any, rules: Any) -> MacroBlock:
        self._enter("macro", inputs)
        return samples.build_macro_block()

    def part(self, name: str) -> Callable[..., Any]:
        sample: DerivativesBlock = samples.build_derivatives_block()

        def build(inputs: Any, *args: Any, **kwargs: Any) -> Any:
            self._enter(name, inputs)
            return getattr(sample, {"funding_rows": "funding", "oi_rows": "oi",
                                    "spot_rows": "spot", "basis_info": "basis",
                                    "flow_windows": "flow_windows"}[name])  # fmt: skip

        return build


@pytest.fixture
def calcs(monkeypatch: pytest.MonkeyPatch) -> CalcSpy:
    """把 `market.runtime.compute` 里引用的计算器换成记录输入、返回样例的替身。"""
    spy = CalcSpy()
    monkeypatch.setattr(compute, "build_market_block", spy.market)
    monkeypatch.setattr(compute, "build_structure_block", spy.structure)
    monkeypatch.setattr(compute, "build_options_block", spy.options)
    monkeypatch.setattr(compute, "build_ladder_block", spy.ladder)
    monkeypatch.setattr(compute, "build_macro_block", spy.macro)
    for name in ("funding_rows", "oi_rows", "spot_rows", "basis_info", "flow_windows"):
        monkeypatch.setattr(compute, name, spy.part(name))
    return spy


@dataclass
class Relay:
    """被拦截的中继：记录收到的块与价格；`status` 可改成失败。"""

    router: respx.MockRouter
    status: int = 200
    blocks: list[dict[str, Any]] = field(default_factory=list)
    prices: list[dict[str, Any]] = field(default_factory=list)
    headers: list[httpx.Headers] = field(default_factory=list)
    arrived: asyncio.Event = field(default_factory=asyncio.Event)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.headers.append(request.headers)
        self.arrived.set()
        if self.status == 200:
            (self.prices if request.url.path.endswith("/price") else self.blocks).append(body)
        return httpx.Response(self.status, json={"ok": self.status == 200})

    async def until(self, ready: Callable[[], bool]) -> None:
        """等到中继收到的内容满足条件（每来一个请求检查一次）。"""
        while not ready():
            self.arrived.clear()
            await self.arrived.wait()

    def names(self) -> list[str]:
        return [block["block"] for block in self.blocks]

    def last(self, name: str) -> dict[str, Any]:
        found: dict[str, Any] = next(b for b in reversed(self.blocks) if b["block"] == name)
        return found


@pytest.fixture
def relay() -> Iterator[Relay]:
    with respx.mock(base_url=RELAY, assert_all_called=False) as router:
        hub = Relay(router)
        router.post(path__startswith="/ingest/").mock(side_effect=hub._handle)
        yield hub


@pytest.fixture
async def publisher(relay: Relay, clock: ManualClock) -> AsyncIterator[Publisher]:
    async def no_sleep(_seconds: float) -> None:
        return None

    async with httpx.AsyncClient() as client:
        cfg = PublishConfig(base_url=RELAY, secret=SECRET, retries=0, backoff_s=0)
        yield Publisher(client, cfg, clock, sleep=no_sleep)


@pytest.fixture
def sample_names() -> tuple[str, ...]:
    return samples.TERMINAL_BLOCKS


# ---------------------------------------------------------------- P2 接进主循环
P2_MAIN_S = 20
P2_SEEDED_MIN = (NOW_MS - T0) // MIN  # 库里的历史正好到「现在」这一分钟之前
P2_TUNING = Tuning(catchup_max_min=30)


@pytest.fixture
def ladder(calcs: CalcSpy, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """能接 P2 输入的梯度图替身；记下每次拿到的 extras。"""
    seen: list[Any] = []

    def build(price: Any, structure: Any, options: Any, deriv: Any, rules: Any, version: str,
              extras: Any = None) -> Any:  # fmt: skip
        seen.append(extras)
        return samples.build_ladder_block()

    monkeypatch.setattr(compute, "build_ladder_block", build)
    return seen


@pytest.fixture
def file_repo(tmp_path: Path) -> Iterator[MarketRepo]:
    """文件库：重建线程与计算线程各用各的连接（内存库只有一条连接，不适合真并发）。"""
    store = open_repo(f"sqlite:///{tmp_path / 'p2.db'}")
    yield store
    store.close()


@pytest.fixture
def make(
    clean_env: pytest.MonkeyPatch, tmp_path: Path, rules: MarketRules, venues: Venues,
    clock: ManualClock, publisher: Publisher, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, ladder: list[Any],
) -> Callable[..., Service]:  # fmt: skip
    """装配一个接了 P2 的 `Service`（主周期 20 秒；计算器与哨兵引擎用传进来的替身）。"""
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_INTERVAL_S", str(P2_MAIN_S))
    clean_env.setenv("MARKET_STATUS_PATH", str(tmp_path / "market.status.json"))
    settings = Settings()

    def build(
        repo: MarketRepo, fake: FakeCalcs, *, submit: Any = None, wait: bool = True,
        tuning: Tuning = P2_TUNING, seed: bool = True,
    ) -> Service:  # fmt: skip
        if seed:
            seed_bars(repo, P2_SEEDED_MIN)
        service = build_service(
            settings, rules, venues.sources(), repo, publisher, clock, tuning,
            p2_rules=P2Rules(structure_rules, sentinel_cfg), submit=submit, calcs=fake.calcs(),
        )  # fmt: skip
        service.p2_wait = wait
        return service

    return build
