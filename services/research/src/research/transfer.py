"""与 market 的文件交换（P4 规格 4.2）。

只读写 `quant.exchange` 定义的格式；不 import market，也不读它的库。
说明文件（`manifest.json` / `summary.json` / 面板的 `.meta.json`）带版本、行数与校验和，都最后才写：
写到一半中断的产物没有说明文件。导入先把整批解析、核对完再写库，任何一行有问题都不入库。
导出的说明都带登记过的开发区终点与越界标记：越过了不拒绝（回灌线上基线本来就要用到最近的数据），但打
警告日志，让拿到文件的一方能据此拒收。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Final, get_args

from common.logging import get_logger
from quant.exchange import (
    EVENTS_FILE,
    EXCHANGE_FORMAT,
    MANIFEST_FILE,
    METRICS_FILE,
    PIVOTS_FILE,
    SUMMARY_FILE,
    ExchangeError,
    Manifest,
    MetricLine,
    PanelFileMeta,
    PanelLine,
    PivotLine,
    ReplaySummary,
    SeriesFile,
    data_hash,
    decode_event,
    decode_metric,
    decode_panel_line,
    decode_pivot,
    dump_manifest,
    dump_note,
    encode_bar,
    encode_panel_line,
    encode_point,
    panel_meta_name,
    parse_panel_meta,
    parse_summary,
)
from quant.factors.metrics import is_registered
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue
from quant.outcomes import OutcomeEvent
from quant.series import Point, is_official
from research._exchange_io import (
    prepare_directory,
    read_checked,
    read_text,
    write_lines,
    write_text,
)
from research._factor_sets import factors_of_panel
from research.commands import (
    CommandContext,
    ExportBarsArgs,
    ExportPanelArgs,
    ImportP2Args,
    ImportPanelArgs,
)
from research.errors import ResearchError
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.storage.series import StoredTf
from research.study._rules import study_rules

__all__ = [
    "export_bars",
    "run_export_bars",
    "run_export_panel",
    "run_import_p2",
    "run_import_panel",
]

_log = get_logger(__name__)
_P2_PREFIX: Final = "p2."
_BARS_KIND: Final = "bars"
_LIVE_HASH: Final = "live"
"""线上面板没有数据指纹（逐小时积累，每次导出都更长），用固定值：同名面板才能反复导入。"""


def _dev_end_mark(what: str, last_ms: int | None) -> tuple[int, bool]:
    """（登记过的开发区终点, 内容是否越过它）；`last_ms` 是内容的最晚时刻，空文件为 None。"""
    dev_end_ms = study_rules().dev_end_ms
    past = last_ms is not None and last_ms > dev_end_ms
    if past:
        _log.warning("export_past_dev_end", what=what, last_ms=last_ms, dev_end_ms=dev_end_ms,
                     hint="含留出集时段的数据，不能当研究样本或事后表现的历史样本")  # fmt: skip
    return dev_end_ms, past


# ---------------------------------------------------------------- 导出 K 线与点序列
def _export_series(
    store: ResearchStore, symbol: str, key: str, span: tuple[int, int], out: Path
) -> SeriesFile:
    """写一条序列的文件，返回它在清单里的那一项。`key` 的写法见 `SeriesCoverage`。"""
    kind, _, rest = key.partition(":")
    lines: Iterable[str]
    if kind == _BARS_KIND:
        venue, market, tf_text = rest.split(":")
        tf: StoredTf = next(t for t in get_args(StoredTf) if t == tf_text)
        bars = store.series.read_bars(venue, market, symbol, tf, *span)
        stamps, lines = [bar.open_ms for bar in bars], map(encode_bar, bars)
        address: dict[str, Any] = {"venue": venue, "market": market, "tf": tf, "metric": None}
    else:
        points = store.series.read_points(rest, symbol, *span)
        stamps, lines = [point.ts_ms for point in points], map(encode_point, points)
        address = {"venue": None, "market": None, "tf": None, "metric": rest}
    name = re.sub(r"[^A-Za-z0-9._-]", ".", key) + ".jsonl"
    rows, checksum = write_lines(out / name, lines)
    return SeriesFile.model_validate(
        {
            "kind": kind, "file": name, **address, "rows": rows, "checksum": checksum,
            "first_ms": stamps[0] if stamps else None, "last_ms": stamps[-1] if stamps else None,
        }
    )  # fmt: skip


def export_bars(
    store: ResearchStore, symbol: str, from_ms: int, to_ms: int, out: Path, created_ms: int
) -> Manifest:
    """把该标的全部 K 线与点序列写成交换目录，返回清单。

    先写各序列文件，最后写 `manifest.json`；中途失败的目录没有清单，读取方会拒绝。
    `p2.*` 不导出：它们是用上一次导出算出来的，导回去只会让同一份行情的 `data_hash` 变掉。

    Raises:
        StorageError: 读库失败。
        ResearchError: 输出目录非空或写盘失败。
    """
    if to_ms <= from_ms:
        raise ResearchError(f"导出区间为空: ({from_ms}, {to_ms}]")
    keys = [row.key for row in store.series.coverage(symbol)]
    chosen = [key for key in keys if not key.startswith(f"points:{_P2_PREFIX}")]
    if not chosen:
        raise ResearchError(f"研究库里没有 {symbol} 的任何序列，请先回补")
    prepare_directory(out)
    files = tuple(_export_series(store, symbol, key, (from_ms, to_ms), out) for key in chosen)
    dev_end_ms, past = _dev_end_mark("bars", to_ms)
    manifest = Manifest(
        format=EXCHANGE_FORMAT, symbol=symbol, from_ms=from_ms, to_ms=to_ms,
        data_hash=data_hash(files), created_ms=created_ms, series=files, dev_end_ms=dev_end_ms,
        past_dev_end=past,
    )  # fmt: skip
    write_text(out / MANIFEST_FILE, dump_manifest(manifest))
    _log.info(
        "bars_exported", out=str(out), symbol=symbol, from_ms=from_ms, to_ms=to_ms,
        data_hash=manifest.data_hash, past_dev_end=past, rows={f.file: f.rows for f in files},
        left_out=len(keys) - len(chosen),
    )  # fmt: skip
    return manifest


def run_export_bars(ctx: CommandContext, args: ExportBarsArgs) -> int:
    """`export bars` 命令。"""
    store = open_store(ctx.settings.db_url)
    try:
        export_bars(
            store, ctx.settings.symbol, args.from_ms, args.to_ms, args.out, ctx.clock.now_ms()
        )
    finally:
        store.close()
    return 0


# ---------------------------------------------------------------- 导出面板
def _seedable_ids(meta: PanelMeta) -> frozenset[tuple[str, int]]:
    """能回灌线上基线的（因子, 版本），以面板自己那一版因子集为准。

    Raises:
        StudyError: 包内没有这一版因子集，判断不了哪些能回灌。
    """
    factors = factors_of_panel(meta)
    return frozenset((spec.id, spec.version) for spec in factors.factors if spec.seedable)


def _panel_values(
    store: ResearchStore, meta: PanelMeta, seedable: bool
) -> Iterator[FactorValue]:  # fmt: skip
    wanted = _seedable_ids(meta) if seedable else None
    for row in store.panels.rows(meta.panel_id, meta.from_ms, meta.to_ms):
        for value in row.values:
            if wanted is None or (value.official and (value.factor_id, value.version) in wanted):
                yield value


def run_export_panel(ctx: CommandContext, args: ExportPanelArgs) -> int:
    """`export panel` 命令：每行一个 `PanelLine`，`origin` 取面板的出处。"""
    store = open_store(ctx.settings.db_url)
    try:
        meta = store.panels.meta(args.panel_id)
        if meta is None:
            raise ResearchError(f"面板不存在: {args.panel_id}")
        values = tuple(_panel_values(store, meta, args.seedable))
    finally:
        store.close()
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ResearchError(f"输出目录用不了 {args.out.parent}: {type(exc).__name__}") from exc
    lines = (
        encode_panel_line(PanelLine(meta.symbol, meta.factor_set_version, meta.origin, value))
        for value in values
    )
    rows, checksum = write_lines(args.out, lines)
    first_ms, last_ms = (values[0].ts_ms, values[-1].ts_ms) if values else (None, None)
    dev_end_ms, past = _dev_end_mark("panel", last_ms)
    note = PanelFileMeta(
        format=EXCHANGE_FORMAT, rows=rows, checksum=checksum, created_ms=ctx.clock.now_ms(),
        first_ms=first_ms, last_ms=last_ms, dev_end_ms=dev_end_ms, past_dev_end=past,
    )  # fmt: skip
    write_text(args.out.with_name(panel_meta_name(args.out.name)), dump_note(note))
    _log.info("panel_exported", panel_id=meta.panel_id, out=str(args.out), rows=rows,
              seedable=args.seedable, origin=meta.origin, past_dev_end=past,
              factors=len({value.factor_id for value in values}))  # fmt: skip
    return 0


# ---------------------------------------------------------------- 导入长回放产物
def _parse_note[T](path: Path, parse: Callable[[str], T]) -> T:
    try:
        return parse(read_text(path))
    except ExchangeError as exc:
        raise ResearchError(f"{path.name}: {exc}") from exc


def _read_products(
    directory: Path, summary: ReplaySummary
) -> tuple[list[OutcomeEvent], list[MetricLine], list[PivotLine]]:
    """三个产物文件整批读完并核对；任何一处不对就抛异常，此时还没有动库。"""

    def expected(name: str) -> tuple[int, str]:
        return summary.files[name].rows, summary.files[name].checksum

    events = read_checked(directory / EVENTS_FILE, decode_event, expected(EVENTS_FILE))
    metrics = read_checked(directory / METRICS_FILE, decode_metric, expected(METRICS_FILE))
    pivots = read_checked(directory / PIVOTS_FILE, decode_pivot, expected(PIVOTS_FILE))
    foreign = sorted({event.source for event in events} - {"replay"})
    if foreign:
        raise ResearchError(f"{EVENTS_FILE} 里只能有 source=replay 的事件，实际还有 {foreign}")
    for name in sorted({line.metric for line in metrics}):
        if not name.startswith(_P2_PREFIX) or not is_registered(name):
            raise ResearchError(f"{METRICS_FILE} 里有没登记的 p2 序列: {name}")
    return events, metrics, pivots


def _log_gaps(summary: ReplaySummary) -> None:
    for event, gaps in (
        ("replay_rule_skipped", summary.skipped_rules),
        ("replay_rule_partly_skipped", summary.partly_skipped_rules),
    ):
        for gap in gaps:
            _log.warning(event, rule_id=gap.rule_id, reason=gap.reason)
    for limit in summary.limits:
        _log.info("replay_limit", detail=limit)


def _warn_mixed_versions(store: ResearchStore, summary: ReplaySummary) -> None:
    """换过规则版本后，旧版本独有的事件还留在库里（仓储只覆盖同主键的行）。"""
    stored = store.events.events(summary.from_ms - 1, summary.to_ms)
    versions = Counter(event.rule_version for event in stored)
    if len(versions) > 1:
        _log.warning("replay_versions_mixed", versions=dict(sorted(versions.items())),
                     hint="统计按 rule_version 分组；要干净的结果请换一个研究库")  # fmt: skip


def run_import_p2(ctx: CommandContext, args: ImportP2Args) -> int:
    """`import p2` 命令：events → `r_events`、pivots → `r_pivots`、p2_metrics → `r_points`。

    `summary.json` 里被跳过的规则与原因逐条打日志。任何一行解析失败则整个文件不入库。
    """
    summary = _parse_note(args.directory / SUMMARY_FILE, parse_summary)
    symbol = ctx.settings.symbol
    if summary.symbol != symbol:
        raise ResearchError(f"产物属于 {summary.symbol}，当前标的是 {symbol}")
    events, metrics, pivots = _read_products(args.directory, summary)
    by_metric: defaultdict[str, list[Point]] = defaultdict(list)
    for line in metrics:
        by_metric[line.metric].append(line.point)
    store = open_store(ctx.settings.db_url)
    try:
        for metric, points in sorted(by_metric.items()):
            store.series.upsert_points(metric, symbol, points)
        store.events.upsert_pivots(pivots)
        store.events.upsert_events(events)
        _warn_mixed_versions(store, summary)
    finally:
        store.close()
    _log_gaps(summary)
    _log.info(
        "replay_imported", directory=str(args.directory), data_hash=summary.data_hash,
        rule_versions=summary.rule_versions, from_ms=summary.from_ms, to_ms=summary.to_ms,
        events=len(events), pivots=len(pivots), points=len(metrics), metrics=len(by_metric),
    )  # fmt: skip
    return 0


# ---------------------------------------------------------------- 导入线上面板
def _read_panel(path: Path) -> list[PanelLine]:
    note_path = path.with_name(panel_meta_name(path.name))
    if not note_path.exists():
        _log.warning(
            "panel_note_missing", file=path.name, hint="没有旁挂说明，跳过行数与校验和核对"
        )
        return read_checked(path, decode_panel_line, None)
    note = _parse_note(note_path, parse_panel_meta)
    return read_checked(path, decode_panel_line, (note.rows, note.checksum))


def _panel_rows(lines: Sequence[PanelLine]) -> tuple[PanelRow, ...]:
    """同一因子集版本的行 → 按时刻升序的面板行；同一单元出现两次时以后一行为准。"""
    cells: defaultdict[int, dict[tuple[str, int], FactorValue]] = defaultdict(dict)
    for line in lines:
        cells[line.value.ts_ms][line.value.factor_id, line.value.version] = line.value
    head = lines[0]
    return tuple(
        PanelRow(
            head.symbol, ts_ms, is_official(ts_ms), head.factor_set_version,
            tuple(cells[ts_ms][key] for key in sorted(cells[ts_ms])),
        )
        for ts_ms in sorted(cells)
    )  # fmt: skip


def _save_live_panel(store: ResearchStore, rows: Sequence[PanelRow], now_ms: int) -> None:
    head = rows[0]
    panel_id = f"live-{head.symbol}-{head.factor_set_version}"
    known = store.panels.meta(panel_id)
    first, last = rows[0].ts_ms, rows[-1].ts_ms
    meta = PanelMeta(
        panel_id=panel_id, symbol=head.symbol, origin="live",
        factor_set_version=head.factor_set_version, data_hash=_LIVE_HASH,
        from_ms=first if known is None else min(first, known.from_ms),
        to_ms=last if known is None else max(last, known.to_ms), built_ms=now_ms,
    )  # fmt: skip
    store.panels.save_meta(meta)
    cells = store.panels.save_rows(panel_id, rows)
    _log.info("live_panel_imported", panel_id=panel_id, grids=len(rows), cells=cells,
              from_ms=meta.from_ms, to_ms=meta.to_ms, reimported=known is not None)  # fmt: skip


def run_import_panel(ctx: CommandContext, args: ImportPanelArgs) -> int:
    """`import market-panel` 命令：写成 `origin="live"` 的面板，同一单元重复导入以新值覆盖。

    面板标识固定为 `live-<标的>-<因子集版本>`（一个文件里有几个版本就写几份）。只收线上实时算出来
    的格：线上库里回灌来的基线（seed）与重算的格（replay）不是当时的记录，跳过并计数。
    """
    lines = _read_panel(args.file)
    symbol = ctx.settings.symbol
    others = sorted({line.symbol for line in lines} - {symbol})
    if others:
        raise ResearchError(f"面板属于 {others}，当前标的是 {symbol}")
    by_version: defaultdict[str, list[PanelLine]] = defaultdict(list)
    for line in lines:
        if line.origin == "live":
            by_version[line.factor_set_version].append(line)
    kept = sum(len(group) for group in by_version.values())
    _log.info("panel_file_read", file=args.file.name, cells=len(lines), live=kept,
              not_live=len(lines) - kept)  # fmt: skip
    if not kept:
        raise ResearchError(f"{args.file.name} 里没有线上实时的面板格")
    store = open_store(ctx.settings.db_url)
    try:
        for version in sorted(by_version):
            _save_live_panel(store, _panel_rows(by_version[version]), ctx.clock.now_ms())
    finally:
        store.close()
    return 0
