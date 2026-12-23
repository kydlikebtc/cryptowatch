"""因子面板的仓储，同时充当标准化基线的来源。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from itertools import groupby
from typing import Any, Final

from sqlalchemy import ColumnElement, Connection, Engine, select

from quant.factors.panel import PanelRow
from quant.factors.spec import BaselineSample, FactorValue, Origin
from quant.series import OFFICIAL_STEP_MS, is_official
from research.errors import StorageError
from research.storage._db import Db, table_of, upsert
from research.storage.models import PanelMetaRow, PanelValueRow

__all__ = ["PanelBaseline", "PanelMeta", "PanelRepo"]

_M: Final = table_of(PanelMetaRow)
_V: Final = table_of(PanelValueRow)
_VALUE_COLUMNS: Final = tuple(c for c in _V.columns if c.name != "panel_id")


@dataclass(frozen=True, slots=True)
class PanelMeta:
    """一份面板的出处。

    Attributes:
        panel_id: 面板标识，如 "factors-v1-<data_hash 前 12 位>"。
        symbol: 标的。
        origin: "seed" 本库用长历史重算；"live" 线上导入。
        factor_set_version: 因子集版本。
        data_hash: 参与计算的数据的哈希（`quant.exchange.data_hash`）；线上导入的取清单里的值。
        from_ms / to_ms: 已算的正式格区间，两端都含。
        built_ms: 最近一次写入时刻。
    """

    panel_id: str
    symbol: str
    origin: Origin
    factor_set_version: str
    data_hash: str
    from_ms: int
    to_ms: int
    built_ms: int


def _identity(meta: PanelMeta) -> tuple[str, str, str, str]:
    """续算时不许变的部分；变了就是另一份面板。"""
    return (meta.symbol, meta.origin, meta.factor_set_version, meta.data_hash)


def _find_meta(conn: Connection, panel_id: str) -> PanelMeta | None:
    stmt = select(_M).where(_M.c.panel_id == panel_id)
    row: Any = conn.execute(stmt).mappings().one_or_none()
    return None if row is None else PanelMeta(**row)


def _require_meta(conn: Connection, panel_id: str) -> PanelMeta:
    meta = _find_meta(conn, panel_id)
    if meta is None:
        raise StorageError(f"面板不存在: {panel_id}")
    return meta


def _cell(panel_id: str, value: FactorValue) -> dict[str, Any]:
    fields = asdict(value)
    fields.pop("official")
    return {"panel_id": panel_id, **fields}


def _values(conn: Connection, *where: ColumnElement[bool]) -> list[FactorValue]:
    stmt = select(*_VALUE_COLUMNS).where(*where)
    rows: list[Any] = list(
        conn.execute(stmt.order_by(_V.c.ts_ms, _V.c.factor_id, _V.c.version)).mappings()
    )
    return [FactorValue(official=is_official(row["ts_ms"]), **row) for row in rows]


class PanelRepo:
    """`r_panel` / `r_panel_meta`。"""

    def __init__(self, engine: Engine) -> None:
        self._db = Db(engine)

    def save_meta(self, meta: PanelMeta) -> None:
        """新建或更新一份面板的出处。

        Raises:
            StorageError: 写库失败，或同名面板的 `data_hash` / 因子集版本与已有的不同。
        """

        def run(conn: Connection) -> None:
            existing = _find_meta(conn, meta.panel_id)
            if existing is not None and _identity(existing) != _identity(meta):
                raise StorageError(
                    f"面板 {meta.panel_id} 已存在，但标的、来源、因子集版本或数据哈希不同："
                    f"{_identity(existing)} → {_identity(meta)}；请换一个 panel_id"
                )
            upsert(conn, _M, [asdict(meta)])

        self._db.write("save_meta", run)

    def meta(self, panel_id: str) -> PanelMeta | None:
        """面板出处；不存在为 None。"""
        return self._db.read("panel_meta", lambda conn: _find_meta(conn, panel_id))

    def save_rows(self, panel_id: str, rows: Sequence[PanelRow]) -> int:
        """写入若干格，返回写入的单元数；同一单元重复写入以新值覆盖。

        Raises:
            StorageError: 写库失败，或 `save_meta` 还没写过。
        """

        def run(conn: Connection) -> int:
            meta = _require_meta(conn, panel_id)
            for row in rows:
                if (row.symbol, row.factor_set_version) != (meta.symbol, meta.factor_set_version):
                    raise StorageError(
                        f"面板 {panel_id} 属于 {meta.symbol} / {meta.factor_set_version}，"
                        f"不能写入 {row.symbol} / {row.factor_set_version} 的行"
                    )
            cells = [_cell(panel_id, value) for row in rows for value in row.values]
            return upsert(conn, _V, cells)

        return self._db.write("save_rows", run)

    def rows(self, panel_id: str, start_ms: int, end_ms: int) -> tuple[PanelRow, ...]:
        """`ts_ms ∈ [start_ms, end_ms]` 的面板行，按时刻升序；行内因子按 `factor_id` 升序。

        Raises:
            StorageError: 读库失败或面板不存在。
        """
        where = (_V.c.panel_id == panel_id, _V.c.ts_ms >= start_ms, _V.c.ts_ms <= end_ms)

        def run(conn: Connection) -> tuple[PanelRow, ...]:
            meta = _require_meta(conn, panel_id)
            grouped = groupby(_values(conn, *where), key=lambda value: value.ts_ms)
            return tuple(
                PanelRow(
                    meta.symbol, ts_ms, is_official(ts_ms), meta.factor_set_version, tuple(values)
                )
                for ts_ms, values in grouped
            )

        return self._db.read("panel_rows", run)

    def factor(
        self, panel_id: str, factor_id: str, start_ms: int, end_ms: int
    ) -> tuple[FactorValue, ...]:
        """一个因子在 `ts_ms ∈ [start_ms, end_ms]` 上的取值，按时刻升序，含缺数据的格。"""
        where = (
            _V.c.panel_id == panel_id,
            _V.c.factor_id == factor_id,
            _V.c.ts_ms >= start_ms,
            _V.c.ts_ms <= end_ms,
        )
        return self._db.read("panel_factor", lambda conn: tuple(_values(conn, *where)))

    def _official_raw(
        self, panel_id: str, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> list[tuple[int, float]]:
        """`ts_ms ∈ (start_ms, end_ms)` 内正式格的非空原始值（只给 `PanelBaseline` 用）。"""
        stmt = (
            select(_V.c.ts_ms, _V.c.raw)
            .where(
                _V.c.panel_id == panel_id,
                _V.c.factor_id == factor_id,
                _V.c.version == version,
                _V.c.ts_ms > start_ms,
                _V.c.ts_ms < end_ms,
                _V.c.ts_ms % OFFICIAL_STEP_MS == 0,
                _V.c.raw.is_not(None),
            )
            .order_by(_V.c.ts_ms)
        )
        return self._db.read(
            "baseline", lambda conn: [(int(ts), float(raw)) for ts, raw in conn.execute(stmt)]
        )


class PanelBaseline:
    """用一份面板当标准化基线，满足 `quant.factors.panel.BaselineSource`。"""

    def __init__(self, repo: PanelRepo, panel_id: str) -> None:
        self._repo = repo
        self._panel_id = panel_id

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> Sequence[BaselineSample]:
        """见协议；`origin` 取自面板的 `PanelMeta.origin`。"""
        meta = self._repo.meta(self._panel_id)
        if meta is None:
            return ()
        return tuple(
            BaselineSample(ts_ms, raw, meta.origin)
            for ts_ms, raw in self._repo._official_raw(
                self._panel_id, factor_id, version, start_ms, end_ms
            )
        )
