"""装配：什么时候不接 P4；某一部分建不起来只停用它自己；没有任务到期的一轮什么都不改。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from contract import samples
from market.config import Settings
from market.domain import BarHtf, HtfInterval, MarketKind
from market.p4 import wiring
from market.p4.api import CycleCtx, P4Job, SourceDeps
from market.p4.macro import build as macro_build
from market.p4.storage import P4Store, open_p4_store
from market.p4.wiring import JOB_FACTORIES, P4Inputs, build_p4_runtime, connect_p4
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime.testing import ManualClock
from market.storage.repo import MarketRepo

from .chain_rig import hourly, write_chain_db
from .helpers import HOUR, MIN, T0, FakeJob, FakeSource

NAMES = ["panel", "scorer", "suspect", "outcomes", "macro"]


class Klines:
    """能给高周期 K 线的采集器（运行时里是币安那一个）。"""

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        raise AssertionError("装配时不该取数")


@pytest.fixture
def inputs(
    clean_env: pytest.MonkeyPatch, repo: MarketRepo, market_rules: MarketRules,
    structure_rules: StructureRules,
) -> P4Inputs:  # fmt: skip
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("RELAY_INGEST_URL", "http://relay.test")
    return P4Inputs(Settings(), market_rules, structure_rules, repo, ManualClock(T0), rest=None)


def with_settings(inputs: P4Inputs, **changes: object) -> P4Inputs:
    return replace(inputs, settings=inputs.settings.model_copy(update=changes))


def raiser(*_: object) -> Any:
    raise RuntimeError("建不起来")


# ---------------------------------------------------------------- 不接 P4 的几种情况
def test_switched_off_means_nothing_is_built_and_no_table_is_created(inputs: P4Inputs) -> None:
    assert build_p4_runtime(with_settings(inputs, p4_enabled=False)) is None
    with pytest.raises(Exception, match="p4_kv"):
        P4Store(inputs.store._db, "BTC").kv_get("x")


def test_without_p2_there_is_no_p4(inputs: P4Inputs) -> None:
    assert build_p4_runtime(replace(inputs, structure=None)) is None


def test_a_bad_rules_directory_disables_p4_instead_of_raising(
    inputs: P4Inputs, tmp_path: Path
) -> None:
    assert build_p4_runtime(with_settings(inputs, p4_rules_dir=tmp_path)) is None


async def test_a_link_is_always_returned(inputs: P4Inputs) -> None:
    link = connect_p4(with_settings(inputs, p4_enabled=False))
    assert await link.augment(T0, {}, None) == {}


# ---------------------------------------------------------------- 逐层收窄
def test_idle_jobs_change_nothing(inputs: P4Inputs, monkeypatch: pytest.MonkeyPatch) -> None:
    idle = tuple((n, lambda settings, store, n=n: FakeJob(n, is_due=False)) for n in NAMES)
    monkeypatch.setattr(wiring, "JOB_FACTORIES", idle)
    runtime = build_p4_runtime(inputs)
    assert runtime is not None
    out = runtime.on_cycle(CycleCtx(T0 + MIN, {"range": samples.build_range_block()}))
    assert (dict(out.patched), dict(out.extra), out.failed) == ({}, {}, ())
    assert runtime.health() == ()  # rest=None：一个采集源都不建


def test_jobs_are_registered_in_the_fixed_order(inputs: P4Inputs) -> None:
    assert [name for name, _ in JOB_FACTORIES] == NAMES
    jobs = wiring._jobs(inputs.settings, open_p4_store(inputs.store, "BTC", T0))
    assert [job.name for job in jobs] == NAMES
    assert all(isinstance(job, P4Job) for job in jobs)


def test_one_job_that_cannot_be_built_is_left_out(
    inputs: P4Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    patched = tuple((n, raiser if n == "scorer" else make) for n, make in JOB_FACTORIES)
    monkeypatch.setattr(wiring, "JOB_FACTORIES", patched)
    jobs = wiring._jobs(inputs.settings, open_p4_store(inputs.store, "BTC", T0))
    assert [job.name for job in jobs] == [name for name in NAMES if name != "scorer"]
    assert build_p4_runtime(inputs) is not None


async def test_real_collectors_bring_the_p4_sources(
    inputs: P4Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[SourceDeps] = []

    def macro_sources(deps: SourceDeps) -> tuple[FakeSource, ...]:
        seen.append(deps)
        return (FakeSource("qqq"),)

    monkeypatch.setattr(macro_build, "build_sources", macro_sources)
    primary = Klines()
    link = connect_p4(replace(inputs, rest=(object(), primary)))
    names = [item.source for item in link.health()]
    await link.aclose()
    assert {"binance.lsratio", "bybit.lsratio", "qqq"} <= set(names)
    assert seen[0].binance is primary
    assert seen[0].market is inputs.store


async def test_broken_source_factories_only_lose_their_own_group(
    inputs: P4Inputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(macro_build, "build_sources", raiser)
    link = connect_p4(replace(inputs, rest=()))
    names = {item.source for item in link.health()}
    await link.aclose()
    assert names == {"binance.lsratio", "bybit.lsratio"}


def test_every_disabled_part_leaves_an_error_in_the_log(
    inputs: P4Inputs, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(wiring, "open_p4_store", raiser)
    with caplog.at_level("ERROR", logger="market.p4.wiring"):
        assert build_p4_runtime(inputs) is None
    assert "p4_part_disabled" in caplog.text
    assert "RuntimeError" in caplog.text


# ---------------------------------------------------------------- 链上库只读接入
def test_the_chain_database_is_only_read_when_it_is_configured(
    inputs: P4Inputs, tmp_path: Path
) -> None:
    path = write_chain_db(tmp_path / "chain.db", hourly([T0 - HOUR]))
    plain = build_p4_runtime(inputs)
    linked = build_p4_runtime(with_settings(inputs, chain_db_url=f"sqlite:///{path}"))
    assert plain is not None
    assert linked is not None
    metric = "hl.magnet_bias"
    assert plain._make_deps(T0).reader.points(metric, 0, T0) == ()
    (point,) = linked._make_deps(T0).reader.points(metric, 0, T0)
    assert (point.ts_ms, point.value) == (T0 - HOUR, 0.25)


@pytest.mark.parametrize("url", ["sqlite:////nowhere/chain.db", "postgresql://db/chain", "乱写的"])
def test_a_wrong_chain_database_url_does_not_stop_p4(url: str, inputs: P4Inputs) -> None:
    runtime = build_p4_runtime(with_settings(inputs, chain_db_url=url))
    assert runtime is not None
    assert runtime._make_deps(T0).reader.points("hl.magnet_bias", 0, T0) == ()
