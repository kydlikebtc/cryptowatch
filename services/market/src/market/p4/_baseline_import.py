"""回灌标准化基线（P4 规格 3.5）：把研究库算好的长历史正式格写进因子面板表。

`python -m market.p4 import-baseline --file <文件>`

文件由 `python -m research export panel --panel <id> --seedable --out <文件>` 产生，
旁边必须有它的说明文件。
写入时 `origin="seed"`：只填空格，绝不改写线上算过的格。整个文件先读完核对，再动库；分批提交，
常驻服务同时在跑也不会被长事务挡住。中途失败重跑一遍即可，结果相同。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from itertools import batched
from pathlib import Path
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.p4._exchange_io import ExchangeFileError, read_checked
from market.p4.panel_job import load_factors
from market.p4.storage import P4Store, open_p4_store
from market.storage.repo import open_repo
from quant.exchange import (
    ExchangeError,
    PanelFileMeta,
    PanelLine,
    decode_panel_line,
    panel_meta_name,
    parse_panel_meta,
)
from quant.factors.spec import FactorSet, FactorValue, Origin

__all__ = ["AUDIT_KEY", "BaselineImport", "import_baseline", "run_import_baseline_command"]

_log = get_logger(__name__)
AUDIT_KEY: Final = "import_baseline.last"
"""`p4_kv` 里记着最近一次回灌：哪一刻、哪份文件。回灌之后同一格重算，标准化值会与之前不同。"""
_BATCH: Final = 5_000
"""一个事务写多少格：太大会让常驻服务等写锁。"""
_SEED: Final[Origin] = "seed"


@dataclass(frozen=True, slots=True)
class BaselineImport:
    """一次回灌的结果。

    Attributes:
        file / checksum: 文件名与校验和。
        factor_set_version: 因子集版本。
        rows: 文件行数。
        offered: 其中能当基线的格数。
        written: 实际写入（新增或改写旧的回灌值）的格数。
        kept_live: 线上已经算过、原样保留的格数。
        factors: 涉及几个因子。
        first_ms / last_ms: 能当基线的格的首末时刻。
        at_ms: 回灌时刻。
    """

    file: str
    checksum: str
    factor_set_version: str
    rows: int
    offered: int
    written: int
    kept_live: int
    factors: int
    first_ms: int
    last_ms: int
    at_ms: int


def _read_note(path: Path) -> PanelFileMeta:
    """旁挂说明是必需的：没有它就看不出文件是不是写了一半。"""
    note = path.with_name(panel_meta_name(path.name))
    try:
        return parse_panel_meta(note.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ExchangeFileError(f"读不到面板的说明文件 {note}: {type(exc).__name__}") from exc
    except ExchangeError as exc:
        raise ExchangeFileError(f"{note.name}: {exc}") from exc


def _refuse_foreign(
    lines: Sequence[PanelLine], name: str, symbol: str, factors: FactorSet, now_ms: int
) -> None:
    """整份文件的出处必须对得上；有一行不对就整个不收。"""
    expected = (symbol, factors.factor_set_version, _SEED)
    kinds = {(line.symbol, line.factor_set_version, line.origin) for line in lines}
    if foreign := sorted(kinds - {expected}):
        raise ExchangeFileError(
            f"{name} 的标的、因子集版本、来源应为 {expected}，实际还有 {foreign}；"
            "请用 `research export panel --seedable` 从当前因子集的面板导出"
        )
    latest = max((line.value.ts_ms for line in lines), default=now_ms)
    if latest > now_ms:
        raise ExchangeFileError(f"{name} 里有晚于现在的格: {latest} > {now_ms}")


def _why_not(value: FactorValue, seedable: dict[tuple[str, int], bool]) -> str | None:
    """这一格不能当基线的原因；能用为 None。"""
    allowed = seedable.get((value.factor_id, value.version))
    if allowed is None:
        return "因子或版本不在当前因子集"
    if not allowed:
        return "不可回灌的因子"
    if not value.official:
        return "预览格"
    return "没有读数" if value.raw is None else None


def _usable(lines: Sequence[PanelLine], factors: FactorSet, name: str) -> list[FactorValue]:
    seedable = {(spec.id, spec.version): spec.seedable for spec in factors.factors}
    skipped: Counter[str] = Counter()
    kept: list[FactorValue] = []
    for line in lines:
        why = _why_not(line.value, seedable)
        if why is None:
            kept.append(line.value)
        else:
            skipped[why] += 1
    if skipped:
        _log.warning("baseline_cells_skipped", file=name, rows=len(lines), kept=len(kept),
                     skipped=dict(skipped))  # fmt: skip
    if not kept:
        raise ExchangeFileError(f"{name} 里没有可回灌的格（可回灌因子的正式格、有读数）")
    return kept


def import_baseline(store: P4Store, factors: FactorSet, path: Path, now_ms: int) -> BaselineImport:
    """核对并写入一份回灌文件。

    Raises:
        ExchangeFileError: 没有说明、行数或校验和不符、标的 / 因子集版本 / 来源对不上、含未来的格，
            或没有一格能用。以上都发生在写库之前。
        StorageError: 写库失败；已提交的批次保留，重跑即可。
    """
    note = _read_note(path)
    lines = read_checked(path, decode_panel_line, note.rows, note.checksum)
    _refuse_foreign(lines, path.name, store.symbol, factors, now_ms)
    values = _usable(lines, factors, path.name)
    written = sum(store.upsert_factor_values(batch, _SEED) for batch in batched(values, _BATCH))
    stamps = [value.ts_ms for value in values]
    found = BaselineImport(
        file=path.name, checksum=note.checksum, factor_set_version=factors.factor_set_version,
        rows=len(lines), offered=len(values), written=written, kept_live=len(values) - written,
        factors=len({value.factor_id for value in values}), first_ms=min(stamps),
        last_ms=max(stamps), at_ms=now_ms,
    )  # fmt: skip
    store.kv_set(AUDIT_KEY, json.dumps(asdict(found), ensure_ascii=False), now_ms)
    _log.info("baseline_imported", **asdict(found))
    return found


def run_import_baseline_command(settings: Settings, clock: Clock, args: argparse.Namespace) -> None:
    """`import-baseline --file <文件>`。"""
    factors = load_factors(settings.p4_rules_dir)
    now_ms = clock.now_ms()
    repo = open_repo(settings.db_url)
    try:
        import_baseline(open_p4_store(repo, settings.symbol, now_ms), factors, args.file, now_ms)
    finally:
        repo.close()
