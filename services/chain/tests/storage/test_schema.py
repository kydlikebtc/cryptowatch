"""表结构：覆盖规格 5.4 与 P5 新增的全部表、主键与规格一致、窗口查询都走索引。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from chain.rules import RETENTION_TABLES
from chain.storage import open_store
from chain.storage.repo import PRUNABLE

# 规格 5.4 与 P5 第 3 节的表 → 主键列（与物理顺序无关）。
SPEC_KEYS: dict[str, set[str]] = {
    "hl_addresses": {"address"},
    "hl_positions_cur": {"address", "symbol"},
    "hl_position_changes": {"ts_ms", "address", "symbol"},
    "hl_agg_samples": {"ts_ms", "symbol"},
    "hl_tracked_trades": {"tid", "address"},
    "hl_fills": {"address", "tid"},
    "hl_profiles": {"address", "window_days"},
    "hl_cohorts": {"band_lo", "side", "address"},
    "hl_liq_events": {"ts_ms", "address"},
    "hl_budget_minutes": {"ts_ms"},
    "cex_oi": {"venue", "symbol", "res", "ts_ms"},
    "cex_ratios": {"venue", "symbol", "kind", "period", "ts_ms"},
    "cex_taker": {"venue", "symbol", "res", "ts_ms"},
    "cex_liq_orders": {"venue", "symbol", "ts_ms", "side", "size_base", "price", "price_kind"},
    "cex_mmr_tiers": {"venue", "symbol", "tier"},
    "cex_big_trades": {"venue", "symbol", "open_ms", "price_bin", "tier"},
    "chain_metric_points": {"metric", "symbol", "ts_ms"},
    "calc_states": {"key"},
    "sentinel_events": {"dedup_key", "ts_ms"},
    "notify_deliveries": {"event_id", "channel"},
    "kv_meta": {"key"},
    "sentinel_outcome_events": {"event_id"},
    "sentinel_outcomes": {"event_id", "window_h"},
    "sentinel_outcome_giveups": {"event_id", "window_h"},
    "outcome_baseline_labels": {"rule_version", "window_h", "t_ms"},
}


@pytest.fixture
def raw(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    path = tmp_path / "chain.db"
    open_store(f"sqlite:///{path}").close()
    with closing(sqlite3.connect(path)) as conn:
        yield conn


def test_tables_and_primary_keys_match_the_spec(raw: sqlite3.Connection) -> None:
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert names == set(SPEC_KEYS)
    for table, key in SPEC_KEYS.items():
        columns = raw.execute(f"PRAGMA table_info({table})").fetchall()
        assert {c[1] for c in columns if c[5]} == key, table


def test_prunable_tables_match_the_retention_rules() -> None:
    assert set(PRUNABLE) == set(RETENTION_TABLES)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM hl_position_changes WHERE symbol='BTC' AND ts_ms>=1 AND ts_ms<9 "
        "ORDER BY ts_ms, address",
        "SELECT * FROM hl_tracked_trades WHERE symbol='BTC' AND ts_ms>=1 AND ts_ms<9 "
        "ORDER BY ts_ms, tid, address",
        "SELECT * FROM hl_fills WHERE address='0x' AND ts_ms>=1 AND ts_ms<9 ORDER BY ts_ms, tid",
        "SELECT * FROM cex_oi WHERE venue='okx' AND symbol='BTC' AND res='5m' AND ts_ms>=1 "
        "AND ts_ms<9 ORDER BY ts_ms",
        "SELECT * FROM cex_big_trades WHERE symbol='BTC' AND open_ms>=1 AND open_ms<9 "
        "ORDER BY open_ms, venue, price_bin, tier",
        "DELETE FROM hl_fills WHERE ts_ms < 9",
        "DELETE FROM hl_tracked_trades WHERE ts_ms < 9",
        "DELETE FROM cex_big_trades WHERE open_ms < 9",
        "SELECT payload FROM sentinel_events WHERE dedup_key='k' AND ts_ms>=1 ORDER BY ts_ms",
        "DELETE FROM sentinel_events WHERE ts_ms < 9",
        "SELECT * FROM outcome_baseline_labels WHERE rule_version='v' AND window_h=1 AND t_ms>=1 "
        "ORDER BY t_ms",
    ],
)  # fmt: skip
def test_hot_queries_search_instead_of_scanning(raw: sqlite3.Connection, sql: str) -> None:
    plan = [row[3] for row in raw.execute(f"EXPLAIN QUERY PLAN {sql}")]
    assert plan
    assert all(step.startswith("SEARCH") for step in plan), plan
