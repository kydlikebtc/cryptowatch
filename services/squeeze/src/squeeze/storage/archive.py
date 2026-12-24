"""留存的原始数据：每轮的全市场价格、按间隔留下的打分输入，以及由它们算出的同期基准。

内容是 JSON 压缩后存放：同一批合约的字段名与代号高度重复，压缩后只有原文的几分之一。浮点数按最短
可还原形式写出，读回来逐位相同。
"""

from __future__ import annotations

import json
import zlib
from collections.abc import Iterator, Mapping
from dataclasses import asdict
from typing import Any, Final, cast

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased, sessionmaker

from common.logging import get_logger
from contract import Exchange
from squeeze.storage.errors import StorageError
from squeeze.storage.models import OutcomeRow, RoundPricesRow, ScoreInputsRow, SignalRow
from squeeze.storage.records import (
    ArchiveReport,
    Benchmark,
    BenchmarkGap,
    RoundPrices,
    ScoreInputs,
)

__all__ = ["ArchiveRepo", "benchmark_of", "pack", "unpack"]

_log = get_logger(__name__)
_LEVEL: Final = 9


def pack(content: Mapping[str, Any]) -> bytes:
    """压缩成留存格式。"""
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return zlib.compress(text.encode(), _LEVEL)


def unpack(payload: bytes) -> dict[str, Any]:
    """还原留存的内容。

    Raises:
        ValueError: 内容损坏。
    """
    try:
        content = json.loads(zlib.decompress(payload))
    except (zlib.error, ValueError) as exc:
        raise ValueError(f"留存内容损坏: {type(exc).__name__}") from exc
    if not isinstance(content, dict):
        raise ValueError("留存内容不是对象")
    return content


def benchmark_of(row: OutcomeRow) -> Benchmark:
    return Benchmark(row.btc_ret_pct, row.peers_ret_pct, row.peers_n)


def _to_prices(row: RoundPricesRow) -> RoundPrices:
    """还原一轮的价格。

    Raises:
        ValueError: 内容损坏或缺字段。
    """
    content = unpack(row.payload)
    try:
        return RoundPrices(
            exchange=cast("Exchange", row.exchange),
            at_ms=row.at_ms,
            prices=content["prices"],
            scanned=tuple(content["scanned"]),
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"留存内容缺字段: {type(exc).__name__}") from exc


class ArchiveRepo:
    """留存数据的读写；经 `SqueezeRepo.archive` 使用。"""

    def __init__(self, session: sessionmaker[Session]) -> None:
        self._session = session

    # ------------------------------------------------------------ 每轮价格

    def save_prices(self, snapshot: RoundPrices) -> None:
        """写入一轮的价格；同一所同一时刻已有时覆盖。"""
        row = RoundPricesRow(
            exchange=snapshot.exchange,
            at_ms=snapshot.at_ms,
            contracts=len(snapshot.prices),
            payload=pack(
                {
                    "prices": dict(sorted(snapshot.prices.items())),
                    "scanned": sorted(snapshot.scanned),
                }
            ),
        )
        with self._session.begin() as session:
            session.merge(row)

    def prices_near(self, exchange: str, at_ms: int, tolerance_ms: int) -> RoundPrices | None:
        """离 `at_ms` 最近、相差不超过 `tolerance_ms` 的那一轮；一样近取较早的。

        Raises:
            ValueError: 留存内容损坏。
        """
        stmt = (
            select(RoundPricesRow)
            .where(
                RoundPricesRow.exchange == exchange,
                RoundPricesRow.at_ms.between(at_ms - tolerance_ms, at_ms + tolerance_ms),
            )
            .order_by(func.abs(RoundPricesRow.at_ms - at_ms), RoundPricesRow.at_ms)
            .limit(1)
        )
        with self._session() as session:
            row = session.scalars(stmt).first()
        return None if row is None else _to_prices(row)

    # ------------------------------------------------------------ 打分输入

    def save_inputs(self, inputs: ScoreInputs) -> None:
        """写入一份打分输入；同一所同一时刻已有时覆盖。"""
        with self._session.begin() as session:
            session.merge(ScoreInputsRow(**asdict(inputs)))

    def last_inputs_ms(self, exchange: str) -> int | None:
        """该所最近一份打分输入的时刻；没有过为 None。"""
        stmt = select(func.max(ScoreInputsRow.at_ms)).where(ScoreInputsRow.exchange == exchange)
        with self._session() as session:
            return session.scalar(stmt)

    def inputs_times(self, since_ms: int) -> tuple[int, ...]:
        """`since_ms` 起有打分输入的时刻，升序去重。"""
        stmt = select(ScoreInputsRow.at_ms).where(ScoreInputsRow.at_ms >= since_ms).distinct()
        with self._session() as session:
            return tuple(sorted(session.scalars(stmt)))

    def inputs_since(self, since_ms: int) -> Iterator[ScoreInputs]:
        """`since_ms` 起的打分输入，按时刻、交易所升序；逐份读出，不一次装进内存。"""
        keys = (
            select(ScoreInputsRow.exchange, ScoreInputsRow.at_ms)
            .where(ScoreInputsRow.at_ms >= since_ms)
            .order_by(ScoreInputsRow.at_ms, ScoreInputsRow.exchange)
        )
        with self._session() as session:
            found = [tuple(key) for key in session.execute(keys)]
        for key in found:
            with self._session() as session:
                row = session.get(ScoreInputsRow, key)
            if row is None:  # 读到一半被常驻服务按保留期清掉了
                continue
            yield ScoreInputs(
                exchange=cast("Exchange", row.exchange),
                at_ms=row.at_ms,
                rule_version=row.rule_version,
                contracts=row.contracts,
                payload=row.payload,
            )

    # ------------------------------------------------------------ 同期基准

    def benchmark_gaps(self) -> tuple[BenchmarkGap, ...]:
        """已回填但缺任何一种同期基准的归因，按触发时刻、信号、窗口升序。"""
        stmt = (
            select(SignalRow, OutcomeRow)
            .join(OutcomeRow, OutcomeRow.signal_id == SignalRow.id)
            .where(or_(OutcomeRow.btc_ret_pct.is_(None), OutcomeRow.peers_ret_pct.is_(None)))
            .order_by(SignalRow.triggered_ms, SignalRow.id, OutcomeRow.window_h)
        )
        with self._session() as session:
            return tuple(
                BenchmarkGap(
                    signal_id=signal.id,
                    exchange=cast("Exchange", signal.exchange),
                    triggered_ms=signal.triggered_ms,
                    window_h=outcome.window_h,
                    known=benchmark_of(outcome),
                )
                for signal, outcome in session.execute(stmt)
            )

    def fill_benchmark(self, signal_id: int, window_h: int, found: Benchmark) -> bool:
        """只填还空着的基准，已有的值不覆盖；有写入返回 True。

        Raises:
            StorageError: 写入失败。
        """
        mine = (OutcomeRow.signal_id == signal_id, OutcomeRow.window_h == window_h)
        steps = []
        if found.btc_ret_pct is not None:
            steps.append(
                update(OutcomeRow)
                .where(*mine, OutcomeRow.btc_ret_pct.is_(None))
                .values(btc_ret_pct=found.btc_ret_pct)
            )
        if found.peers_ret_pct is not None:
            steps.append(
                update(OutcomeRow)
                .where(*mine, OutcomeRow.peers_ret_pct.is_(None))
                .values(peers_ret_pct=found.peers_ret_pct, peers_n=found.peers_n)
            )
        try:
            with self._session.begin() as session:
                changed = [int(session.execute(s).rowcount) for s in steps]  # type: ignore[attr-defined]
        except SQLAlchemyError as exc:
            _log.exception("benchmark_save_failed", signal_id=signal_id, window_h=window_h)
            raise StorageError(
                f"写入同期基准失败（信号 {signal_id}，窗口 {window_h}h）: {type(exc).__name__}"
            ) from exc
        return any(changed)

    # ------------------------------------------------------------ 保留期

    def prune(self, *, inputs_before_ms: int, prices_before_ms: int) -> ArchiveReport:
        """清理过期的留存。

        价格先稀疏、后删除：过了 `prices_before_ms` 只留与打分输入同一时刻的那些（重打分要用它算
        之后的涨跌），打分输入过期时一起删。

        Raises:
            StorageError: 删除失败（事务已回滚）。
        """
        inputs = aliased(ScoreInputsRow)
        paired = exists().where(
            inputs.exchange == RoundPricesRow.exchange, inputs.at_ms == RoundPricesRow.at_ms
        )
        steps = (
            delete(ScoreInputsRow).where(ScoreInputsRow.at_ms < inputs_before_ms),
            delete(RoundPricesRow).where(RoundPricesRow.at_ms < prices_before_ms, ~paired),
        )
        try:
            with self._session.begin() as session:
                gone_inputs, gone_prices = (
                    int(session.execute(step).rowcount)  # type: ignore[attr-defined]
                    for step in steps
                )
        except SQLAlchemyError as exc:
            _log.exception("archive_prune_failed", inputs_before_ms=inputs_before_ms)
            raise StorageError(f"留存清理失败: {type(exc).__name__}") from exc
        report = ArchiveReport(inputs=gone_inputs, prices=gone_prices)
        _log.info(
            "archive_pruned",
            inputs_before_ms=inputs_before_ms,
            prices_before_ms=prices_before_ms,
            **asdict(report),
        )
        return report
