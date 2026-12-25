"""P4 的表与仓储：建表不碰既有结构、写入幂等、只追加的表不改写、冻结的字段不变。"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from market.p4.models import P4_SCHEMA_VERSION, P4Base
from market.p4.storage import Giveup, P4Store, ScoreRecord, open_p4_store
from market.storage import StorageError
from market.storage.models import Base
from market.storage.repo import MarketRepo, open_repo
from quant.factors.panel import BaselineSource
from quant.factors.spec import FactorValue
from quant.outcomes import Outcome, OutcomeEvent
from quant.pivots.combos import ComboStat
from quant.pivots.conditions import CONDITION_IDS, ConditionValue
from quant.pivots.truth import PivotRow
from quant.scorer.score import Contribution
from quant.series import Point

from .helpers import DAY, HOUR, SYMBOL, T0, point

SPEC_TABLES = {
    "p4_metric_points", "p4_factor_values", "p4_score_values", "p4_pivot_rows",
    "p4_pivot_combo_stats", "p4_outcome_events", "p4_sentinel_outcomes", "p4_outcome_giveups",
    "p4_replay_outcomes", "p4_kv",
}  # fmt: skip


def _layout(path: Path) -> tuple[int, dict[str, list[tuple[object, ...]]]]:
    """（user_version, 每张表的列定义）。"""
    with sqlite3.connect(path) as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return version, {n: list(conn.execute(f"PRAGMA table_info({n})")) for n in names}


# ---------------------------------------------------------------- 建表
def test_tables_are_exactly_the_spec_list_and_prefixed() -> None:
    assert set(P4Base.metadata.tables) == SPEC_TABLES
    assert not SPEC_TABLES & set(Base.metadata.tables)


def test_opening_leaves_user_version_and_existing_tables_untouched(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    repo = open_repo(f"sqlite:///{path}")
    before_version, before = _layout(path)
    store = open_p4_store(repo, SYMBOL, T0)
    again = open_p4_store(repo, SYMBOL, T0 + 1)
    after_version, after = _layout(path)
    repo.close()

    assert before_version == after_version > 0
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) == SPEC_TABLES
    assert store.kv_get("schema_version") is None or again.symbol == SYMBOL
    with sqlite3.connect(path) as conn:
        rows = list(conn.execute("SELECT key, value, updated_ms FROM p4_kv"))
    assert rows == [("schema_version", str(P4_SCHEMA_VERSION), T0)]  # 第二次打开不改写


def test_reopening_after_a_restart_keeps_the_data(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'market.db'}"
    repo = open_repo(url)
    open_p4_store(repo, SYMBOL, T0).insert_points({"dvol": [point(T0, 55.0)]})
    repo.close()
    reopened = open_repo(url)
    assert open_p4_store(reopened, SYMBOL, T0).latest_ts("dvol") == T0
    reopened.close()


def test_a_newer_schema_is_refused_without_touching_it(repo: MarketRepo) -> None:
    open_p4_store(repo, SYMBOL, T0)
    sql = "UPDATE p4_kv SET value = '99' WHERE key = 'schema_version'"
    repo._db.write("test", lambda conn: conn.exec_driver_sql(sql))
    with pytest.raises(StorageError, match="99"):
        open_p4_store(repo, SYMBOL, T0)


# ---------------------------------------------------------------- 点序列与键值
def test_points_window_is_open_closed_by_availability(store: P4Store) -> None:
    items = [point(T0 + i * HOUR, float(i), lag_ms=HOUR) for i in range(4)]
    assert store.insert_points({"onchain.cdd": items}) == 4
    found = store.points("onchain.cdd", T0 + HOUR, T0 + 3 * HOUR)
    assert [p.ts_ms for p in found] == [T0 + HOUR, T0 + 2 * HOUR]  # avail = ts + 1h
    assert store.points("onchain.nrpl_usd", 0, 2**60) == ()


def test_first_written_point_wins(store: P4Store) -> None:
    assert store.insert_points({"ls.acct:bybit": [point(T0, 2.0)]}) == 1
    revised = [point(T0, 9.0, lag_ms=HOUR), point(T0 + 1, 2.1)]
    assert store.insert_points({"ls.acct:bybit": revised}) == 1
    assert store.points("ls.acct:bybit", 0, 2**60) == (point(T0, 2.0), point(T0 + 1, 2.1))
    assert store.latest_ts("ls.acct:bybit") == T0 + 1
    assert store.latest_ts("dvol") is None


def test_the_first_point_is_the_earliest_by_period_not_by_arrival(store: P4Store) -> None:
    """后补进来的更早的点也算数；别的序列不掺进来。"""
    store.insert_points({"ls.acct:bybit": [point(T0, 2.0)], "dvol": [point(T0 - DAY, 50.0)]})
    assert store.first_ts("ls.acct:bybit") == T0
    store.insert_points({"ls.acct:bybit": [point(T0 - HOUR, 2.1, lag_ms=DAY)]})
    assert store.first_ts("ls.acct:bybit") == T0 - HOUR
    assert store.first_ts("ls.top_pos:binance") is None


def test_points_are_validated_against_the_registry(store: P4Store) -> None:
    with pytest.raises(KeyError):
        store.insert_points({"nope": [point(T0, 1.0)]})
    with pytest.raises(ValueError, match="number"):
        store.insert_points({"dvol": [Point(T0, T0, None, "x")]})
    with pytest.raises(ValueError, match="text"):
        store.insert_points({"p2.wave.phase": [point(T0, 1.0)]})
    assert store.insert_points({"dvol": []}) == 0


def test_points_of_another_symbol_are_invisible(repo: MarketRepo, store: P4Store) -> None:
    open_p4_store(repo, "ETH", T0).insert_points({"dvol": [point(T0, 70.0)]})
    assert store.points("dvol", 0, 2**60) == ()


def test_kv_round_trip_and_reserved_key(store: P4Store) -> None:
    assert store.kv_get("panel.cursor") is None
    store.kv_set("panel.cursor", "1", T0)
    store.kv_set("panel.cursor", "2", T0 + 1)
    assert store.kv_get("panel.cursor") == "2"
    with pytest.raises(ValueError, match="schema_version"):
        store.kv_set("schema_version", "7", T0)


# ---------------------------------------------------------------- 因子面板
def factor(
    ts_ms: int, raw: float | None = 1.5, *, fid: str = "F_x", version: int = 1
) -> FactorValue:
    missing = raw is None
    return FactorValue(
        factor_id=fid, version=version, ts_ms=ts_ms, official=ts_ms % (4 * HOUR) == 0, raw=raw,
        cat=None, norm=None if missing else 0.5, coverage=1.0, baseline_n=3, seed_share=0.25,
        reason="no_data" if missing else None, as_of_ms=ts_ms,
    )  # fmt: skip


def test_factor_values_round_trip_and_rerun_is_idempotent(store: P4Store) -> None:
    row = [factor(T0), factor(T0, None, fid="P_y")]
    assert store.upsert_factor_values(row, "live") == 2
    assert store.upsert_factor_values(row, "live") == 0
    assert store.factor_row(T0) == tuple(row)
    assert store.factor_row(T0 + HOUR) == ()
    assert store.latest_factor_ts() == T0
    assert store.upsert_factor_values([], "live") == 0


def test_a_factor_row_is_sorted_no_matter_the_order_it_was_written_in(store: P4Store) -> None:
    mixed = [factor(T0, fid=fid, version=v) for fid, v in (("P_y", 1), ("F_x", 2), ("F_x", 1))]
    store.upsert_factor_values(mixed, "live")
    found = [(value.factor_id, value.version) for value in store.factor_row(T0)]
    assert found == [("F_x", 1), ("F_x", 2), ("P_y", 1)]


def test_a_live_cell_is_never_rewritten_not_even_by_a_live_one(store: P4Store) -> None:
    """因子集换版后同一格要补新因子：新的写得进去，已经落库的逐值不变，缺值的格也算落过库。"""
    before = [factor(T0, 1.0), factor(T0, None, fid="P_y")]
    store.upsert_factor_values(before, "live")
    again = [factor(T0, 9.0), factor(T0, 2.0, fid="P_y"), factor(T0, 3.0, fid="P_z")]
    assert store.upsert_factor_values(again, "live") == 1
    assert store.factor_row(T0) == (*before, factor(T0, 3.0, fid="P_z"))


def test_seed_never_overwrites_a_live_cell(store: P4Store) -> None:
    store.upsert_factor_values([factor(T0, 1.0)], "live")
    seeds = [factor(T0, 9.0), factor(T0 - 4 * HOUR, 2.0)]
    assert store.upsert_factor_values(seeds, "seed") == 1
    assert [v.raw for v in store.factor_row(T0)] == [1.0]
    store.upsert_factor_values([factor(T0 - 4 * HOUR, 3.0)], "live")
    found = store.samples("F_x", 1, 0, T0 + 1)
    assert [(s.ts_ms, s.raw, s.origin) for s in found] == [
        (T0 - 4 * HOUR, 3.0, "live"), (T0, 1.0, "live"),
    ]  # fmt: skip


def test_baseline_samples_exclude_both_ends_previews_and_missing(store: P4Store) -> None:
    source: BaselineSource = store
    step = 4 * HOUR
    store.upsert_factor_values(
        [factor(T0), factor(T0 + HOUR, 7.0), factor(T0 + step, 2.0), factor(T0 + 2 * step, None),
         factor(T0 + 3 * step, 4.0), factor(T0 + step, 8.0, version=2)], "seed",
    )  # fmt: skip
    got = source.samples("F_x", 1, T0, T0 + 3 * step)
    assert [(s.ts_ms, s.raw, s.origin) for s in got] == [(T0 + step, 2.0, "seed")]
    series = store.factor_series("F_x", 1, T0 - 1, T0 + step, official_only=False)
    assert [v.ts_ms for v in series] == [T0, T0 + HOUR, T0 + step]
    only = store.factor_series("F_x", 1, T0, T0 + step, official_only=True)
    assert [v.ts_ms for v in only] == [T0 + step]
    assert store.latest_factor_ts() is None  # 只有回灌，没有线上


def test_factor_official_flag_must_match_the_grid(store: P4Store) -> None:
    with pytest.raises(ValueError, match="official"):
        store.upsert_factor_values([replace(factor(T0), official=False)], "live")


# ---------------------------------------------------------------- 评分
def score(ts_ms: int, value: int | None = 20, *, version: str = "scorer_v0_1") -> ScoreRecord:
    contributions = (
        Contribution("F_x", 20, 1, "core", 0.7, None, 20.0, None),
        Contribution("P_y", 4, 1, "satellite", None, "open_long", None, "missing"),
    )
    return ScoreRecord(
        ts_ms=ts_ms, scorer_version=version, config_hash="abc", source="live", role="live",
        official=True, score=value, band=None if value is None else "bull", coverage=0.9,
        core_coverage=1.0, contributions=contributions, created_ms=ts_ms + 1,
    )  # fmt: skip


def test_scores_are_append_only(store: P4Store) -> None:
    assert store.insert_scores([score(T0), score(T0 + HOUR, None)]) == 2
    assert store.insert_scores([score(T0, -90)]) == 0
    assert store.insert_scores([]) == 0
    assert store.scores(T0 - 1, T0 + HOUR) == (score(T0), score(T0 + HOUR, None))
    assert store.scores(T0, T0 + HOUR) == (score(T0 + HOUR, None),)


def test_scores_filter_by_version_and_source(store: P4Store) -> None:
    replayed = replace(score(T0, 5), source="replay")
    store.insert_scores([score(T0), replayed, score(T0, 1, version="scorer_v9")])
    assert store.scores(0, T0, scorer_version="scorer_v9") == (score(T0, 1, version="scorer_v9"),)
    assert store.scores(0, T0, source="replay") == (replayed,)


# ---------------------------------------------------------------- 疑似拐点
def pivot(bar_ms: int, *, hit: bool | None = True) -> PivotRow:
    values = tuple(
        ConditionValue(cid, hit, None if hit is None else 1.0, "no_data" if hit is None else None)
        for cid in CONDITION_IDS
    )
    return PivotRow(bar_ms, "high", values, None, None)


def test_pivot_conditions_are_frozen_and_decided_once(store: P4Store) -> None:
    row = pivot(T0)
    assert store.insert_pivot_rows([row]) == 1
    assert store.insert_pivot_rows([pivot(T0, hit=None)]) == 0  # 后来的取值不许顶替
    assert store.pivot_rows(T0, T0 + 1) == (row,)

    decided = replace(pivot(T0, hit=None), is_pivot=False, decided_ms=T0 + DAY)
    assert store.decide_pivot_rows([decided]) == 1
    flipped = replace(decided, is_pivot=True, decided_ms=T0 + 2 * DAY)
    assert store.decide_pivot_rows([flipped]) == 0
    assert store.pivot_rows(T0, T0 + 1, "high") == (
        replace(row, is_pivot=False, decided_ms=T0 + DAY),
    )
    assert store.pivot_rows(T0, T0 + 1, "low") == ()
    assert store.decide_pivot_rows([]) == 0
    assert store.insert_pivot_rows([]) == 0
    with pytest.raises(ValueError, match="已决"):
        store.decide_pivot_rows([row])


def test_combo_stats_by_week(store: P4Store) -> None:
    stat = ComboStat(T0, "X2+X5", "low", 40, 20, 0.5, 0.35, 1.4, 0.02, True, False, 1, None)
    none = ComboStat(T0, "X2+X8", "high", 0, 0, None, None, None, None, False, False, -1, None)
    assert store.upsert_combo_stats([stat, none]) == 2
    assert store.upsert_combo_stats([replace(stat, active=True, streak=2, activated_ms=T0)]) == 1
    assert store.combo_stats(T0) == (none, replace(stat, active=True, streak=2, activated_ms=T0))
    assert store.latest_combo_week(T0 - 1) is None
    assert store.latest_combo_week(T0 + DAY) == T0


# ---------------------------------------------------------------- 哨兵事后表现
def event(eid: str, ts_ms: int, *, source: str = "live") -> OutcomeEvent:
    return OutcomeEvent(eid, "box_breakout", "s-1", "structure", 1, "warn", ts_ms, None, source)  # type: ignore[arg-type]


def outcome(eid: str, window_h: int = 4) -> Outcome:
    return Outcome(eid, window_h, 1.0, 2.0, -0.5, 100.0, 16, 16, T0 + DAY)


def test_events_register_once_and_pending_shrinks(store: P4Store) -> None:
    events = [event("a", T0), event("b", T0 + HOUR), event("c", T0 + 2 * HOUR)]
    assert store.register_events(events) == 3
    assert store.register_events([replace(events[0], price=1.0)]) == 0
    assert store.outcome_events(T0, T0 + 2 * HOUR) == tuple(events[:2])
    assert store.pending_events(4, T0 + HOUR) == tuple(events[:2])

    assert store.insert_outcomes([outcome("a")]) == 1
    assert store.insert_outcomes([replace(outcome("a"), ret_pct=9.0)]) == 0
    assert store.insert_giveups([Giveup("b", 4, "no_price", T0 + DAY)]) == 1
    assert store.insert_giveups([Giveup("b", 4, "late", T0 + 2 * DAY)]) == 0
    assert store.pending_events(4, T0 + DAY) == (events[2],)
    assert store.pending_events(24, T0 + DAY) == tuple(events)  # 各窗口互不影响
    assert store.outcomes() == (outcome("a"),)
    assert store.giveups() == (Giveup("b", 4, "no_price", T0 + DAY),)
    assert store.insert_outcomes([]) == 0


def test_copies_outlive_the_p2_event_table(repo: MarketRepo, store: P4Store) -> None:
    store.register_events([event("a", T0)])
    repo.prune_before(T0 + 400 * DAY)
    repo.prune_sentinel_events(T0 + 400 * DAY)
    assert store.outcome_events(0, 2**60) == (event("a", T0),)


def test_replay_samples_carry_their_own_events(store: P4Store) -> None:
    replayed = event("r", T0, source="replay")
    pairs = [(replayed, outcome("r", 4)), (replayed, outcome("r", 24))]
    assert store.upsert_replay_outcomes(pairs) == 2
    assert store.upsert_replay_outcomes(pairs) == 2
    assert store.replay_outcomes() == ((replayed,), (outcome("r", 4), outcome("r", 24)))
    assert store.outcome_events(0, 2**60) == ()
    with pytest.raises(ValueError, match="线上"):
        store.register_events([replayed])
    with pytest.raises(ValueError, match="配对"):
        store.upsert_replay_outcomes([(event("r", T0), outcome("r"))])


def test_replacing_replay_samples_is_all_or_nothing(store: P4Store) -> None:
    """换一批长回放样本是一次事务：写到一半失败，旧的那批原样还在。"""
    old, new = event("old", T0, source="replay"), event("new", T0, source="replay")
    assert store.replace_replay_outcomes([(old, outcome("old", 4))]) == (0, 1)
    kept = store.replay_outcomes()

    broken = replace(outcome("new", 24), used=cast(int, object()))
    with pytest.raises(StorageError):
        store.replace_replay_outcomes([(new, outcome("new", 4)), (new, broken)])
    assert store.replay_outcomes() == kept
    with pytest.raises(ValueError, match="配对"):
        store.replace_replay_outcomes([(old, outcome("new", 4))])
    assert store.replay_outcomes() == kept

    pairs = [(new, outcome("new", 4)), (new, outcome("new", 24))]
    assert store.replace_replay_outcomes(pairs) == (1, 2)
    assert store.replay_outcomes() == ((new,), (outcome("new", 4), outcome("new", 24)))
