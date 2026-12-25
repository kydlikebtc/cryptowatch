"""历史回放的三类输入：基差、强平、期权痛点。能触发、可重复、不读未来、缺了如实列出来。"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from market.calc.basis import basis_info
from market.config import Settings
from market.domain import PriceSnap
from market.domain_p2 import ExpiryStat, LiqBucket
from market.rules import MarketRules
from market.rules.structure_model import StructureRules
from market.runtime import cli, cli_p2
from market.runtime.barcache import BarCache
from market.runtime.history_replay import ReplayWindow, run_history_replay
from market.runtime.inputs import Reader
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.history_extras import ExtrasParams, HistoryExtras
from market.runtime.p2.rule_windows import expiry_reference, liq_start_ms
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo, open_repo

from . import history_world as world
from .conftest import RELAY, SECRET
from .history_world import BASIS_AT, END, LIQ_AT, NEW_RULES, PAIN_AT, PRICE_GAP, Parts
from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs

STEP = 15 * MIN
Rows = list[dict[str, Any]]
Run = tuple[bytes, Rows, dict[str, Any]]


def run(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, params: ExtrasParams | None,
    *, from_ms: int = T0,
) -> Run:  # fmt: skip
    """（原文, 除汇总外的各行, 汇总）。"""
    out = io.StringIO()
    summary = run_history_replay(
        repo, world.calcs(FakeCalcs(rules)), rules, cfg, "BTC",
        ReplayWindow(from_ms, END, 15), Tuning(), out, extras=params,
    )  # fmt: skip
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    return out.getvalue().encode(), rows[:-1], summary


def events(rows: Rows, rule_id: str) -> list[int]:
    return [r["ts_ms"] for r in rows if r["type"] == "event" and r["event"]["rule_id"] == rule_id]


@pytest.fixture(scope="module")
def full_repo() -> Iterator[MarketRepo]:
    store = world.seed(open_repo("sqlite://"))
    yield store
    store.close()


@pytest.fixture(scope="module")
def params(rules: MarketRules) -> ExtrasParams:
    return world.params(rules)


@pytest.fixture(scope="module")
def full_run(
    full_repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    params: ExtrasParams,
) -> Run:  # fmt: skip
    return run(full_repo, structure_rules, sentinel_cfg, params)


@pytest.fixture
def extras(full_repo: MarketRepo, sentinel_cfg: EngineCfg, params: ExtrasParams) -> HistoryExtras:
    return HistoryExtras(full_repo, "BTC", sentinel_cfg, params, END)


# ---------------------------------------------------------------- 能触发
def test_all_three_kinds_of_rules_fire_where_there_is_data(full_run: Run) -> None:
    _, rows, summary = full_run
    assert events(rows, "basis_extreme") == [BASIS_AT]
    assert events(rows, "maxpain_shift") == [PAIN_AT]
    assert events(rows, "liq_burst") == [LIQ_AT]
    assert summary["events"]["by_rule"] == dict.fromkeys(NEW_RULES, 1)
    assert summary["starved_rules"] == {}


def test_the_stretch_without_data_is_listed(full_run: Run) -> None:
    """价格快照断了六小时：只有基差那条规则在这一段跳过，区间写明白；头一刻还没有强平桶。"""
    _, _, summary = full_run
    assert summary["skipped_rules"] == ["data_health"]
    assert summary["partly_skipped_rules"] == ["basis_extreme", "liq_burst"]
    first = PRICE_GAP[0] + STEP  # 断开那一刻，三分钟内的最后一个快照还算数
    assert summary["skipped_ranges"] == {
        "basis_extreme": [[first, PRICE_GAP[1] - STEP]], "liq_burst": [[T0, T0]],
    }  # fmt: skip


# ---------------------------------------------------------------- 可重复、不读未来
def test_two_runs_are_byte_identical(
    full_run: Run, full_repo: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, params: ExtrasParams,
) -> None:  # fmt: skip
    assert run(full_repo, structure_rules, sentinel_cfg, params)[0] == full_run[0]


@pytest.mark.parametrize("cut_ms", [BASIS_AT + 7 * MIN, LIQ_AT])
def test_a_database_cut_off_at_t_replays_to_a_prefix(
    full_run: Run, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    params: ExtrasParams, cut_ms: int,
) -> None:  # fmt: skip
    store = world.seed(open_repo("sqlite://"), cut_ms)
    try:
        _, rows, _ = run(store, structure_rules, sentinel_cfg, params)
    finally:
        store.close()
    assert rows == [row for row in full_run[1] if row["ts_ms"] <= cut_ms]
    assert any(row["type"] == "event" for row in rows)


def test_rows_written_after_t_never_change_what_was_seen_at_t(
    sentinel_cfg: EngineCfg, params: ExtrasParams
) -> None:
    """`t` 之后哪怕一毫秒的快照、还没走完的那一分钟，都不许进来。"""
    store = world.seed(open_repo("sqlite://"), BASIS_AT)
    try:
        before = HistoryExtras(store, "BTC", sentinel_cfg, params, END).at(BASIS_AT)
        store.insert_prices([PriceSnap("binance", "BTC", BASIS_AT + 1, 9e4, 9e4, 9e4, 8e4)])
        store.upsert_liq_buckets([LiqBucket("bybit", "BTC", BASIS_AT, 9e9, 0.0, 9, True, False)])
        store.insert_expiry_stats([ExpiryStat("BTC", BASIS_AT + 1, "2026-12-25", 1.0, 1.0)])
        assert HistoryExtras(store, "BTC", sentinel_cfg, params, END).at(BASIS_AT) == before
    finally:
        store.close()
    assert before.kinds == {"basis", "liq", "options"}
    assert max(b.open_ms for b in before.liq) == BASIS_AT - MIN


def test_a_minute_still_running_is_not_a_close(
    sentinel_cfg: EngineCfg, params: ExtrasParams
) -> None:
    """时刻落在一分钟中间：那一分钟的收盘价当时还没有。"""
    store = world.seed(open_repo("sqlite://"), BASIS_AT + 10 * MIN)
    try:
        t_ms = BASIS_AT + 5 * MIN + 30_000
        seen = HistoryExtras(store, "BTC", sentinel_cfg, params, END).at(t_ms).derivatives
    finally:
        store.close()
    assert seen is not None
    *_, last, now = seen.basis.series_24h
    assert (last.ts_ms, now.ts_ms) == (BASIS_AT, t_ms)


def test_starting_later_does_not_change_the_events(
    full_run: Run, full_repo: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, params: ExtrasParams,
) -> None:  # fmt: skip
    """预热段也给同样的输入：起点挪后，剩下的输出一行不差。"""
    from_ms = PAIN_AT - HOUR
    _, rows, summary = run(full_repo, structure_rules, sentinel_cfg, params, from_ms=from_ms)
    assert rows == [row for row in full_run[1] if row["ts_ms"] >= from_ms]
    assert summary["skipped_ranges"].keys() == {"basis_extreme"}


# ---------------------------------------------------------------- 与线上同一口径
@pytest.mark.parametrize("t_ms", [T0 + HOUR, BASIS_AT, BASIS_AT + 3 * HOUR, END])
def test_the_basis_equals_what_the_live_block_would_have_shown(
    full_repo: MarketRepo, rules: MarketRules, extras: HistoryExtras, t_ms: int
) -> None:
    reader = Reader(
        store=full_repo, rules=rules, symbol="BTC", now_ms=t_ms, bars=BarCache(full_repo),
        fresh_ms=3 * MIN, htf_atr_factor=5, book_prev_gap_ms=MIN, pair_skew_ms=MIN,
    )  # fmt: skip
    block = extras.at(t_ms).derivatives
    assert block is not None
    assert block.basis.z30 is not None
    assert block.basis == basis_info(reader.basis(), t_ms, rules.basis)


def test_liquidations_and_the_reference_use_the_live_windows(
    full_repo: MarketRepo, extras: HistoryExtras, sentinel_cfg: EngineCfg
) -> None:
    for t_ms in range(PAIN_AT, PAIN_AT + 4 * HOUR, STEP):  # 连着走：第二步起只读新增的那一截
        seen = extras.at(t_ms)
        start_ms = liq_start_ms(sentinel_cfg, t_ms)
        assert start_ms is not None
        assert seen.liq == full_repo.liq_buckets("BTC", start_ms, t_ms)
        assert seen.expiry_stats_prev == expiry_reference(full_repo, "BTC", sentinel_cfg, t_ms)
        assert {s.ts_ms for s in seen.expiry_stats_prev} == {t_ms - DAY}


def test_the_options_block_only_claims_what_was_recorded(extras: HistoryExtras) -> None:
    block = extras.at(PAIN_AT).options
    assert block is not None
    assert [(e.expiry, e.max_pain, e.oi_btc, e.oi_share) for e in block.expiries] == [
        ("2026-12-25", 99_000.0, 1_000.0, 0.25), ("2027-01-29", 96_000.0, 3_000.0, 0.75),
    ]  # fmt: skip
    assert block.expiries[0].rem_h == 6 * 24 + 2  # 12-19 06:00 → 12-25 08:00
    assert (block.dvol, block.gex_total_m, block.gamma_flip, block.levels) == (None, None, None, ())


# ---------------------------------------------------------------- 缺哪类只跳过哪类
@pytest.mark.parametrize(
    ("parts", "missing"),
    [
        (Parts(basis=False), "basis_extreme"),
        (Parts(liq=False), "liq_burst"),
        (Parts(options=False), "maxpain_shift"),
    ],
)
def test_a_missing_kind_skips_only_its_own_rule(
    structure_rules: StructureRules, sentinel_cfg: EngineCfg, params: ExtrasParams,
    parts: Parts, missing: str,
) -> None:  # fmt: skip
    store = world.seed(open_repo("sqlite://"), parts=parts)
    try:
        _, _, summary = run(store, structure_rules, sentinel_cfg, params)
    finally:
        store.close()
    assert summary["skipped_rules"] == sorted(["data_health", missing])
    assert set(summary["events"]["by_rule"]) == set(NEW_RULES) - {missing}
    assert missing not in summary["starved_rules"]
    assert missing not in summary["skipped_ranges"]  # 整段都没有的不必再列区间


def test_history_too_short_for_a_rule_is_called_out(
    structure_rules: StructureRules, sentinel_cfg: EngineCfg, params: ExtrasParams
) -> None:
    """数据种类在、但攒得不够长：规则不可能触发，汇总里写明原因，免得把「没数据」读成「没事」。"""
    store = world.seed(open_repo("sqlite://"), T0 + 20 * HOUR, Parts(basis_days=20))
    try:
        _, _, summary = run(store, structure_rules, sentinel_cfg, params)
    finally:
        store.close()
    assert summary["events"]["total"] == 0
    starved = summary["starved_rules"]
    assert set(starved) == set(NEW_RULES)
    assert "0.8 天" in starved["liq_burst"]
    assert "2 天" in starved["liq_burst"]
    assert "30 日" in starved["basis_extreme"]
    assert "24 小时前" in starved["maxpain_shift"]


def test_without_the_parameters_nothing_changes(
    full_repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    """不给参数就是老样子：三类规则整段跳过，也不谈「太短」。"""
    _, rows, summary = run(full_repo, structure_rules, sentinel_cfg, None)
    assert summary["skipped_rules"] == sorted([*NEW_RULES, "data_health"])
    assert summary["starved_rules"] == {}
    assert not [row for row in rows if row["type"] == "event"]


# ---------------------------------------------------------------- 命令行
@pytest.fixture
def database(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[int], Path]:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")

    def build(until_ms: int) -> Path:
        world.seed(open_repo(f"sqlite:///{tmp_path / 'market.db'}"), until_ms).close()
        return tmp_path / "out.jsonl"

    return build


def test_the_command_feeds_the_new_inputs_and_lists_what_history_lacks(
    database: Callable[[int], Path], monkeypatch: pytest.MonkeyPatch,
    structure_rules: StructureRules,
) -> None:  # fmt: skip
    """宏观日历、日度宏观（链上亏损、稳定币）与数据源健康没有历史，恒在跳过清单里。"""
    out = database(BASIS_AT + HOUR)
    fake = world.calcs(FakeCalcs(structure_rules))
    calcs = replace(fake, macro_registry=default_calcs().macro_registry)
    monkeypatch.setattr(cli_p2, "default_calcs", lambda: calcs)
    window = ["--from", "2026-12-18T12:00", "--to", "2026-12-19T01:00"]
    assert cli.main(["history-replay", *window, "--out", str(out)]) == cli.EXIT_OK
    *_, last = out.read_text(encoding="utf-8").splitlines()
    summary = json.loads(last)
    assert summary["events"]["by_rule"] == {"basis_extreme": 1}
    assert summary["skipped_rules"] == [
        "data_health", "macro_reaction", "macro_upcoming", "onchain_loss", "stablecoin_shift",
    ]  # fmt: skip


def test_the_command_uses_the_freshness_of_the_live_loop(clean_env: pytest.MonkeyPatch) -> None:
    """有效期的单位是毫秒，且跟着配置里的周期走：价格 3 个主周期，期权 3 个期权周期。"""
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_INTERVAL_S", "60")
    clean_env.setenv("MARKET_OPTIONS_INTERVAL_S", "300")
    found = cli_p2._extras_params(Settings(), Tuning())
    assert (found.price_fresh_ms, found.options_fresh_ms) == (180_000, 900_000)
