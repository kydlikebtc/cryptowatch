"""导入长回放样本的事后表现（P4 规格第 7 节）。

`python -m market.p4 outcomes-import --events <events.jsonl> --bars <导出目录>`

事件取自 `long-replay` 的产物，收益用同一份导出里的币安永续 15m 条，口径与线上回填是同一个函数
（`quant.outcomes.fill`）。结果写进 `p4_replay_outcomes`，统计时归「回放」一栏：规则就是看着这段历史
调出来的，属于样本内，不与线上记录合并。

「现在」取导出区间的终点：窗口还没走完的事件不算；同一份输入导入两次，结果逐条相同。
先全部算完再动库，在一个事务里用这一批整份替换上一批——新旧规则版本的样本不混放，写到一半失败时旧的还在。
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.p4._exchange_io import ExchangeFileError, load_export, read_checked
from market.p4.outcomes_baseline import MARKET, VENUE
from market.p4.storage import P4Store, open_p4_store
from market.storage.repo import open_repo
from quant.exchange import (
    SUMMARY_FILE,
    ExchangeError,
    Manifest,
    ReplaySummary,
    SeriesFile,
    decode_event,
    parse_summary,
)
from quant.outcomes import (
    DEFAULT_OUTCOMES_FILE,
    Outcome,
    OutcomeEvent,
    OutcomeRules,
    fill,
    load_outcome_rules,
)
from quant.series import Bar

__all__ = ["ReplayImport", "import_outcomes", "run_outcomes_import_command"]

_log = get_logger(__name__)
_TF: Final = "15m"


@dataclass(frozen=True, slots=True)
class ReplayImport:
    """一次导入的结果。

    Attributes:
        events / excluded: 文件里的事件数 / 其中按类别不统计的。
        rows: 写入的（事件，窗口）行数。
        replaced: 被这一批替换掉的旧行数。
        skipped: 没有回填的（事件，窗口）数，按原因。
    """

    events: int
    excluded: int
    rows: int
    replaced: int
    skipped: dict[str, int]


def _read_summary(events: Path) -> ReplaySummary:
    """事件文件旁边必须有长回放的汇总：没有它就看不出回放跑完没有。"""
    path = events.with_name(SUMMARY_FILE)
    try:
        return parse_summary(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ExchangeFileError(f"读不到长回放的汇总 {path}: {type(exc).__name__}") from exc
    except ExchangeError as exc:
        raise ExchangeFileError(f"{path.name}: {exc}") from exc


def _read_events(path: Path, symbol: str) -> tuple[ReplaySummary, tuple[OutcomeEvent, ...]]:
    summary = _read_summary(path)
    note = summary.files.get(path.name)
    if note is None:
        raise ExchangeFileError(f"{path.name} 不是长回放的产物: 汇总里没有这个文件")
    if summary.symbol != symbol:
        raise ExchangeFileError(f"回放属于 {summary.symbol}，当前标的是 {symbol}")
    events = read_checked(path, decode_event, note.rows, note.checksum)
    if any(event.source != "replay" for event in events):
        raise ExchangeFileError(f"{path.name} 里混进了线上事件")
    return summary, events


def _is_label_series(entry: SeriesFile) -> bool:
    return (entry.venue, entry.market, entry.tf) == (VENUE, MARKET, _TF)


def _read_bars(directory: Path, summary: ReplaySummary) -> tuple[Manifest, tuple[Bar, ...]]:
    """收益用的 15m 条；必须与回放出自同一份导出，否则触发价与后续走势对不上。"""
    export = load_export(directory, _is_label_series)
    if export.manifest.data_hash != summary.data_hash:
        raise ExchangeFileError(
            f"{directory} 与事件不是同一份导出: {export.manifest.data_hash[:12]} ≠ "
            f"{summary.data_hash[:12]}"
        )
    bars = export.bars.get((VENUE, MARKET, _TF), ())
    if not bars:
        raise ExchangeFileError(f"{directory} 里没有 {VENUE}.{MARKET}.{_TF} 的 K 线")
    return export.manifest, bars


def _filled(
    events: Sequence[OutcomeEvent], bars: Sequence[Bar], now_ms: int, rules: OutcomeRules
) -> tuple[list[tuple[OutcomeEvent, Outcome]], Counter[str]]:
    """逐（事件，窗口）回填；回放事件没有 1 分钟条可补触发价，缺价格就是算不出。"""
    items: list[tuple[OutcomeEvent, Outcome]] = []
    skipped: Counter[str] = Counter()
    for event in events:
        for window_h in rules.windows_h:
            got = fill(event, window_h, bars, now_ms, rules, first_open_after=None)
            if got.outcome is not None:
                items.append((event, got.outcome))
            else:
                skipped[got.reason or got.status] += 1
    return items, skipped


def import_outcomes(
    store: P4Store, rules: OutcomeRules, events_file: Path, bars_dir: Path
) -> ReplayImport:
    """核对、回填并整份替换库里的回放样本。

    Raises:
        ExchangeFileError: 文件不完整、不是同一份导出、标的不符，或一个窗口都没算出来。
            以上都发生在写库之前。
        StorageError: 写库失败，旧样本原样保留；重跑即可。
    """
    summary, events = _read_events(events_file, store.symbol)
    manifest, bars = _read_bars(bars_dir, summary)
    wanted = [event for event in events if event.cat not in rules.exclude_cats]
    items, skipped = _filled(wanted, bars, manifest.to_ms, rules)
    if not items:
        raise ExchangeFileError(f"{events_file.name} 里没有一个窗口能回填: {dict(skipped)}")
    replaced, rows = store.replace_replay_outcomes(items)
    found = ReplayImport(
        events=len(events), excluded=len(events) - len(wanted), rows=rows, replaced=replaced,
        skipped=dict(skipped),
    )  # fmt: skip
    _log.info(
        "replay_outcomes_imported", file=events_file.name, data_hash=summary.data_hash,
        rule_versions=summary.rule_versions, outcomes_version=rules.rule_version,
        from_ms=summary.from_ms, to_ms=summary.to_ms, events=found.events,
        excluded=found.excluded, rows=found.rows, replaced=found.replaced, skipped=found.skipped,
    )  # fmt: skip
    return found


def run_outcomes_import_command(settings: Settings, clock: Clock, args: argparse.Namespace) -> None:
    """`outcomes-import --events <jsonl> --bars <导出目录>`。"""
    folder = settings.p4_rules_dir
    rules = load_outcome_rules(None if folder is None else folder / DEFAULT_OUTCOMES_FILE)
    repo = open_repo(settings.db_url)
    try:
        store = open_p4_store(repo, settings.symbol, clock.now_ms())
        import_outcomes(store, rules, args.events, args.bars)
    finally:
        repo.close()
