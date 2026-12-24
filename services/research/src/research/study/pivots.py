"""初始组合库（P4 规格 6.4）：用长回放的拐点与长历史条件把每一周的组合统计补算出来。

只用开发区的数据，不提供开封选项；全部数字都是样本内的，线上展示以样本外的行为准。
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Final

from common.logging import get_logger
from quant.asof import AsOf
from quant.exchange import EXCHANGE_FORMAT, PanelFileMeta, dump_note, panel_meta_name
from quant.factors.panel import PanelRow
from quant.pivots.combos import ComboStat
from quant.pivots.conditions import evaluate_conditions
from quant.pivots.models import PivotRules, load_pivot_rules
from quant.pivots.truth import ConfirmedPivot, PivotKind, PivotRow, decide, is_new_extreme
from quant.rules import canonical_json
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, Bar, SeriesReader
from research._exchange_io import write_lines, write_text
from research._panel_cache import BufferedReader
from research.commands import CommandContext, PivotsInitArgs
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.study._head import study_head
from research.study._labels import above_moving_average, warmup_ms
from research.study._pivot_weekly import KINDS, kind_summary, stats_summary, weekly_stats
from research.study._rules import study_rules
from research.study._sealed import SealedData, require_panel
from research.study.report import finish_run, start_run
from research.study.splits import split_holdout

__all__ = ["build_pivot_rows", "run_pivots_init"]

_log = get_logger(__name__)
_VENUE: Final = "binance"
_MARKET: Final = "perp"


def _decided(
    row: PivotRow, bars: Sequence[Bar], opens: Sequence[int], pivots: Sequence[ConfirmedPivot],
    reach: int,
) -> PivotRow:  # fmt: skip
    start = bisect_left(opens, row.bar_ms - reach * OFFICIAL_STEP_MS)
    found = decide(row, bars[start:], pivots, reach=reach)
    return replace(row, is_pivot=found.is_pivot, decided_ms=found.decided_ms)


def build_pivot_rows(
    reader: SeriesReader,
    panel: Mapping[int, PanelRow],
    pivots: Sequence[ConfirmedPivot],
    kind: PivotKind,
    from_ms: int,
    to_ms: int,
    rules: PivotRules,
) -> tuple[PivotRow, ...]:
    """把每根创新高 / 新低的 4H K 线做成一行样本：条件取值 + 真值。

    没有长历史的条件（X5、X10、X12）照实为 null。条件只看该 K 线收盘时已知的数据；
    真值要等后续拐点确认，未决的行 `is_pivot=None`。

    Args:
        reader: 序列读取器；每根条都再套一层截止到它收盘的 `AsOf(strict=True)`。
        panel: 格时刻 → 面板行，X6 / X8 / X9 / X11 从里面取；缺的格这几个条件为 null。
        pivots: 小级别（4H）已确认拐点，按确认时刻升序。
        from_ms: 只取开盘不早于它的条；真值要从这里起连续。
        to_ms: 数据截至时刻，只取收盘不晚于它的条。
    """
    warm_ms = rules.lookback_bars * OFFICIAL_STEP_MS
    bars = reader.bars(_VENUE, _MARKET, "4h", from_ms - warm_ms, to_ms)
    opens = [bar.open_ms for bar in bars]
    rows: list[PivotRow] = []
    for i, bar in enumerate(bars, start=1):
        window = bars[max(0, i - rules.lookback_bars) : i]
        if bar.open_ms < from_ms or not is_new_extreme(window, kind, rules.lookback_bars):
            continue
        view = AsOf(reader, bar.close_ms, strict=True)
        values = evaluate_conditions(view, bar.open_ms, kind, panel.get(bar.close_ms), rules)
        if values[0].hit:  # 覆盖度不足的条在这里判不出门槛，不成行
            fresh = PivotRow(bar.open_ms, kind, values, None, None)
            rows.append(_decided(fresh, bars, opens, pivots, rules.hit_reach_bars))
    _log.info("pivot_rows_built", kind=kind, bars=len(bars), rows=len(rows),
              undecided=sum(row.is_pivot is None for row in rows))  # fmt: skip
    return tuple(rows)


def _pivots(store: ResearchStore, meta: PanelMeta, until_ms: int) -> tuple[ConfirmedPivot, ...]:
    """开发区内已确认的小级拐点。"""
    found = tuple(
        ConfirmedPivot(line.kind, line.price, line.extreme_ms, line.confirmed_ms)
        for line in store.events.pivots("small", 0, until_ms)
        if line.extreme_ms >= meta.from_ms
    )
    if not found:
        raise StudyError("研究库里没有小级拐点；先跑长回放再 import p2")
    return found


def _digest(pivots: Sequence[ConfirmedPivot]) -> str:
    """真值的指纹，写进运行参数：换了一次长回放就看得出来。"""
    text = canonical_json({"pivots": [asdict(pivot) for pivot in pivots]})
    return hashlib.sha256(text.encode()).hexdigest()


def _above(data: SealedData, start_ms: int, end_ms: int) -> Mapping[int, bool]:
    """每个正式格的行情状态，报告首页说明用。"""
    rules = study_rules()
    warm = start_ms - warmup_ms(rules.regime_ma_days)
    days = data.bars(rules.label.venue, rules.label.market, "1d", warm, end_ms)
    grid = range(start_ms, end_ms + 1, OFFICIAL_STEP_MS)
    return above_moving_average(days, grid, rules.regime_ma_days)


def _export(out: Path, stats: Sequence[ComboStat], now_ms: int) -> None:
    """写组合统计与旁挂说明；说明带开发区终点，导入的一方不看内容也知道没有混进留出集。"""
    rows, checksum = write_lines(out, (json.dumps(asdict(s), allow_nan=False) for s in stats))
    weeks = [item.week_ms for item in stats]
    last_ms, dev_end_ms = max(weeks, default=None), study_rules().dev_end_ms
    note = PanelFileMeta(
        format=EXCHANGE_FORMAT, rows=rows, checksum=checksum, created_ms=now_ms,
        first_ms=min(weeks, default=None), last_ms=last_ms, dev_end_ms=dev_end_ms,
        past_dev_end=last_ms is not None and last_ms > dev_end_ms,
    )  # fmt: skip
    write_text(out.with_name(panel_meta_name(out.name)), dump_note(note))


def _run(ctx: CommandContext, store: ResearchStore, args: PivotsInitArgs) -> None:
    rules, (meta, _) = load_pivot_rules(), require_panel(store, args.panel_id)
    split = split_holdout(meta.from_ms, meta.to_ms)
    end = split.dev_to_ms
    pivots = _pivots(store, meta, end)
    start = pivots[0].extreme_ms
    params = {"panel_id": args.panel_id, "pivot_rules": rules.rule_version, "pivots": len(pivots),
              "pivots_sha256": _digest(pivots)}  # fmt: skip
    run = start_run(ctx, store, "pivots", meta.data_hash, params, unseal_holdout=False)
    data = SealedData(store, ResearchReader(store.series, meta.symbol), split, run)
    panel = {row.ts_ms: row for row in data.rows(args.panel_id, split.dev_from_ms, end)}
    sealed = AsOf(BufferedReader(data.reader), end, strict=True)
    rows = tuple(
        row for kind in KINDS
        for row in build_pivot_rows(sealed, panel, pivots, kind, start, end, rules)
    )  # fmt: skip
    bars = data.bars(_VENUE, _MARKET, "4h", start, end)
    stats = weekly_stats(rows, bars, pivots, rules, start, end)
    _export(args.out, stats, ctx.clock.now_ms())
    head = study_head(
        store, run, span_ms=(start, end), n_bars=len(bars),
        windows_h=(rules.lookback_bars * OFFICIAL_STEP_MS // HOUR_MS,),
        above=_above(data, start, end), n_hypotheses=len(stats),
    )  # fmt: skip
    kinds = {k: kind_summary(rows, bars, pivots, k, rules, (start, end)) for k in KINDS}
    body: dict[str, Any] = {"in_sample": True, "pivots": len(pivots), "kinds": kinds,
                            "stats": stats_summary(stats), "out": str(args.out)}  # fmt: skip
    finish_run(ctx, store, run, head, body)


def run_pivots_init(ctx: CommandContext, args: PivotsInitArgs) -> int:
    """`pivots init` 命令：逐周重估组合库并写出全部 `ComboStat`；结果属于样本内。

    Raises:
        StudyError: 还没有导入长回放的拐点，面板不存在或不是当前因子集算的，或样本不足以切分。
        ResearchError: 输出文件写不出来。
    """
    store = open_store(ctx.settings.db_url)
    try:
        _run(ctx, store, args)
    finally:
        store.close()
    return 0
