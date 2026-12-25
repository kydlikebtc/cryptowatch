"""SQLAlchemy 仓储：业务代码只通过 `SqueezeRepo` 读写数据库。

同步 Session + SQLite：每个方法一个短事务。扫描进程是单任务循环，库操作都是毫秒级，
在事件循环里直接调用（不另开线程）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import cast

from sqlalchemy import Engine, Select, delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from common.logging import get_logger
from contract import Exchange, SqueezeCandidate, StageCode
from squeeze.renames import current_sym
from squeeze.storage.archive import ArchiveRepo, benchmark_of
from squeeze.storage.errors import StorageError
from squeeze.storage.models import (
    CandidateRow,
    GiveUpRow,
    OutcomeRow,
    RunRow,
    SignalRow,
    StageSpellRow,
)
from squeeze.storage.records import (
    OutcomeValues,
    PruneReport,
    RunRecord,
    SignalDraft,
    SignalKey,
    StageSpell,
    StoredSignal,
)

_log = get_logger(__name__)


def _to_stored(row: SignalRow, outcomes: Sequence[OutcomeRow]) -> StoredSignal:
    return StoredSignal(
        id=row.id,
        exchange=cast("Exchange", row.exchange),
        sym=current_sym(row.sym),
        inst_id=row.inst_id,
        stage_code=cast("StageCode", row.stage_code),
        score=row.score,
        price=row.price,
        triggered_ms=row.triggered_ms,
        outcomes=tuple(
            (
                o.window_h,
                OutcomeValues(o.ret_pct, o.mfe_pct, o.mae_pct, o.filled_ms, benchmark_of(o)),
            )
            for o in sorted(outcomes, key=lambda o: o.window_h)
        ),
        prev_stage_code=cast("StageCode | None", row.prev_stage_code),
    )


class SqueezeRepo:
    """妖币雷达的仓储。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._session = sessionmaker(engine, expire_on_commit=False)
        self.archive = ArchiveRepo(self._session)
        """留存的打分输入、每轮价格与同期基准。"""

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
                prev_stage_code=d.prev_stage_code,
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

    def _load_signals(self, stmt: Select[SignalRow]) -> tuple[StoredSignal, ...]:
        """执行一条选信号的语句，连同各自的归因结果一起返回，顺序同语句。

        归因用同一条语句做子查询，不拼一长串 id：按 90 天统计时会撞上 SQLite 的参数个数上限。
        """
        ids = stmt.with_only_columns(SignalRow.id)
        outcomes: dict[int, list[OutcomeRow]] = {}
        with self._session() as session:
            rows = session.scalars(stmt).all()
            if rows:
                for o in session.scalars(select(OutcomeRow).where(OutcomeRow.signal_id.in_(ids))):
                    outcomes.setdefault(o.signal_id, []).append(o)
        return tuple(_to_stored(r, outcomes.get(r.id, ())) for r in rows)

    def recent_signals(self, limit: int) -> tuple[StoredSignal, ...]:
        """最近 `limit` 条信号，按触发时间倒序（同刻按 id 倒序）。"""
        return self._load_signals(
            select(SignalRow)
            .order_by(SignalRow.triggered_ms.desc(), SignalRow.id.desc())
            .limit(limit)
        )

    def signals_since(
        self, since_ms: int, *, rule_version: str | None = None
    ) -> tuple[StoredSignal, ...]:
        """触发时刻 ≥ `since_ms` 的全部信号，按触发时间倒序；给了规则版本就只取那一版记下的。"""
        stmt = (
            select(SignalRow)
            .where(SignalRow.triggered_ms >= since_ms)
            .order_by(SignalRow.triggered_ms.desc(), SignalRow.id.desc())
        )
        if rule_version is not None:
            runs = select(RunRow.id).where(RunRow.rule_version == rule_version)
            stmt = stmt.where(SignalRow.run_id.in_(runs))
        return self._load_signals(stmt)

    def signal_snapshot(self, signal_id: int) -> str | None:
        """信号触发时冻结的候选快照 JSON。"""
        with self._session() as session:
            row = session.get(SignalRow, signal_id)
        return None if row is None else row.snapshot_json

    # ------------------------------------------------------------ stage_spells

    def stage_spells(self) -> tuple[StageSpell, ...]:
        """每个合约最近一次停留的阶段，按（交易所, 合约）排序。"""
        stmt = select(StageSpellRow).order_by(StageSpellRow.exchange, StageSpellRow.inst_id)
        with self._session() as session:
            rows = session.scalars(stmt).all()
        return tuple(
            StageSpell(
                exchange=cast("Exchange", row.exchange),
                inst_id=row.inst_id,
                stage_code=cast("StageCode", row.stage_code),
                entered_ms=row.entered_ms,
                last_seen_ms=row.last_seen_ms,
            )
            for row in rows
        )

    def save_stage_spells(self, spells: Sequence[StageSpell]) -> None:
        """按合约覆盖写入；没给到的合约原样不动。"""
        if not spells:
            return
        with self._session.begin() as session:
            # 先整表读进会话：之后逐行 merge 只比对内存，不再每行查一次库。
            known = session.scalars(select(StageSpellRow)).all()
            for spell in spells:
                session.merge(
                    StageSpellRow(
                        exchange=spell.exchange,
                        inst_id=spell.inst_id,
                        stage_code=spell.stage_code,
                        entered_ms=spell.entered_ms,
                        last_seen_ms=spell.last_seen_ms,
                    )
                )
        _log.debug("stage_spells_saved", written=len(spells), known=len(known))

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
            btc_ret_pct=values.benchmark.btc_ret_pct,
            peers_ret_pct=values.benchmark.peers_ret_pct,
            peers_n=values.benchmark.peers_n,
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
        """删除 `cutoff_ms` 之前触发的信号（连同归因与放弃标记）、不再被引用的旧扫描记录，
        以及之后再没见过的合约的阶段记录。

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
            delete(StageSpellRow).where(StageSpellRow.last_seen_ms < cutoff_ms),
        )
        try:
            with self._session.begin() as session:
                outcomes, give_ups, signals, runs, spells = (
                    int(session.execute(step).rowcount)  # type: ignore[attr-defined]
                    for step in steps
                )
        except SQLAlchemyError as exc:
            _log.exception("prune_failed", cutoff_ms=cutoff_ms)
            raise StorageError(f"保留期清理失败: {type(exc).__name__}") from exc
        report = PruneReport(
            runs=runs, signals=signals, outcomes=outcomes, give_ups=give_ups, spells=spells
        )
        _log.info("pruned", cutoff_ms=cutoff_ms, **asdict(report))
        return report
