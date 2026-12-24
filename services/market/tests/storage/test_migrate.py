"""迁移：旧表结构（P1 的真实库）平滑升级、不丢数据、幂等；地基阶段的库补列；拒绝降级。"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from sqlalchemy import Connection, text

from contract.samples import build_sentinel_events
from market.domain import Bar1m, DvolPoint, OiSnap
from market.domain_p2 import CalcStateRecord, Delivery, LiqBucket
from market.storage import StorageError
from market.storage import engine as engine_module
from market.storage import migrate as migrate_module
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
P6_TABLES = {"taker_hours", "trade_fill_batches"}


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
        # 旧数据还在；只有 Bybit / Hyperliquid 的 OI 折成了单边（见下面「单边口径」一节）
        assert repo.bars_1m("binance", "perp", "BTC", T0, T0 + MIN) == (
            Bar1m("binance", "perp", "BTC", T0, 1, 2, 0.5, 1.5, 10, 6, 4),
        )
        assert repo.oi_snaps("bybit", "BTC", T0, T0 + 1) == (
            OiSnap("bybit", "BTC", T0, 500, 48.5e6),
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
        assert _tables(repo) >= P2_TABLES | P6_TABLES | {"bars_1m", "oi_snaps"}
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


# ------------------------------------------------------------ 版本 3：OI 统一成单边口径
OI_ROWS = [
    ("binance", "BTC", T0, 115_000.125, 5.4e9),
    ("binance_coinm", "BTC", T0, 15_500.5, 7.3e8),
    ("bybit", "BTC", T0, 67_071.3, 3.152e9),
    ("bybit", "BTC", T0 + MIN, 66_909.635, 3_142_946_284.86),
    ("bybit", "ETH", T0, 9.0, 27_000.0),
    ("hyperliquid", "BTC", T0, 47_140.85144, 2.214e9),
    ("okx", "BTC", T0, 31_604.2, 1.485e9),
]
SINGLE_SIDED = [
    (venue, symbol, ts, base / 2, usd / 2)
    if venue in ("bybit", "hyperliquid")
    else (venue, symbol, ts, base, usd)
    for venue, symbol, ts, base, usd in OI_ROWS
]
"""期望结果：双边口径的两所减半，币安与 OKX 的行逐位不变。"""


def _v2_db(path: Path) -> str:
    """上一版（`user_version = 2`）的库，OI 还是旧口径。"""
    open_repo(f"sqlite:///{path}").close()
    raw = sqlite3.connect(path)
    raw.executemany("INSERT INTO oi_snaps VALUES (?,?,?,?,?)", OI_ROWS)
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()
    return f"sqlite:///{path}"


def _oi_and_version(path: Path) -> tuple[list[tuple[object, ...]], int]:
    raw = sqlite3.connect(path)
    try:
        rows = raw.execute("SELECT * FROM oi_snaps ORDER BY venue, symbol, ts_ms").fetchall()
        return rows, int(raw.execute("PRAGMA user_version").fetchone()[0])
    finally:
        raw.close()


def test_two_sided_oi_history_is_halved_exactly_once(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    url = _v2_db(path)
    for _ in range(3):  # 第一次打开迁移，之后每次打开都不再动数据
        open_repo(url).close()
        assert _oi_and_version(path) == (SINGLE_SIDED, SCHEMA_VERSION)


@pytest.mark.parametrize("broken", ["before_version", "at_commit"])
def test_interrupted_halving_rolls_back_and_retries_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """数据改完、版本号还没写（或写了没提交）时中断：两样一起回滚，下次启动只除一次。"""
    path = tmp_path / "market.db"
    url = _v2_db(path)
    real = migrate_module._set_version

    def interrupted(conn: Connection, version: int) -> None:
        rows = conn.exec_driver_sql("SELECT oi_base FROM oi_snaps WHERE venue='hyperliquid'")
        assert rows.scalar_one() == 47_140.85144 / 2  # 中断发生在数据已经改过之后
        if broken == "at_commit":
            real(conn, version)
        raise KeyboardInterrupt

    monkeypatch.setattr(migrate_module, "_set_version", interrupted)
    with pytest.raises(KeyboardInterrupt):
        open_repo(url)
    assert _oi_and_version(path) == (OI_ROWS, 2)

    monkeypatch.undo()
    open_repo(url).close()
    assert _oi_and_version(path) == (SINGLE_SIDED, SCHEMA_VERSION)


def _set_busy_timeout(monkeypatch: pytest.MonkeyPatch, ms: int) -> None:
    """改短等锁的上限（线上 5 秒），免得测试干等。"""
    pragmas = (*engine_module._FILE_PRAGMAS, f"PRAGMA busy_timeout={ms}")
    monkeypatch.setattr(engine_module, "_FILE_PRAGMAS", pragmas)


def test_concurrent_openers_do_not_halve_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两个新版进程同时打开旧库：后到的等前一个提交，再重读版本号，不再改数据，也不报错。

    前一个进程提交之后连接一直开着（常驻服务就是这样）。
    """
    _set_busy_timeout(monkeypatch, 2000)
    path = tmp_path / "market.db"
    url = _v2_db(path)
    first = sqlite3.connect(path, isolation_level=None)
    first.execute("BEGIN IMMEDIATE")  # 先到的进程：已经改完数据与版本号，还没提交
    first.execute(
        "UPDATE oi_snaps SET oi_base = oi_base / 2, oi_usd = oi_usd / 2"
        " WHERE venue IN ('bybit', 'hyperliquid')"
    )
    first.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    second = threading.Thread(target=lambda: open_repo(url).close())
    second.start()
    second.join(timeout=0.5)
    assert second.is_alive()  # 正等着写锁
    first.execute("COMMIT")
    second.join(timeout=10)
    first.close()
    assert not second.is_alive()
    assert _oi_and_version(path) == (SINGLE_SIDED, SCHEMA_VERSION)


def test_oi_written_after_the_migration_is_left_alone(tmp_path: Path) -> None:
    url = _v2_db(tmp_path / "market.db")
    repo = open_repo(url)
    fresh = OiSnap("bybit", "BTC", T0 + 2 * MIN, 33_454.818, 1_571_473_165.91)
    repo.insert_oi([fresh])
    repo.close()
    again = open_repo(url)
    try:
        assert again.oi_snaps("bybit", "BTC", T0 + 2 * MIN, T0 + 3 * MIN) == (fresh,)
    finally:
        again.close()


def _old_process(path: Path) -> sqlite3.Connection:
    """还在跑的旧版进程：读写过库，此刻空闲（没有事务），连接一直开着。"""
    raw = sqlite3.connect(path, isolation_level=None)
    assert raw.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert raw.execute("SELECT count(*) FROM oi_snaps").fetchone() == (len(OI_ROWS),)
    return raw


def test_upgrade_is_refused_while_an_old_process_still_has_the_database_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧进程不会再查版本号：此时升级，它之后写的双边值就再也没人折半。拒绝，并且一行不改。"""
    _set_busy_timeout(monkeypatch, 50)
    path = tmp_path / "market.db"
    url = _v2_db(path)
    old = _old_process(path)
    with pytest.raises(StorageError, match="先停掉"):
        open_repo(url)
    assert _oi_and_version(path) == (OI_ROWS, 2)

    late = ("bybit", "BTC", T0 + 2 * MIN, 65_642.0, 3.1e9)
    old.execute("INSERT INTO oi_snaps VALUES (?,?,?,?,?)", late)  # 旧进程不受影响，照常写
    old.close()
    open_repo(url).close()  # 停掉之后再升级：连同最后写的那行，每行恰好折半一次
    rows, version = _oi_and_version(path)
    assert version == SCHEMA_VERSION
    assert ("bybit", "BTC", T0 + 2 * MIN, 32_821.0, 1.55e9) in rows
    assert [row for row in rows if row[2] != T0 + 2 * MIN] == SINGLE_SIDED


def test_upgrade_does_not_keep_the_database_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """独占只到升级提交为止：升级它的常驻进程还开着库时，别的进程照常读写、照常打开。"""
    _set_busy_timeout(monkeypatch, 50)
    path = tmp_path / "market.db"
    url = _v2_db(path)
    service = open_repo(url)
    try:
        other = sqlite3.connect(path, timeout=0.05, isolation_level=None)
        other.execute("DELETE FROM oi_snaps WHERE venue = 'okx'")
        other.close()
        replay = open_repo(url)  # 版本已是最新：不要求独占
        assert len(replay.oi_snaps("bybit", "BTC", T0, T0 + 2 * MIN)) == 2
        replay.close()
        service.insert_oi([OiSnap("okx", "BTC", T0, 1.0, 1.0)])
    finally:
        service.close()


def test_other_lock_failures_are_not_reported_as_a_running_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有「被占用」才提示停进程；别的数据库错误（这里让连接只读）照原样报。"""
    path = tmp_path / "market.db"
    url = _v2_db(path)
    pragmas = (*engine_module._FILE_PRAGMAS, "PRAGMA query_only=1")
    monkeypatch.setattr(engine_module, "_FILE_PRAGMAS", pragmas)
    with pytest.raises(StorageError, match="数据库初始化失败"):
        open_repo(url)
    assert _oi_and_version(path) == (OI_ROWS, 2)


# ------------------------------------------------------------ 版本 4：只新建表
def _dump(path: Path) -> dict[str, list[tuple[object, ...]]]:
    """每张表的全部行。"""
    raw = sqlite3.connect(path)
    try:
        names = raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        return {name: raw.execute(f"SELECT * FROM {name}").fetchall() for (name,) in names}  # noqa: S608
    finally:
        raw.close()


def test_version_4_only_adds_tables(tmp_path: Path) -> None:
    """上一版（`user_version = 3`）的库升级后，原有各表逐行不变，只多出两张空表。"""
    path = tmp_path / "market.db"
    url = f"sqlite:///{path}"
    repo = open_repo(url)
    repo.insert_oi([OiSnap("bybit", "BTC", T0, 33_000.0, 1.5e9)])
    repo.upsert_bars_1m([Bar1m("okx", "perp", "BTC", T0, 1, 2, 0.5, 1.5, 10)])
    repo.close()
    raw = sqlite3.connect(path)
    for name in P6_TABLES:
        raw.execute(f"DROP TABLE {name}")
    raw.execute("PRAGMA user_version = 3")
    raw.commit()
    raw.close()
    before = _dump(path)

    for _ in range(2):  # 重复启动不再改动
        open_repo(url).close()
        after = _dump(path)
        assert {name: rows for name, rows in after.items() if name not in P6_TABLES} == before
        assert {name: after[name] for name in P6_TABLES} == {name: [] for name in P6_TABLES}
    assert SCHEMA_VERSION == 4
