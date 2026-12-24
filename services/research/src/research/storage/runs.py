"""运行登记的仓储。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from sqlalchemy import Connection, Engine, func, select, update

from common.logging import get_logger
from research.errors import StorageError
from research.storage._db import Db, table_of
from research.storage.models import RunRow

__all__ = ["RunKind", "RunRecord", "RunRepo"]

_log = get_logger(__name__)
_R: Final = table_of(RunRow)

RunKind = Literal["panel", "factors", "events", "fit", "eval", "pivots", "evidence", "diff"]
"""运行种类，与子命令一一对应；最后两个是独立模块 `research.evidence` 与 `research.scorer_diff`。"""


@dataclass(frozen=True, slots=True)
class RunRecord:
    """一次运行的登记（`r_runs` 的一行）。

    Attributes:
        run_id: 运行标识，也是产物目录名；形如 "<kind>-<UTC 时刻>-<data_hash 前 8 位>"。
        kind: 运行种类。
        started_ms / finished_ms: 起止时刻；未完成为 None。
        code_rev: 代码版本；取不到时为 "unknown"，不许留空。
        data_hash: 本次用到的数据的哈希。
        params_json: 参数的规范 JSON。
        n_hypotheses: 本次检验的假设个数 K；与检验无关的运行为 0。
        holdout_unsealed: 是否读过封存留出集。
        summary_json: 结果摘要的规范 JSON；未完成为 None。
    """

    run_id: str
    kind: RunKind
    started_ms: int
    finished_ms: int | None
    code_rev: str
    data_hash: str
    params_json: str
    n_hypotheses: int
    holdout_unsealed: bool
    summary_json: str | None


def _find(conn: Connection, run_id: str) -> RunRecord | None:
    row: Any = conn.execute(select(_R).where(_R.c.run_id == run_id)).mappings().one_or_none()
    return None if row is None else RunRecord(**row)


class RunRepo:
    """`r_runs`，只追加；除了补上完成信息，已有行不许改写。"""

    def __init__(self, engine: Engine) -> None:
        self._db = Db(engine)

    def start(self, record: RunRecord) -> None:
        """登记一次开始的运行（`finished_ms` / `summary_json` 必须为 None）。

        读留出集之前就要登记：中途失败也算开过封。

        Raises:
            StorageError: `run_id` 已存在或写库失败。
        """
        if record.finished_ms is not None or record.summary_json is not None:
            raise StorageError(f"登记开始时必须是未完成的运行: {record.run_id}")

        def run(conn: Connection) -> None:
            if _find(conn, record.run_id) is not None:
                raise StorageError(f"运行已存在，登记只追加不覆盖: {record.run_id}")
            conn.execute(_R.insert(), asdict(record))

        self._db.write("start_run", run)
        _log.info(
            "run_started",
            run_id=record.run_id,
            kind=record.kind,
            data_hash=record.data_hash,
            holdout_unsealed=record.holdout_unsealed,
        )

    def finish(self, run_id: str, finished_ms: int, n_hypotheses: int, summary_json: str) -> None:
        """补上完成信息。

        Raises:
            StorageError: 运行不存在、已经完成或写库失败。
        """

        def run(conn: Connection) -> None:
            current = _find(conn, run_id)
            if current is None:
                raise StorageError(f"运行不存在: {run_id}")
            if current.finished_ms is not None:
                raise StorageError(f"运行已经完成，不许改写: {run_id}")
            conn.execute(
                update(_R)
                .where(_R.c.run_id == run_id, _R.c.finished_ms.is_(None))
                .values(
                    finished_ms=finished_ms, n_hypotheses=n_hypotheses, summary_json=summary_json
                )
            )

        self._db.write("finish_run", run)
        _log.info("run_finished", run_id=run_id, n_hypotheses=n_hypotheses)

    def get(self, run_id: str) -> RunRecord | None:
        """按 id 取登记；不存在为 None。"""
        return self._db.read("get_run", lambda conn: _find(conn, run_id))

    def holdout_opens(self, data_hash: str | None = None) -> int:
        """留出集被查看过的次数（`holdout_unsealed=true` 的行数，含未完成的）。

        Args:
            data_hash: 只数这份数据上的；None 数全部。
        """
        stmt = select(func.count()).select_from(_R).where(_R.c.holdout_unsealed.is_(True))
        if data_hash is not None:
            stmt = stmt.where(_R.c.data_hash == data_hash)
        return int(self._db.read("holdout_opens", lambda conn: conn.execute(stmt).scalar_one()))
