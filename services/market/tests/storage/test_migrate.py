"""迁移：旧表结构（P1 的真实库）平滑升级、不丢数据、幂等；地基阶段的库补列；拒绝降级。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from contract.samples import build_sentinel_events
from market.domain import Bar1m, DvolPoint, OiSnap
from market.domain_p2 import CalcStateRecord, Delivery, LiqBucket
from market.storage import StorageError
from market.storage.engine import create_db_engine
from market.storage.migrate import SCHEMA_VERSION, migrate, schema_version
from market.storage.repo import DVOL_EXTRA_KEEP_MS, HTF_EXTRA_KEEP_MS, MarketRepo, open_repo

T0 = 1_797_674_400_000
MIN = 60_000

# 用户本机 P1 行情库的表结构（从 sqlite_master 原样导出，user_version = 0）。
P1_SCHEMA = """
CREATE TABLE bars_1m ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  open_ms INTEGER NOT NULL, open DOUBLE NOT NULL, high DOUBLE NOT NULL, low DOUBLE NOT NULL,
  close DOUBLE NOT NULL, vol_base DOUBLE NOT NULL, buy_base DOUBLE, sell_base DOUBLE,
  PRIMARY KEY (venue, market, symbol, open_ms) );
CREATE TABLE bars_htf ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  interval VARCHAR NOT NULL, open_ms INTEGER NOT NULL, open DOUBLE NOT NULL, high DOUBLE NOT NULL,
  low DOUBLE NOT NULL, close DOUBLE NOT NULL, vol_base DOUBLE NOT NULL,
  PRIMARY KEY (venue, market, symbol, interval, open_ms) );
CREATE TABLE book_walls ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  ts_ms INTEGER NOT NULL, depth_pct DOUBLE NOT NULL, covered_pct DOUBLE NOT NULL,
  bids_json VARCHAR NOT NULL, asks_json VARCHAR NOT NULL,
  PRIMARY KEY (venue, market, symbol, ts_ms) );
CREATE TABLE dvol_points ( symbol VARCHAR NOT NULL, ts_ms INTEGER NOT NULL, value DOUBLE NOT NULL,
  PRIMARY KEY (symbol, ts_ms) );
CREATE TABLE funding_snaps ( venue VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  ts_ms INTEGER NOT NULL, rate_pct DOUBLE NOT NULL, interval_h DOUBLE NOT NULL,
  next_funding_ms INTEGER, PRIMARY KEY (venue, symbol, ts_ms) );
CREATE TABLE oi_snaps ( venue VARCHAR NOT NULL, symbol VARCHAR NOT NULL, ts_ms INTEGER NOT NULL,
  oi_base DOUBLE NOT NULL, oi_usd DOUBLE NOT NULL, PRIMARY KEY (venue, symbol, ts_ms) );
CREATE TABLE option_chains ( venue VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  ts_ms INTEGER NOT NULL, index_price DOUBLE NOT NULL, quotes_json VARCHAR NOT NULL,
  PRIMARY KEY (venue, symbol) );
CREATE TABLE price_snaps ( venue VARCHAR NOT NULL, symbol VARCHAR NOT NULL, ts_ms INTEGER NOT NULL,
  mark_price DOUBLE, index_price DOUBLE, last_price DOUBLE, spot_price DOUBLE,
  PRIMARY KEY (venue, symbol, ts_ms) );
CREATE TABLE stablecoin_caps ( ts_ms INTEGER NOT NULL, total_usd DOUBLE NOT NULL,
  PRIMARY KEY (ts_ms) );
CREATE TABLE trade_buckets ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL,
  symbol VARCHAR NOT NULL, open_ms INTEGER NOT NULL, buy_base DOUBLE NOT NULL,
  sell_base DOUBLE NOT NULL, trades INTEGER NOT NULL, complete BOOLEAN NOT NULL,
  PRIMARY KEY (venue, market, symbol, open_ms) );
CREATE INDEX ix_bars_1m_open_ms ON bars_1m (open_ms);
CREATE INDEX ix_funding_snaps_ts_ms ON funding_snaps (ts_ms);
CREATE INDEX ix_oi_snaps_ts_ms ON oi_snaps (ts_ms);
CREATE INDEX ix_price_snaps_ts_ms ON price_snaps (ts_ms);
CREATE INDEX ix_trade_buckets_open_ms ON trade_buckets (open_ms);
"""
# P2 地基阶段建的事件表：还没有 backfilled 列。
FOUNDATION_EVENTS = """
CREATE TABLE sentinel_events ( dedup_key VARCHAR NOT NULL, ts_ms INTEGER NOT NULL,
  id VARCHAR NOT NULL, rule_id VARCHAR NOT NULL, cat VARCHAR NOT NULL, severity VARCHAR NOT NULL,
  payload VARCHAR NOT NULL, PRIMARY KEY (dedup_key, ts_ms) );
"""
P2_TABLES = {"liq_buckets", "sentinel_events", "calc_states", "notify_deliveries", "expiry_stats"}


def _old_db(path: Path, extra_sql: str = "") -> str:
    raw = sqlite3.connect(path)
    raw.executescript(P1_SCHEMA + extra_sql)
    raw.execute("INSERT INTO bars_1m VALUES ('binance','perp','BTC',?,1,2,0.5,1.5,10,6,4)", (T0,))
    raw.execute("INSERT INTO oi_snaps VALUES ('bybit','BTC',?,1000,97000000)", (T0,))
    raw.execute("INSERT INTO dvol_points VALUES ('BTC',?,48.5)", (T0,))
    raw.commit()
    raw.close()
    return f"sqlite:///{path}"


def _tables(repo: MarketRepo) -> set[str]:
    with repo._db._engine.connect() as conn:
        return set(
            conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).scalars()
        )


def _version(repo: MarketRepo) -> int:
    with repo._db._engine.connect() as conn:
        return schema_version(conn)


def test_p1_database_is_upgraded_in_place_without_losing_rows(tmp_path: Path) -> None:
    url = _old_db(tmp_path / "market.db")
    repo = open_repo(url)
    try:
        assert _tables(repo) >= P2_TABLES
        assert _version(repo) == SCHEMA_VERSION
        # 旧数据原样还在
        assert repo.bars_1m("binance", "perp", "BTC", T0, T0 + MIN) == (
            Bar1m("binance", "perp", "BTC", T0, 1, 2, 0.5, 1.5, 10, 6, 4),
        )
        assert repo.oi_snaps("bybit", "BTC", T0, T0 + 1) == (
            OiSnap("bybit", "BTC", T0, 1000, 97e6),
        )
        assert repo.dvol_points("BTC", T0, T0 + 1) == (DvolPoint("BTC", T0, 48.5),)
        # 新表立即可用
        events = build_sentinel_events()
        assert repo.insert_sentinel_events(events) == len(events)
        repo.upsert_liq_buckets([LiqBucket("binance", "BTC", T0, 1.0, 2.0, 3, True, True)])
        repo.save_calc_state(CalcStateRecord("wave", "v1", T0, "{}", T0))
        repo.record_delivery(Delivery(events[0].id, "telegram", "sent", 1, T0))
        assert repo.mark_events_backfilled([events[0].id]) == 1
    finally:
        repo.close()


def test_migration_is_idempotent_across_restarts(tmp_path: Path) -> None:
    url = _old_db(tmp_path / "market.db")
    first = open_repo(url)
    first.insert_sentinel_events(build_sentinel_events()[:2])
    first.close()

    engine = create_db_engine(url)
    assert migrate(engine) == SCHEMA_VERSION  # 已是最新：什么都不做
    second = MarketRepo(engine)
    try:
        assert len(second.latest_sentinel_events(10)) == 2
        assert second.count_bars_1m("binance", "perp", "BTC", 0, T0 + MIN) == 1
        assert _version(second) == SCHEMA_VERSION
    finally:
        second.close()


def test_foundation_era_events_table_gains_the_backfilled_column(tmp_path: Path) -> None:
    event = build_sentinel_events()[0]
    path = tmp_path / "market.db"
    url = _old_db(path, FOUNDATION_EVENTS)
    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO sentinel_events VALUES (?,?,?,?,?,?,?)",
        (event.dedup_key, event.ts_ms, event.id, event.rule_id, event.cat, event.severity,
         event.model_dump_json()),
    )  # fmt: skip
    raw.commit()
    raw.close()

    repo = open_repo(url)
    try:
        assert repo.latest_sentinel_events(5) == (event,)  # 已有事件保留
        assert repo.backfilled_event_ids([event.id]) == frozenset()  # 默认不是补算事件
        assert repo.mark_events_backfilled([event.id]) == 1
        assert repo.backfilled_event_ids([event.id, "0" * 16]) == frozenset({event.id})
    finally:
        repo.close()


def test_fresh_database_starts_at_the_current_version(tmp_path: Path) -> None:
    repo = open_repo(f"sqlite:///{tmp_path / 'new.db'}")
    try:
        assert _version(repo) == SCHEMA_VERSION
        assert _tables(repo) >= P2_TABLES | {"bars_1m", "oi_snaps"}
    finally:
        repo.close()
    memory = open_repo("sqlite://")
    assert _version(memory) == SCHEMA_VERSION
    memory.close()


def test_database_newer_than_the_code_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    url = _old_db(path)
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    raw.commit()
    raw.close()
    with pytest.raises(StorageError, match="拒绝降级"):
        open_repo(url)
    raw = sqlite3.connect(path)  # 没有动过库
    assert raw.execute("SELECT count(*) FROM bars_1m").fetchone() == (1,)
    assert raw.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION + 1,)
    raw.close()


def test_backfilled_marks_are_counted_once_and_survive_reinsert(repo: MarketRepo) -> None:
    events = build_sentinel_events()
    repo.insert_sentinel_events(events)
    ids = [e.id for e in events[:3]]
    assert repo.mark_events_backfilled([]) == 0
    assert repo.backfilled_event_ids([]) == frozenset()
    assert repo.mark_events_backfilled([*ids, ids[0]]) == 3
    assert repo.mark_events_backfilled(ids) == 0  # 已标记的不重复计数
    assert repo.insert_sentinel_events(events) == 0  # 重复写入不覆盖，标记也还在
    assert repo.backfilled_event_ids([e.id for e in events]) == frozenset(ids)
    assert repo.sentinel_events(events[0].ts_ms, events[0].ts_ms + 1)[0] == events[0]


def test_dvol_and_htf_history_outlive_the_common_retention(repo: MarketRepo) -> None:
    from market.domain import BarHtf

    day = 86_400_000
    now = T0 + 1500 * day
    cutoff = now - 220 * day
    repo.upsert_dvol([DvolPoint("BTC", now - d * day, 50.0) for d in (10, 300, 419, 421)])
    repo.upsert_bars_htf(
        [BarHtf("binance", "perp", "BTC", "1w", now - d * day, 1, 2, 0.5, 1.5, 9) for d in
         (7, 700, 1519, 1521)]
    )  # fmt: skip
    repo.upsert_bars_1m([Bar1m("bybit", "perp", "BTC", cutoff - MIN, 1, 1, 1, 1, 1)])
    assert (DVOL_EXTRA_KEEP_MS // day, HTF_EXTRA_KEEP_MS // day) == (200, 1300)

    assert repo.prune_before(cutoff) == 3  # 最老的 DVOL 点、最老的周线、过期的 1m 条
    assert len(repo.dvol_points("BTC", 0, now)) == 3  # 一年以上的历史还在
    assert len(repo.bars_htf("binance", "perp", "BTC", "1w", 10)) == 3
    assert repo.count_bars_1m("bybit", "perp", "BTC", 0, now) == 0
