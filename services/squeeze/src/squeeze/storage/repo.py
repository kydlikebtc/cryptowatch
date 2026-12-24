"""SQLAlchemy 仓储：业务代码只通过 `SqueezeRepo` 读写数据库。

同步 Session + SQLite：每个方法一个短事务。扫描进程是单任务循环，库操作都是毫秒级，
在事件循环里直接调用（不另开线程）。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import cast

from sqlalchemy import Engine, create_engine, delete, event, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from common.dbaccess import access_context, access_note, probe_write
from common.logging import get_logger
from contract import Exchange, SqueezeCandidate, StageCode
from squeeze.storage.models import (
    Base,
    CandidateRow,
    GiveUpRow,
    OutcomeRow,
    RunRow,
    SignalRow,
)
from squeeze.storage.records import (
    OutcomeValues,
    PruneReport,
    RunRecord,
    SignalDraft,
    SignalKey,
    StoredSignal,
)

_log = get_logger(__name__)


class StorageError(Exception):
    """数据库不可用或写入违反约束。"""


def _enable_sqlite_foreign_keys(dbapi_connection: object, _record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _enable_wal(engine: Engine) -> None:
    """切到 WAL（写进文件头，长期有效）；这条语句不能在事务里执行，所以走驱动的原始连接。

    WAL 库的每条连接空闲时也占着共享锁，恢复脚本才看得出服务还开着库。
    """
    with closing(engine.raw_connection()) as raw, closing(raw.cursor()) as cursor:
        cursor.execute("PRAGMA journal_mode=WAL")


def _prepare_or_dispose(engine: Engine) -> None:
    """切 WAL、建表并确认写得进；失败时不留打开着的连接。"""
    try:
        if engine.dialect.name == "sqlite":
            _enable_wal(engine)
        Base.metadata.create_all(engine)
        probe_write(engine)
    except BaseException:
        engine.dispose()
        raise


def create_db_engine(url: str) -> Engine:
    """建引擎并建表；SQLite 文件库会先建好父目录并打开外键约束。

    本服务没有只读的用法：库写不进就什么都发布不了，所以一律当场失败。

    Raises:
        StorageError: URL 非法、数据库打不开或写不进。
    """
    try:
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name() == "sqlite"
        if is_sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(parsed)
        if is_sqlite:
            event.listen(engine, "connect", _enable_sqlite_foreign_keys)
        _prepare_or_dispose(engine)
    except (SQLAlchemyError, sqlite3.Error, OSError) as exc:  # 切 WAL 走原始连接，报的是驱动异常
        kind = type(exc).__name__
        _log.exception("db_engine_failed", error=kind, **access_context(exc, url))
        raise StorageError(f"数据库初始化失败{access_note(exc)}: {kind}: {exc}") from exc
    _log.info("db_ready", backend=parsed.get_backend_name(), database=parsed.database)
    return engine


def _to_stored(row: SignalRow, outcomes: Sequence[OutcomeRow]) -> StoredSignal:
    return StoredSignal(
        id=row.id,
        exchange=cast("Exchange", row.exchange),
        sym=row.sym,
        inst_id=row.inst_id,
        stage_code=cast("StageCode", row.stage_code),
        score=row.score,
        price=row.price,
        triggered_ms=row.triggered_ms,
        outcomes=tuple(
            (o.window_h, OutcomeValues(o.ret_pct, o.mfe_pct, o.mae_pct, o.filled_ms))
            for o in sorted(outcomes, key=lambda o: o.window_h)
        ),
    )


class SqueezeRepo:
    """妖币雷达的仓储。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._session = sessionmaker(engine, expire_on_commit=False)

    def close(self) -> None:
        """释放连接池（进程退出或测试结束时调用）。"""
        self._engine.dispose()

    # ------------------------------------------------------------ runs

    def save_run(self, run: RunRecord) -> int:
        """写入一轮扫描记录，返回自增 id。"""
        row = RunRow(
            started_ms=run.started_ms,
            finished_ms=run.finished_ms,
            rule_version=run.rule_version,
            universe_binance=run.universe_binance,
            universe_okx=run.universe_okx,
            deep_binance=run.deep_binance,
            deep_okx=run.deep_okx,
            errors_json=json.dumps(run.errors, ensure_ascii=False),
        )
        with self._session.begin() as session:
            session.add(row)
            session.flush()
            run_id = row.id
        _log.debug("run_saved", run_id=run_id, errors=len(run.errors))
        return run_id

    def load_run(self, run_id: int) -> RunRecord | None:
        with self._session() as session:
            row = session.get(RunRow, run_id)
        if row is None:
            return None
        return RunRecord(
            started_ms=row.started_ms,
            finished_ms=row.finished_ms,
            rule_version=row.rule_version,
            universe_binance=row.universe_binance,
            universe_okx=row.universe_okx,
            deep_binance=row.deep_binance,
            deep_okx=row.deep_okx,
            errors=tuple(json.loads(row.errors_json)),
        )

    # ------------------------------------------------------------ candidates

    def replace_candidates(self, run_id: int, candidates: Sequence[SqueezeCandidate]) -> None:
        """用本轮候选整表替换（同一事务：读者要么看到上一轮，要么看到这一轮）。"""
        rows = [
            CandidateRow(
                exchange=c.exchange,
                inst_id=c.inst_id,
                run_id=run_id,
                position=position,
                sym=c.sym,
                stage_code=c.stage_code,
                squeeze_score=c.squeeze_score,
                snapshot_json=c.model_dump_json(),
            )
            for position, c in enumerate(candidates)
        ]
        with self._session.begin() as session:
            session.execute(delete(CandidateRow))
            session.add_all(rows)
        _log.debug("candidates_replaced", run_id=run_id, count=len(rows))

    def load_candidates(self) -> tuple[SqueezeCandidate, ...]:
        """最近一轮的候选，保持写入时的顺序。"""
        with self._session() as session:
            rows = session.scalars(select(CandidateRow).order_by(CandidateRow.position)).all()
        return tuple(SqueezeCandidate.model_validate_json(r.snapshot_json) for r in rows)

    # ------------------------------------------------------------ signals

    def insert_signals(self, run_id: int, drafts: Sequence[SignalDraft]) -> tuple[int, ...]:
        """写入信号，返回各自的 id（与入参同序）。"""
        rows = [
            SignalRow(
                run_id=run_id,
                exchange=d.exchange,
                sym=d.sym,
                inst_id=d.inst_id,
                stage_code=d.stage_code,
                score=d.score,
                price=d.price,
                triggered_ms=d.triggered_ms,
                snapshot_json=d.snapshot_json,
            )
            for d in drafts
        ]
        if not rows:
            return ()
        with self._session.begin() as session:
            session.add_all(rows)
            session.flush()
            ids = tuple(r.id for r in rows)
        _log.debug("signals_inserted", run_id=run_id, count=len(ids))
        return ids

    def latest_signal_ms(self, since_ms: int) -> dict[SignalKey, int]:
        """`since_ms` 之后每个去重键最近一次触发的时刻。"""
        stmt = (
            select(
                SignalRow.exchange,
                SignalRow.inst_id,
                SignalRow.stage_code,
                func.max(SignalRow.triggered_ms),
            )
            .where(SignalRow.triggered_ms >= since_ms)
            .group_by(SignalRow.exchange, SignalRow.inst_id, SignalRow.stage_code)
        )
        with self._session() as session:
            return {(ex, inst, stage): ts for ex, inst, stage, ts in session.execute(stmt)}

    def _load_signals(
        self, session: Session, rows: Sequence[SignalRow]
    ) -> tuple[StoredSignal, ...]:
        ids = [r.id for r in rows]
        outcomes: dict[int, list[OutcomeRow]] = {}
        if ids:
            stmt = select(OutcomeRow).where(OutcomeRow.signal_id.in_(ids))
            for outcome in session.scalars(stmt):
                outcomes.setdefault(outcome.signal_id, []).append(outcome)
        return tuple(_to_stored(r, outcomes.get(r.id, ())) for r in rows)

    def recent_signals(self, limit: int) -> tuple[StoredSignal, ...]:
        """最近 `limit` 条信号，按触发时间倒序（同刻按 id 倒序）。"""
        stmt = (
            select(SignalRow)
            .order_by(SignalRow.triggered_ms.desc(), SignalRow.id.desc())
            .limit(limit)
        )
        with self._session() as session:
            return self._load_signals(session, session.scalars(stmt).all())

    def signals_since(self, since_ms: int) -> tuple[StoredSignal, ...]:
        """触发时刻 ≥ `since_ms` 的全部信号，按触发时间倒序。"""
        stmt = (
            select(SignalRow)
            .where(SignalRow.triggered_ms >= since_ms)
            .order_by(SignalRow.triggered_ms.desc(), SignalRow.id.desc())
        )
        with self._session() as session:
            return self._load_signals(session, session.scalars(stmt).all())

    def signal_snapshot(self, signal_id: int) -> str | None:
        """信号触发时冻结的候选快照 JSON。"""
        with self._session() as session:
            row = session.get(SignalRow, signal_id)
        return None if row is None else row.snapshot_json

    # ------------------------------------------------------------ outcomes

    def save_outcome(self, signal_id: int, window_h: int, values: OutcomeValues) -> bool:
        """写入一个窗口的归因结果；该窗口已有结果时不覆盖并返回 False。

        Raises:
            StorageError: 信号不存在或写入失败。
        """
        exists = select(OutcomeRow.id).where(
            OutcomeRow.signal_id == signal_id, OutcomeRow.window_h == window_h
        )
        row = OutcomeRow(
            signal_id=signal_id,
            window_h=window_h,
            ret_pct=values.ret_pct,
            mfe_pct=values.mfe_pct,
            mae_pct=values.mae_pct,
            filled_ms=values.filled_ms,
        )
        try:
            with self._session.begin() as session:
                if session.execute(exists).first() is not None:
                    return False
                session.add(row)
        except SQLAlchemyError as exc:
            _log.exception("outcome_save_failed", signal_id=signal_id, window_h=window_h)
            raise StorageError(
                f"写入归因失败（信号 {signal_id}，窗口 {window_h}h）: {type(exc).__name__}"
            ) from exc
        return True

    # ------------------------------------------------------------ 放弃标记

    def mark_given_up(self, signal_id: int, window_h: int, *, at_ms: int) -> bool:
        """记下「该窗口已放弃回填」；已记过返回 False（据此保证放弃日志只打一次）。

        Raises:
            StorageError: 信号不存在或写入失败。
        """
        exists = select(GiveUpRow.id).where(
            GiveUpRow.signal_id == signal_id, GiveUpRow.window_h == window_h
        )
        try:
            with self._session.begin() as session:
                if session.execute(exists).first() is not None:
                    return False
                session.add(GiveUpRow(signal_id=signal_id, window_h=window_h, at_ms=at_ms))
        except SQLAlchemyError as exc:
            _log.exception("give_up_save_failed", signal_id=signal_id, window_h=window_h)
            raise StorageError(
                f"写入放弃标记失败（信号 {signal_id}，窗口 {window_h}h）: {type(exc).__name__}"
            ) from exc
        return True

    def given_up_windows(self, since_ms: int) -> frozenset[tuple[int, int]]:
        """触发时刻 ≥ `since_ms` 的信号里已放弃的 (signal_id, window_h)。"""
        stmt = (
            select(GiveUpRow.signal_id, GiveUpRow.window_h)
            .join(SignalRow, SignalRow.id == GiveUpRow.signal_id)
            .where(SignalRow.triggered_ms >= since_ms)
        )
        with self._session() as session:
            return frozenset((sid, window) for sid, window in session.execute(stmt))

    # ------------------------------------------------------------ 保留期

    def prune_before(self, cutoff_ms: int) -> PruneReport:
        """删除 `cutoff_ms` 之前触发的信号（连同归因与放弃标记）和不再被引用的旧扫描记录。

        同一事务；`candidates`（每轮整表替换）不动，仍被它或保留信号引用的 run 也不删。

        Raises:
            StorageError: 删除失败（事务已回滚）。
        """
        old_signals = select(SignalRow.id).where(SignalRow.triggered_ms < cutoff_ms)
        referenced = select(SignalRow.run_id).union(select(CandidateRow.run_id))
        steps = (
            delete(OutcomeRow).where(OutcomeRow.signal_id.in_(old_signals)),
            delete(GiveUpRow).where(GiveUpRow.signal_id.in_(old_signals)),
            delete(SignalRow).where(SignalRow.triggered_ms < cutoff_ms),
            delete(RunRow).where(RunRow.finished_ms < cutoff_ms, RunRow.id.not_in(referenced)),
        )
        try:
            with self._session.begin() as session:
                outcomes, give_ups, signals, runs = (
                    int(session.execute(step).rowcount)  # type: ignore[attr-defined]
                    for step in steps
                )
        except SQLAlchemyError as exc:
            _log.exception("prune_failed", cutoff_ms=cutoff_ms)
            raise StorageError(f"保留期清理失败: {type(exc).__name__}") from exc
        report = PruneReport(runs=runs, signals=signals, outcomes=outcomes, give_ups=give_ups)
        _log.info(
            "pruned",
            cutoff_ms=cutoff_ms,
            runs=runs,
            signals=signals,
            outcomes=outcomes,
            give_ups=give_ups,
        )
        return report
