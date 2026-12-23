"""`P4Store` 里与哨兵事后表现有关的方法。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final

from sqlalchemy import Connection, Row, and_, delete, exists, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from market.p4.models import (
    OutcomeEventRow,
    OutcomeGiveupRow,
    ReplayOutcomeRow,
    SentinelOutcomeRow,
    p4_table,
)
from market.storage.db import Db, upsert
from quant.outcomes import Outcome, OutcomeEvent, OutcomeSource

__all__ = ["Giveup", "OutcomesRepo"]

_log = get_logger(__name__)
_E: Final = p4_table(OutcomeEventRow)
_O: Final = p4_table(SentinelOutcomeRow)
_G: Final = p4_table(OutcomeGiveupRow)
_R: Final = p4_table(ReplayOutcomeRow)


@dataclass(frozen=True, slots=True)
class Giveup:
    """一条（事件，窗口）的放弃记录。

    Attributes:
        reason: 放弃原因，如 "no_price" / "low_coverage"。
        at_ms: 放弃的时刻。
    """

    event_id: str
    window_h: int
    reason: str
    at_ms: int


def _event(row: Row[Any], source: OutcomeSource) -> OutcomeEvent:
    return OutcomeEvent(
        event_id=row.event_id, rule_id=row.rule_id, rule_version=row.rule_version, cat=row.cat,
        dir=row.dir, severity=row.severity, ts_ms=row.ts_ms, price=row.price, source=source,
    )  # fmt: skip


def _outcome(row: Row[Any]) -> Outcome:
    return Outcome(row.event_id, row.window_h, row.ret_pct, row.mfe_pct, row.mae_pct, row.entry_px,
                   row.used, row.expected, row.filled_ms)  # fmt: skip


def _without_source(event: OutcomeEvent) -> dict[str, object]:
    return {key: value for key, value in asdict(event).items() if key != "source"}


def _replay_rows(items: Sequence[tuple[OutcomeEvent, Outcome]]) -> list[dict[str, Any]]:
    """配对的回放样本 → 表的行。

    Raises:
        ValueError: 事件不是 `source="replay"`，或事件与结果的 id 对不上。
    """
    for event, outcome in items:
        if event.source != "replay" or event.event_id != outcome.event_id:
            raise ValueError(f"不是配对的回放样本: {event.event_id} / {outcome.event_id}")
    return [{**_without_source(event), **asdict(outcome)} for event, outcome in items]


class OutcomesRepo:
    """事件副本、回填结果、放弃记录、长回放样本。"""

    _db: Db

    def _insert_new(self, op: str, table: Any, rows: Sequence[dict[str, Any]]) -> int:
        """主键已存在的行忽略，返回新写入的行数。"""
        if not rows:
            return 0
        stmt = sqlite_insert(table).on_conflict_do_nothing()

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, row).rowcount) for row in rows)

        inserted = self._db.write(op, run)
        _log.debug("p4_outcome_rows_stored", op=op, offered=len(rows), inserted=inserted)
        return inserted

    def register_events(self, events: Sequence[OutcomeEvent]) -> int:
        """登记线上事件（幂等，先写入的为准），返回新登记的条数。

        Raises:
            ValueError: 混进了 `source="replay"` 的事件（回放样本走 `upsert_replay_outcomes`）。
        """
        if any(event.source != "live" for event in events):
            raise ValueError("p4_outcome_events 只登记线上事件")
        rows = [_without_source(event) for event in events]
        return self._insert_new("p4_register_events", _E, rows)

    def outcome_events(self, start_ms: int, end_ms: int) -> tuple[OutcomeEvent, ...]:
        """`ts_ms ∈ [start_ms, end_ms)` 的登记事件，按 `(ts_ms, event_id)` 升序。"""
        stmt = (
            select(_E)
            .where(_E.c.ts_ms >= start_ms, _E.c.ts_ms < end_ms)
            .order_by(_E.c.ts_ms, _E.c.event_id)
        )
        rows = self._db.read("p4_outcome_events", lambda conn: list(conn.execute(stmt)))
        return tuple(_event(row, "live") for row in rows)

    def pending_events(self, window_h: int, until_ms: int) -> tuple[OutcomeEvent, ...]:
        """某个窗口还没回填、也没放弃的事件，触发时刻 `≤ until_ms`，按触发时刻升序。

        `until_ms` 取「现在 − 窗口 − 结算延迟」，返回的就是已经到期、该回填的那些。
        """

        def settled(table: Any) -> Any:
            return exists().where(
                and_(table.c.event_id == _E.c.event_id, table.c.window_h == window_h)
            )

        stmt = (
            select(_E)
            .where(_E.c.ts_ms <= until_ms, ~settled(_O), ~settled(_G))
            .order_by(_E.c.ts_ms, _E.c.event_id)
        )
        rows = self._db.read("p4_pending_events", lambda conn: list(conn.execute(stmt)))
        return tuple(_event(row, "live") for row in rows)

    def insert_outcomes(self, outcomes: Sequence[Outcome]) -> int:
        """写入回填结果（已回填过的忽略），返回新写入的条数。"""
        return self._insert_new("p4_insert_outcomes", _O, [asdict(item) for item in outcomes])

    def outcomes(self) -> tuple[Outcome, ...]:
        """全部线上回填结果，按 `(event_id, window_h)` 升序。"""
        stmt = select(_O).order_by(_O.c.event_id, _O.c.window_h)
        rows = self._db.read("p4_outcomes", lambda conn: list(conn.execute(stmt)))
        return tuple(_outcome(row) for row in rows)

    def insert_giveups(self, giveups: Sequence[Giveup]) -> int:
        """记录放弃（每个事件每个窗口只记一次），返回新写入的条数。"""
        return self._insert_new("p4_insert_giveups", _G, [asdict(item) for item in giveups])

    def giveups(self) -> tuple[Giveup, ...]:
        """全部放弃记录，按 `(event_id, window_h)` 升序。"""
        stmt = select(_G).order_by(_G.c.event_id, _G.c.window_h)
        rows = self._db.read("p4_giveups", lambda conn: list(conn.execute(stmt)))
        return tuple(Giveup(r.event_id, r.window_h, r.reason, r.at_ms) for r in rows)

    def upsert_replay_outcomes(self, items: Sequence[tuple[OutcomeEvent, Outcome]]) -> int:
        """导入长回放样本（同一主键覆盖），返回写入行数。

        Raises:
            ValueError: 事件不是 `source="replay"`，或事件与结果的 id 对不上。
        """
        rows = _replay_rows(items)
        return self._db.write("p4_upsert_replay_outcomes", lambda conn: upsert(conn, _R, rows))

    def replace_replay_outcomes(
        self, items: Sequence[tuple[OutcomeEvent, Outcome]]
    ) -> tuple[int, int]:
        """用这一批整份替换长回放样本，返回（删除行数, 写入行数）。

        删与写在同一个事务里：中途失败时旧样本原样保留，页面不会出现「旧的没了、新的没来」。

        Raises:
            ValueError: 事件不是 `source="replay"`，或事件与结果的 id 对不上（什么都没动）。
            StorageError: 写库失败，已回滚。
        """
        rows = _replay_rows(items)

        def run(conn: Connection) -> tuple[int, int]:
            return int(conn.execute(delete(_R)).rowcount), upsert(conn, _R, rows)

        deleted, written = self._db.write("p4_replace_replay_outcomes", run)
        _log.info("p4_replay_outcomes_replaced", deleted=deleted, written=written)
        return deleted, written

    def replay_outcomes(self) -> tuple[tuple[OutcomeEvent, ...], tuple[Outcome, ...]]:
        """全部长回放样本：`(去重后的事件, 各窗口结果)`，可直接传给 `quant.outcomes.aggregate`。"""
        stmt = select(_R).order_by(_R.c.ts_ms, _R.c.event_id, _R.c.window_h)
        rows = self._db.read("p4_replay_outcomes", lambda conn: list(conn.execute(stmt)))
        events = {row.event_id: _event(row, "replay") for row in rows}
        return tuple(events.values()), tuple(_outcome(row) for row in rows)
