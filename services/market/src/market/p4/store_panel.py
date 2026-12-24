"""`P4Store` 里与因子面板、评分有关的方法。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from sqlalchemy import Connection, Row, and_, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from market.p4.models import FactorValueRow, ScoreValueRow, p4_table
from market.storage.db import Db
from quant.factors.spec import BaselineSample, FactorValue, Origin
from quant.scorer.model import BandCode
from quant.scorer.score import Contribution
from quant.series import is_official

__all__ = ["PanelRepo", "ScoreRecord", "ScoreRole", "ScoreSource"]

_log = get_logger(__name__)
_F: Final = p4_table(FactorValueRow)
_S: Final = p4_table(ScoreValueRow)
_LIVE: Final[Origin] = "live"

ScoreRole = Literal["live", "shadow"]
ScoreSource = Literal["live", "replay"]
"""live：线上当时算的；replay：事后用新版本重算历史，页面上与真实线上记录分开标注。"""


@dataclass(frozen=True, slots=True)
class ScoreRecord:
    """`p4_score_values` 的一行。

    Attributes:
        ts_ms / scorer_version / config_hash / source: 主键（另加绑定的标的）。
        role: 写入时这个版本是线上还是影子。
        official: 是否正式格。
        score / band: 覆盖率不够时两者同为 None。
        coverage / core_coverage: 0–1。
        contributions: 全部权重大于 0 的因子，含被剔除的。
        created_ms: 写入时刻。
    """

    ts_ms: int
    scorer_version: str
    config_hash: str
    source: ScoreSource
    role: ScoreRole
    official: bool
    score: int | None
    band: BandCode | None
    coverage: float
    core_coverage: float
    contributions: tuple[Contribution, ...]
    created_ms: int


def _factor(row: Row[Any]) -> FactorValue:
    return FactorValue(
        factor_id=row.factor_id, version=row.version, ts_ms=row.ts_ms, official=bool(row.official),
        raw=row.raw, cat=row.cat, norm=row.norm, coverage=row.coverage, baseline_n=row.baseline_n,
        seed_share=row.seed_share, reason=row.reason, as_of_ms=row.as_of_ms,
    )  # fmt: skip


def _score(row: Row[Any]) -> ScoreRecord:
    contributions = tuple(Contribution(**item) for item in json.loads(row.contributions_json))
    return ScoreRecord(
        ts_ms=row.ts_ms, scorer_version=row.scorer_version, config_hash=row.config_hash,
        source=row.source, role=row.role, official=bool(row.official), score=row.score,
        band=row.band, coverage=row.coverage, core_coverage=row.core_coverage,
        contributions=contributions, created_ms=row.created_ms,
    )  # fmt: skip


class PanelRepo:
    """因子面板与评分。`samples` 让本类满足 `quant.factors.panel.BaselineSource`。"""

    _db: Db
    symbol: str

    # ------------------------------------------------------------ 因子
    def upsert_factor_values(self, values: Sequence[FactorValue], origin: Origin) -> int:
        """写入面板单元，返回实际写入（新增或改写）的行数。

        线上算过的格谁也不改写，包括线上自己：因子集换版时一格要补上新因子，已经用来打过分的那些
        取值必须原样留着（事后重算可能用到修订过的 K 线、多出来的基线样本，逐值未必相同）。
        `seed` / `replay` 的旧值可以被改写，`live` 覆盖它们。

        Raises:
            ValueError: `official` 与 `ts_ms` 对不上。
        """
        for value in values:
            if value.official != is_official(value.ts_ms):
                raise ValueError(f"{value.factor_id}: official 与 ts_ms 不符: {value.ts_ms}")
        rows = [{"symbol": self.symbol, "origin": origin, **asdict(v)} for v in values]
        if not rows:
            return 0
        insert = sqlite_insert(_F)
        stmt = insert.on_conflict_do_update(
            index_elements=[c.name for c in _F.primary_key],
            set_={c.name: insert.excluded[c.name] for c in _F.columns if not c.primary_key},
            where=_F.c.origin != _LIVE,
        )

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, row).rowcount) for row in rows)

        written = self._db.write("p4_upsert_factor_values", run)
        if written < len(rows):
            _log.info("p4_factor_values_kept_live", origin=origin, offered=len(rows),
                      written=written)  # fmt: skip
        return written

    def factor_row(self, ts_ms: int) -> tuple[FactorValue, ...]:
        """某一格上已落库的全部因子取值，按 `(factor_id, version)` 升序；没有为空。"""
        # 不让 SQL 排序：主键以 factor_id 打头，SQLite 会为了省一次排序去扫这个币种的全部行
        stmt = select(_F).where(_F.c.symbol == self.symbol, _F.c.ts_ms == ts_ms)
        rows = self._db.read("p4_factor_row", lambda conn: list(conn.execute(stmt)))
        return tuple(sorted(map(_factor, rows), key=lambda v: (v.factor_id, v.version)))

    def factor_series(
        self, factor_id: str, version: int, start_ms: int, end_ms: int, *, official_only: bool
    ) -> tuple[FactorValue, ...]:
        """一个因子在 `ts_ms ∈ (start_ms, end_ms]` 的取值，升序。"""
        where = [
            _F.c.symbol == self.symbol, _F.c.factor_id == factor_id, _F.c.version == version,
            _F.c.ts_ms > start_ms, _F.c.ts_ms <= end_ms,
        ]  # fmt: skip
        if official_only:
            where.append(_F.c.official.is_(True))
        stmt = select(_F).where(and_(*where)).order_by(_F.c.ts_ms)
        rows = self._db.read("p4_factor_series", lambda conn: list(conn.execute(stmt)))
        return tuple(_factor(row) for row in rows)

    def latest_factor_ts(self) -> int | None:
        """最近一格**线上**算过的面板时刻；还没有为 None。"""
        stmt = select(func.max(_F.c.ts_ms)).where(_F.c.symbol == self.symbol, _F.c.origin == _LIVE)
        found = self._db.read("p4_latest_factor_ts", lambda conn: conn.execute(stmt).scalar_one())
        return None if found is None else int(found)

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> tuple[BaselineSample, ...]:
        """标准化基线：`ts_ms ∈ (start_ms, end_ms)`、正式格、`raw` 非空，升序。

        主键里没有 origin，同一格只会有一行；写入规则保证那一行线上优先。
        """
        stmt = (
            select(_F.c.ts_ms, _F.c.raw, _F.c.origin)
            .where(
                _F.c.symbol == self.symbol, _F.c.factor_id == factor_id, _F.c.version == version,
                _F.c.ts_ms > start_ms, _F.c.ts_ms < end_ms,
                _F.c.official.is_(True), _F.c.raw.is_not(None),
            )
            .order_by(_F.c.ts_ms)
        )  # fmt: skip
        rows = self._db.read("p4_baseline_samples", lambda conn: list(conn.execute(stmt)))
        return tuple(BaselineSample(row.ts_ms, row.raw, row.origin) for row in rows)

    # ------------------------------------------------------------ 评分
    def insert_scores(self, records: Sequence[ScoreRecord]) -> int:
        """追加评分，返回新写入的行数。已存在的行原样保留（忽略并记日志），绝不改写。"""
        rows = [
            {
                **{k: v for k, v in asdict(r).items() if k != "contributions"},
                "symbol": self.symbol,
                "contributions_json": json.dumps(
                    [asdict(c) for c in r.contributions], ensure_ascii=False, allow_nan=False
                ),
            }
            for r in records
        ]
        if not rows:
            return 0
        stmt = sqlite_insert(_S).on_conflict_do_nothing()

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, row).rowcount) for row in rows)

        inserted = self._db.write("p4_insert_scores", run)
        if inserted < len(rows):
            _log.warning("p4_score_rewrite_ignored", offered=len(rows), inserted=inserted,
                         ts_ms=sorted({r.ts_ms for r in records})[:5])  # fmt: skip
        return inserted

    def scores(
        self,
        start_ms: int,
        end_ms: int,
        *,
        scorer_version: str | None = None,
        source: ScoreSource | None = None,
    ) -> tuple[ScoreRecord, ...]:
        """`ts_ms ∈ (start_ms, end_ms]` 的评分，按 `(ts_ms, scorer_version, config_hash)` 升序。"""
        where = [_S.c.symbol == self.symbol, _S.c.ts_ms > start_ms, _S.c.ts_ms <= end_ms]
        if scorer_version is not None:
            where.append(_S.c.scorer_version == scorer_version)
        if source is not None:
            where.append(_S.c.source == source)
        order = (_S.c.ts_ms, _S.c.scorer_version, _S.c.config_hash, _S.c.source)
        stmt = select(_S).where(and_(*where)).order_by(*order)
        rows = self._db.read("p4_scores", lambda conn: list(conn.execute(stmt)))
        return tuple(_score(row) for row in rows)
