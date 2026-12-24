"""打分输入留存：间隔、完整性、失败不影响扫描、与线上逐值相同。"""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import respx

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze import wiring
from squeeze.app import App, ArchiveConfig, run_cycle
from squeeze.attribution import BackfillConfig
from squeeze.candidate import score_facts
from squeeze.config import Settings
from squeeze.inputs import decode_inputs, encode_inputs, inputs_due
from squeeze.publisher import PublishConfig, Publisher
from squeeze.scan import run_scan
from squeeze.storage import (
    RoundPrices,
    ScoreInputs,
    SqueezeRepo,
    StorageError,
    create_db_engine,
)
from squeeze.storage.archive import pack
from squeeze.testing import make_scenario

NOW = 1_800_000_000_000
ROUND_MS = 600_000
HOUR_S = 3600
DAY_MS = 86_400_000
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'i.db'}"))
    yield repo
    repo.close()


@pytest.mark.parametrize(
    ("ago_ms", "interval_s", "due"),
    [
        (None, HOUR_S, True),
        (HOUR_S * 1000, HOUR_S, True),
        (HOUR_S * 1000 - 30_000, HOUR_S, True),  # 轮次漂了半分钟也算满
        (HOUR_S * 1000 - 30_001, HOUR_S, False),
        (0, HOUR_S, False),
        (-DAY_MS, HOUR_S, True),  # 时钟往回调过：不能停到追上为止
        (None, 0, False),
        (DAY_MS, 0, False),
    ],
)
def test_when_inputs_are_kept(ago_ms: int | None, interval_s: int, due: bool) -> None:
    last = None if ago_ms is None else NOW - ago_ms
    assert inputs_due(last, NOW, interval_s) is due


async def _rounds(repo: SqueezeRepo, rules: SqueezeRules, count: int, interval_s: int) -> None:
    for i in range(count):
        at_ms = NOW + i * ROUND_MS
        await run_scan(
            list(make_scenario(at_ms)),
            repo,
            rules,
            FixedClock(at_ms),
            CFG,
            inputs_interval_s=interval_s,
        )


async def test_every_scored_contract_is_kept_once_an_hour(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    await _rounds(repo, rules, 8, HOUR_S)
    kept = list(repo.archive.inputs_since(0))
    assert [(s.exchange, (s.at_ms - NOW) // ROUND_MS) for s in kept] == [
        ("binance", 0),
        ("okx", 0),
        ("binance", 6),
        ("okx", 6),
    ]
    first = decode_inputs(kept[0])
    # MID 没上榜（分数不够、也没有阶段），照样留下
    assert {r.facts.sym for r in first} == {"HOT", "PUMP", "MID"}
    assert "MID" not in {c.sym for c in repo.load_candidates()}
    assert kept[0].rule_version == rules.rule_version
    for minute in range(8):  # 价格每轮都有，含没入围的
        prices = repo.archive.prices_near("binance", NOW + minute * ROUND_MS, 0)
        assert prices is not None
        assert "DULLUSDT" in prices.prices
        assert prices.scanned == ("HOTUSDT", "MIDUSDT", "PUMPUSDT")


async def test_switched_off_keeps_prices_only(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    await _rounds(repo, rules, 2, 0)
    assert repo.archive.inputs_times(0) == ()
    assert repo.archive.prices_near("okx", NOW, 0) is not None


async def test_restart_and_repeat_do_not_duplicate(
    repo: SqueezeRepo, rules: SqueezeRules, tmp_path: Path
) -> None:
    await _rounds(repo, rules, 1, HOUR_S)
    again = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'i.db'}"))
    await _rounds(again, rules, 2, HOUR_S)  # 重启后重复同一轮，再加十分钟后的一轮
    again.close()
    assert repo.archive.inputs_times(0) == (NOW,)


async def test_rescoring_gives_exactly_the_online_result(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    await _rounds(repo, rules, 1, HOUR_S)
    online = {(c.exchange, c.inst_id): c for c in repo.load_candidates()}
    seen = 0
    for stored in repo.archive.inputs_since(0):
        for row in decode_inputs(stored):
            again = score_facts(row.facts, rules, updated_ms=stored.at_ms)
            assert (again.squeeze_score, again.stage_code) == (row.score, row.stage)
            listed = online.get((again.exchange, again.inst_id))
            if listed is not None:
                seen += 1
                merged = {"is_dual", "cross_tag", "cross_prio", "peer_score", "peer_stage"}
                skip = merged | {"stage_entered_ms"}
                assert again.model_dump(exclude=skip) == listed.model_dump(exclude=skip)
    assert seen == len(online) == 3


async def test_storage_trouble_does_not_break_the_round(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with closing(sqlite3.connect(tmp_path / "i.db")) as raw:
        raw.execute("DROP TABLE round_prices")
    result = await run_scan(
        list(make_scenario(NOW)), repo, rules, FixedClock(NOW), CFG, inputs_interval_s=HOUR_S
    )
    assert len(result.squeeze.candidates) == 3
    failed = [r for r in caplog.records if r.getMessage() == "round_not_kept"]
    assert [vars(r)["ctx"]["exchange"] for r in failed] == ["binance", "okx"]


async def test_mismatched_rows_are_refused(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    await _rounds(repo, rules, 1, HOUR_S)
    with pytest.raises(ValueError, match="对不上"):
        encode_inputs([], repo.load_candidates())


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ({"format": 2}, "认不出"),
        ({"format": 1}, "缺字段"),
        ({"format": 1, "facts": {"sym": ["A"]}, "score": [1], "stage": ["WATCH"]}, "缺字段"),
    ],
)
def test_unknown_content_is_refused(content: dict[str, object], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        decode_inputs(ScoreInputs("binance", NOW, "v0.3", 1, pack(content)))


# ---------------------------------------------------------------- 接线与清理


def _app(repo: SqueezeRepo, rules: SqueezeRules, client: httpx.AsyncClient) -> App:
    clock = FixedClock(NOW)
    cfg = PublishConfig("http://relay.test", "inputs-test-secret", retries=0, backoff_s=0.0)
    return App(
        collectors=make_scenario(NOW),
        repo=repo,
        rules=rules,
        clock=clock,
        publisher=Publisher(client, cfg, clock),
        cadence_s=600,
        backfill=CFG,
        archive=ArchiveConfig(
            inputs_interval_s=HOUR_S, inputs_keep_ms=180 * DAY_MS, prices_keep_ms=10 * DAY_MS
        ),
    )


async def test_expired_inputs_are_cleaned_up_each_cycle(
    repo: SqueezeRepo, rules: SqueezeRules, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith="http://relay.test").mock(return_value=httpx.Response(204))
    for days in (181, 179):
        repo.archive.save_inputs(ScoreInputs("binance", NOW - days * DAY_MS, "v0.3", 1, b"x"))
    for days in (179, 11, 9):
        prices = RoundPrices("binance", NOW - days * DAY_MS, {"AUSDT": 1.0}, ())
        repo.archive.save_prices(prices)
    async with httpx.AsyncClient() as client:
        report = await run_cycle(_app(repo, rules, client))
    assert report.published is True
    assert repo.archive.inputs_times(0) == (NOW - 179 * DAY_MS, NOW)
    # 价格 10 天后只留与打分输入同刻的：第 11 天的没有配对，清掉
    left = [d for d in (179, 11, 9) if repo.archive.prices_near("binance", NOW - d * DAY_MS, 0)]
    assert left == [179, 9]


async def test_failed_cleanup_does_not_fail_the_cycle(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    respx_mock.post(url__startswith="http://relay.test").mock(return_value=httpx.Response(204))

    def boom(**_kwargs: int) -> object:
        raise StorageError("磁盘满了")

    monkeypatch.setattr(repo.archive, "prune", boom)
    async with httpx.AsyncClient() as client:
        report = await run_cycle(_app(repo, rules, client))
    assert report.published is True
    assert "archive_prune_skipped" in {r.getMessage() for r in caplog.records}


def test_archive_settings_come_from_the_environment(
    rules: SqueezeRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RELAY_INGEST_SECRET", "wiring-test-secret")
    got = wiring.archive_config(Settings(), rules.signals)
    assert (got.inputs_interval_s, got.inputs_keep_ms) == (HOUR_S, 180 * DAY_MS)
    # 最长窗口 72 小时，过期后还会再试到放弃期限之后：这段时间里每一轮的价格都要在
    assert got.prices_keep_ms == (72 + 2 * 72 + 24) * HOUR_S * 1000
    monkeypatch.setenv("SQUEEZE_INPUTS_INTERVAL_S", "0")
    monkeypatch.setenv("SQUEEZE_INPUTS_DAYS", "30")
    got = wiring.archive_config(Settings(), rules.signals)
    assert (got.inputs_interval_s, got.inputs_keep_ms) == (0, 30 * DAY_MS)


async def test_facts_survive_storage_bit_for_bit(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """字段一个不少，类型也不变（整数还是整数、空还是空）。"""
    await _rounds(repo, rules, 1, HOUR_S)
    (stored, _) = repo.archive.inputs_since(0)
    rows = decode_inputs(stored)
    candidates = [score_facts(r.facts, rules, updated_ms=NOW) for r in rows]
    assert encode_inputs([r.facts for r in rows], candidates) == stored.payload
    pump = next(r.facts for r in rows if r.facts.sym == "PUMP")
    assert dataclasses.asdict(pump)["oi_m"] is None
