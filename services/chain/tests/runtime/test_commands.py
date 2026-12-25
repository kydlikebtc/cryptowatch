"""命令行：参数、退出码、回放、种子、回补、批次回放、校准、冒烟、权重报告、后台维护。"""

from __future__ import annotations

import asyncio
import json
import runpy
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from chain.calc.liq_est import CalibrationResult
from chain.collectors import cex as cex_sources
from chain.collectors import hl as hl_sources
from chain.config import ConfigError
from chain.domain import BudgetMinute, HlProfile, SmokeResult
from chain.runtime import cli, commands, states, tools
from chain.runtime.maintenance import Maintenance
from chain.runtime.replay import REPLAY_BLOCKS, ReplayError, load_fixtures, replay, restamp
from chain.runtime.seed import SeedError, load_seed_file, parse_seed
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.storage import open_store
from chain.testing import (
    NOW_MS,
    FakeBinance,
    FakeBybit,
    FakeMarketReader,
    FakeOkx,
    MemoryChainStore,
    make_address_row,
    make_oi_points,
    synthetic_address,
)
from contract import CEX_VENUES

from .harness import FAST, RULES, FakePublisher, bars, clock_at, make_app, make_sources

FIXTURES = Path(__file__).parents[4] / "tests" / "fixtures" / "contract"
RELAY = "http://relay.test:8081"
A, B = synthetic_address(1), synthetic_address(2)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """干净的环境变量：只有必填的密钥、临时库与假中继。"""
    for name, value in {
        "RELAY_INGEST_SECRET": "unit-test-secret",
        "RELAY_INGEST_URL": RELAY,
        "CHAIN_DB_URL": f"sqlite:///{tmp_path / 'chain.db'}",
        "CHAIN_STATUS_PATH": str(tmp_path / "status.json"),
        "CHAIN_PUBLISH_RETRIES": "0",
        "CHAIN_MARKET_DB_URL": "",
        "CHAIN_RULES_DIR": "",
    }.items():
        monkeypatch.setenv(name, value)
    return tmp_path


def write_rules(tmp_path: Path, **seed: Any) -> Path:
    """覆盖目录：只改种子开关。"""
    raw = json.loads(RULES.universe.model_dump_json())
    raw["seed"] = seed
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "hl_universe_v1.json").write_text(json.dumps(raw), encoding="utf-8")
    return folder


# ---------------------------------------------------------------- 回放
def test_fixtures_shift_to_now_and_stay_valid() -> None:
    now_ms = NOW_MS + 12_345_678
    for envelope in load_fixtures(FIXTURES):
        moved = restamp(envelope, now_ms=now_ms)
        assert moved.generated_ms == now_ms
        # 事后表现块里没有时刻，平移前后内容相同
        timeless = envelope.block == "chain_sentinel_stats"
        assert (moved.content_hash == envelope.content_hash) is timeless
        kept = restamp(envelope, now_ms=now_ms, keep_times=True)
        assert kept.content_hash == envelope.content_hash
        if envelope.block == "panorama":
            for view in moved.payload.views:
                edge = view.start_ms + view.cols * view.col_ms
                assert 0 <= now_ms - edge < 2 * view.col_ms
        if envelope.block == "hl_positions":
            assert moved.payload.as_of_ms <= now_ms
        if envelope.block == "liq_est":
            progress, before = (e.payload.calibration.progress for e in (moved, envelope))
            assert now_ms - progress.last_try_ms == envelope.generated_ms - before.last_try_ms
            spans, old = ([r.end_ms - r.ts_ms for r in e.payload.swept] for e in (moved, envelope))
            assert spans == old, "扫除的首尾要一起平移，否则跨度就变了"


async def test_replay_publishes_every_block_and_can_look_stale() -> None:
    clock, publisher = clock_at(), FakePublisher()
    assert await replay(FIXTURES, publisher, clock, age_s=600)
    assert tuple(publisher.blocks()) == REPLAY_BLOCKS
    assert {e.generated_ms for e in publisher.sent} == {NOW_MS - 600_000}
    publisher.fail = {"liq_est"}
    assert not await replay(FIXTURES, publisher, clock)


def test_missing_or_broken_fixture_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="读不到"):
        load_fixtures(tmp_path)
    (tmp_path / "hl_positions.envelope.json").write_text("{}")
    with pytest.raises(ReplayError, match="不符合契约"):
        load_fixtures(tmp_path)


@respx.mock
def test_replay_command_posts_to_the_relay(env: Path) -> None:
    route = respx.post(url__startswith=f"{RELAY}/ingest/blocks/").mock(httpx.Response(200))
    assert cli.main(["replay", "--fixtures", str(FIXTURES)]) == cli.EXIT_OK
    assert route.call_count == len(REPLAY_BLOCKS) == 7
    route.mock(httpx.Response(422))
    assert cli.main(["replay", "--fixtures", str(FIXTURES)]) == cli.EXIT_FAILED


# ---------------------------------------------------------------- 种子
def test_seed_file_format() -> None:
    text = f"\ufeff# 注释\n\n{A.upper().replace('0X', '0x')},12.5\n{B}\n {A} , -3 \n"
    assert parse_seed(text) == (A, B)


@pytest.mark.parametrize(
    ("line", "reason"),
    [("0x123", "地址不合法"), (f"{A},abc", "不是数字"), (f"{A},inf", "有限"), (f"{A},1,2", "太多")],
)
def test_bad_seed_lines_are_listed(line: str, reason: str) -> None:
    with pytest.raises(SeedError, match=f"第 2 行.*{reason}"):
        parse_seed(f"{B}\n{line}\n")


def test_seed_file_errors(tmp_path: Path) -> None:
    with pytest.raises(SeedError, match="没有地址"):
        parse_seed("# 空的\n")
    with pytest.raises(SeedError, match="读不到"):
        load_seed_file(tmp_path / "没有")
    bad = tmp_path / "gbk.txt"
    bad.write_bytes("# 地址".encode("gbk"))
    with pytest.raises(SeedError, match="UTF-8"):
        load_seed_file(bad)


def test_seed_import_needs_the_rule_switch(env: Path) -> None:
    file = env / "seed.txt"
    file.write_text(A)
    assert cli.main(["seed-import", "--file", str(file)]) == cli.EXIT_CONFIG


def test_seed_import_registers_addresses(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rules = write_rules(env, enabled=True, attribution="数据来源：测试数据集")
    monkeypatch.setenv("CHAIN_RULES_DIR", str(rules))
    file = env / "seed.txt"
    file.write_text(f"{A},5\n{B}\n")
    assert cli.main(["seed-import", "--file", str(file)]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["added"] == 2
    assert cli.main(["seed-import", "--file", str(file)]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["added"] == 0
    store = open_store(f"sqlite:///{env / 'chain.db'}")
    assert {(row.address, row.source) for row in store.addresses()} == {(A, "seed"), (B, "seed")}
    store.close()
    file.write_text("不是地址")
    assert cli.main(["seed-import", "--file", str(file)]) == cli.EXIT_FAILED


# ---------------------------------------------------------------- 回补与冒烟
async def test_backfill_is_repeatable_and_reports_failures() -> None:
    clock, store = clock_at(), MemoryChainStore()
    bybit = FakeBybit(clock)
    first = await tools.backfill([bybit], store, "BTC", clock, asyncio.Event())
    asked = len(bybit.base.calls)
    again = await tools.backfill([bybit], store, "BTC", clock, asyncio.Event())
    assert first.ok
    assert first.body["points"] > 8_000
    assert again.body["points"] == 0
    assert len(bybit.base.calls) == asked
    broken = FakeBinance(clock)
    broken.base.fail.add("fetch_oi_history")
    assert not (await tools.backfill([broken], store, "BTC", clock, asyncio.Event())).ok


def test_backfill_command(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = clock_at()
    monkeypatch.setattr(cex_sources, "build_cex_collectors", lambda *_a: (FakeOkx(clock),))
    out = env / "报告" / "backfill.json"
    assert cli.main(["backfill", "--out", str(out)]) in (cli.EXIT_OK, cli.EXIT_FAILED)
    assert json.loads(out.read_text())["series"]


def test_smoke_command_exit_code_follows_the_checks(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ok = SmokeResult("hl.metaAndAssetCtxs", True, "读到标记价", 120)
    bad = SmokeResult("okx.position_tiers", False, "超时")

    async def hl(*_args: Any) -> tuple[SmokeResult, ...]:
        return (ok,)

    async def cex(*_args: Any) -> tuple[SmokeResult, ...]:
        return (bad,)

    monkeypatch.setattr(hl_sources, "smoke", hl)
    monkeypatch.setattr(cex_sources, "smoke", cex)
    assert cli.main(["smoke"]) == cli.EXIT_FAILED
    assert json.loads(capsys.readouterr().out)["failed"] == ["okx.position_tiers"]
    monkeypatch.setattr(cex_sources, "smoke", hl)
    assert cli.main(["smoke"]) == cli.EXIT_OK


# ---------------------------------------------------------------- 历史报告
def history(hours: int = 48) -> tuple[MemoryChainStore, FakeMarketReader]:
    store = MemoryChainStore()
    for venue in CEX_VENUES:
        values = [80_000.0 + 90 * (i % 11) for i in range(12 * hours + 1)]
        store.upsert_oi(make_oi_points(venue, NOW_MS - hours * HOUR_MS, values))
    return store, FakeMarketReader(clock_at(), bars=bars(NOW_MS, minutes=hours * 60))


def test_cex_replay_reports_each_venue() -> None:
    store, market = history()
    report = tools.replay_cex(
        market, store, CEX_VENUES, "BTC", days=2, now_ms=NOW_MS, rules=RULES, tuning=FAST
    )
    assert report.ok
    assert report.body["venues"]["okx"]["hours_n"] == 48
    json.dumps(report.body, ensure_ascii=False)
    empty = tools.replay_cex(
        FakeMarketReader(clock_at()), MemoryChainStore(), ("okx",), "BTC", days=2, now_ms=NOW_MS,
        rules=RULES, tuning=FAST,
    )  # fmt: skip
    assert not empty.ok


def test_calibration_is_saved_for_the_service() -> None:
    store, market = history()
    report = tools.calibrate_liq_est(
        market, store, CEX_VENUES, "BTC", days=2, now_ms=NOW_MS, rules=RULES, tuning=FAST
    )
    assert report.body["status"] == "uncalibrated"
    assert report.body["reasons"]
    saved = states.load_or_none(store, states.KEY_CALIBRATION, CalibrationResult, None)
    assert saved is not None
    assert saved.as_of_ms == NOW_MS
    json.dumps(report.body, ensure_ascii=False)


def test_calibration_without_market_data_says_why(env: Path) -> None:
    assert cli.main(["liq-calibrate", "--days", "2"]) == cli.EXIT_FAILED
    assert cli.main(["cex-replay", "--days", "2"]) == cli.EXIT_FAILED


def test_budget_report_command(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from common.clock import SystemClock

    store = open_store(f"sqlite:///{env / 'chain.db'}")
    minute = SystemClock().now_ms() // MINUTE_MS * MINUTE_MS - 5 * MINUTE_MS
    store.upsert_budget_minutes([BudgetMinute(minute, 840, 900, {"hot": 840}, 0, 0)])
    store.close()
    assert cli.main(["budget-report", "--hours", "1"]) == cli.EXIT_OK
    body = json.loads(capsys.readouterr().out)
    assert (body["minutes"], body["minutes_missing"], body["peak_60s"]) == (1, 59, 900)


# ---------------------------------------------------------------- 退出码
def test_missing_secret_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)
    assert cli.main(["once"]) == cli.EXIT_CONFIG


def test_unopenable_database_is_a_run_failure(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (env / "占位").write_text("x")
    monkeypatch.setenv("CHAIN_DB_URL", f"sqlite:///{env / '占位' / 'chain.db'}")
    assert cli.main(["budget-report"]) == cli.EXIT_FAILED


def test_unexpected_crash_is_logged_not_raised(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def crash(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("没想到")

    monkeypatch.setattr(commands, "serve", crash)
    assert cli.main(["run"]) == cli.EXIT_FAILED


@pytest.mark.parametrize(
    "argv", [["replay", "--fixtures", "x", "--age-s", "-1"], ["cex-replay", "--days", "0"],
             ["budget-report", "--hours", "0"], ["不存在"], []],
)  # fmt: skip
def test_bad_arguments_exit_with_usage(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(argv)
    assert info.value.code == 2


# ---------------------------------------------------------------- 后台维护
async def test_prune_covers_every_table_by_its_own_retention() -> None:
    clock, store = clock_at(), MemoryChainStore()
    old = NOW_MS - 400 * DAY_MS
    store.upsert_oi(make_oi_points("okx", old, [1.0]))
    store.upsert_oi(make_oi_points("okx", NOW_MS - DAY_MS, [1.0]))
    store.upsert_budget_minutes([BudgetMinute(old, 1, 1, {}, 0, 0)])
    removed = await Maintenance(store, RULES, None, clock, 220).prune()
    assert removed["cex"] == 1
    assert removed["hl_budget_minutes"] == 1
    assert len(store.oi_points("okx", "BTC", "5m", 0, 2**60)) == 1


async def test_profile_queue_is_filled_from_the_registry() -> None:
    clock, store = clock_at(), MemoryChainStore()
    app = make_app(clock, store, FakePublisher(), sources=make_sources(clock))
    assert app.service.parts.hl is not None
    store.upsert_addresses([make_address_row(1), make_address_row(2, tier="cold")])
    assert await app.maintenance.queue_profiles() == 1
    assert await Maintenance(store, RULES, None, clock, 220).queue_profiles() == 0


async def test_profile_queue_log_tells_how_old_the_tags_are(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def logged() -> dict[str, Any]:
        found = [r for r in caplog.records if r.getMessage() == "hl_profile_queue_replaced"]
        return dict(vars(found[-1])["ctx"])

    caplog.set_level("INFO")
    clock, store = clock_at(), MemoryChainStore()
    app = make_app(clock, store, FakePublisher(), sources=make_sources(clock))
    rows = [
        make_address_row(1, tier="tail", tag="smart"),
        make_address_row(2, tier="tail", tag="weak"),
        make_address_row(3, tier="hot"),
        make_address_row(4, tier="hot"),
        make_address_row(5, tier="cold"),
    ]
    store.upsert_addresses(rows)
    await app.maintenance.queue_profiles()
    assert logged() == {"addresses": 4, "tagged_due": 0, "oldest_h": None}, "都没做过画像"
    ages = {1: 30.0, 2: 3.0, 3: 42.6, 5: 900.0}  # 小时；5 号不是候选，多旧都不算
    version = RULES.profiles.rule_version
    store.upsert_profiles([
        HlProfile(synthetic_address(i), 30, NOW_MS - round(h * HOUR_MS), 0, None, 0.0, 0.0, 0,
                  None, 0, None, version, NOW_MS)
        for i, h in ages.items()
    ])  # fmt: skip
    await app.maintenance.queue_profiles()
    assert logged() == {"addresses": 3, "tagged_due": 1, "oldest_h": 42.6}


def test_seed_switch_message_is_actionable() -> None:
    clock = clock_at()
    sources = make_sources(clock)
    assert sources.hl is not None
    with pytest.raises(ConfigError, match=r"seed\.enabled"):
        asyncio.run(
            tools.import_seeds(
                Path("x"),
                symbol="BTC",
                sources=sources.hl,
                sink=commands._IdleSink(),
                store=MemoryChainStore(),
                rules=RULES,
                clock=clock,
            )
        )


def test_module_entry_exits_with_the_command_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)
    monkeypatch.setattr(sys, "argv", ["chain", "once"])
    with pytest.raises(SystemExit) as info:
        runpy.run_module("chain", run_name="__main__")
    assert info.value.code == cli.EXIT_CONFIG
