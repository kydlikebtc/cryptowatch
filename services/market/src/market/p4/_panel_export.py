"""导出线上因子面板给研究库（P4 规格 4.2）：每行一个因子取值，旁边写一份行数与校验和的说明。

`python -m market.p4 export-panel --from <时刻> --to <时刻> --out <文件>`

只导 `origin="live"` 的格：回灌来的基线本来就出自研究库，重算的格不是当时的记录。库里不记每格所属
的因子集版本，所以只导**当前**因子集里的（因子, 版本）；其他版本的格标不对版本，跳过并计数。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, Row, select

from common.logging import get_logger
from market.p4._exchange_io import ExchangeFileError, write_lines, write_text
from market.p4.models import FactorValueRow, p4_table
from market.p4.storage import P4Store
from market.p4.store_panel import _factor
from quant.exchange import (
    EXCHANGE_FORMAT,
    PanelFileMeta,
    PanelLine,
    dump_note,
    encode_panel_line,
    panel_meta_name,
)
from quant.factors.spec import FactorSet
from quant.series import DAY_MS

__all__ = ["export_panel"]

_log = get_logger(__name__)
_F: Final = p4_table(FactorValueRow)
_PIECE_MS: Final = 30 * DAY_MS
"""一次从库里读多长一段：几年的面板有几十万格，不必同时放在内存里。"""


@dataclass(slots=True)
class _Reader:
    """按时刻升序逐段读面板；顺带记下首末时刻与被跳过的版本。"""

    store: P4Store
    factors: FactorSet
    window: tuple[int, int]
    first_ms: int | None = None
    last_ms: int | None = None
    skipped: Counter[str] = field(default_factory=Counter)

    def _piece(self, start_ms: int, end_ms: int) -> list[Row[Any]]:
        stmt = (
            select(_F)
            .where(
                _F.c.symbol == self.store.symbol, _F.c.origin == "live",
                _F.c.ts_ms > start_ms, _F.c.ts_ms <= end_ms,
            )
            .order_by(_F.c.ts_ms, _F.c.factor_id, _F.c.version)
        )  # fmt: skip

        def run(conn: Connection) -> list[Row[Any]]:
            return list(conn.execute(stmt))

        return self.store._db.read("p4_export_panel", run)

    def lines(self) -> Iterator[str]:
        """全部要写的行。"""
        start_ms, end_ms = self.window
        current = {(spec.id, spec.version) for spec in self.factors.factors}
        for piece in range(start_ms, end_ms, _PIECE_MS):
            for row in self._piece(piece, min(piece + _PIECE_MS, end_ms)):
                if (row.factor_id, row.version) not in current:
                    self.skipped[f"{row.factor_id}@{row.version}"] += 1
                    continue
                self.first_ms = row.ts_ms if self.first_ms is None else self.first_ms
                self.last_ms = row.ts_ms
                yield self._line(row)

    def _line(self, row: Row[Any]) -> str:
        version = self.factors.factor_set_version
        return encode_panel_line(PanelLine(row.symbol, version, row.origin, _factor(row)))

    def warn_skipped(self) -> None:
        """有格因为版本对不上没导时说一声。"""
        if self.skipped:
            _log.warning(
                "panel_export_skipped_versions", cells=dict(sorted(self.skipped.items())),
                factor_set_version=self.factors.factor_set_version,
            )  # fmt: skip


def export_panel(
    store: P4Store, factors: FactorSet, window: tuple[int, int], out: Path, now_ms: int
) -> PanelFileMeta:
    """把 `ts_ms ∈ (起点, 终点]` 的线上面板写成 `out`，返回旁挂说明的内容。

    先写面板再写说明；两步之间中断的话，说明与文件对不上（或没有说明），导入时看得出来。

    Raises:
        ExchangeFileError: 区间颠倒、区间内没有可导的格，或写盘失败。
    """
    if window[0] >= window[1]:
        raise ExchangeFileError(f"区间的终点必须晚于起点: {window}")
    reader = _Reader(store, factors, window)
    lines = reader.lines()
    head = next(lines, None)
    if head is None:
        reader.warn_skipped()
        raise ExchangeFileError(f"区间 {window} 内没有线上面板格（当前因子集）")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExchangeFileError(f"输出目录用不了 {out.parent}: {type(exc).__name__}") from exc
    rows, checksum = write_lines(out, chain((head,), lines))
    reader.warn_skipped()
    note = PanelFileMeta(
        format=EXCHANGE_FORMAT, rows=rows, checksum=checksum, first_ms=reader.first_ms,
        last_ms=reader.last_ms, created_ms=now_ms,
    )  # fmt: skip
    write_text(out.with_name(panel_meta_name(out.name)), dump_note(note))
    _log.info("panel_exported", out=str(out), rows=rows, first_ms=note.first_ms,
              last_ms=note.last_ms, factor_set_version=factors.factor_set_version)  # fmt: skip
    return note
