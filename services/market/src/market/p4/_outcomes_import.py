"""导入长回放样本的事后表现（P4 规格第 7 节）。

`python -m market.p4 outcomes-import --events <events.jsonl> --bars <导出目录>`

事件取自 `long-replay` 的产物，收益用同一份导出里的币安永续 15m 条，口径与线上回填是同一个函数
（`quant.outcomes.fill`）。结果写进 `p4_replay_outcomes`，统计时归「回放」一栏：规则就是看着这段历史
调出来的，属于样本内，不与线上记录合并。

「现在」取导出区间的终点：窗口还没走完的事件不算；同一份输入导入两次，结果逐条相同。
先全部算完再动库，在一个事务里用这一批整份替换上一批——新旧规则版本的样本不混放，写到一半失败时旧的还在。

**留出集的封条**：开发区终点（`dev_end_ms`，2025-07-31）之后的历史一次都不许看，而页面上的统计人人看得到。
终点以登记的为准（随包的证据文件），文件自己写的不算数。汇总或 K 线清单里没有这个标记、自称的终点比
登记的晚、或内容越过了终点，整份拒收，不是挑出能用的收下；没越过的，也只收触发 + 窗口不晚于终点的
样本，收益算到留出集里去的同样不收。

**基准**：同一段历史、同一份 K 线，把全部正式格也算一遍，先于样本存好（见 `outcomes_replay`）。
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
from market.p4._dev_end import day_text, registered_dev_end, seal_problem
from market.p4._exchange_io import ExchangeFileError, load_export, read_checked
from market.p4.outcomes_baseline import MARKET, VENUE
from market.p4.outcomes_replay import measure, save_replay_baseline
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
from quant.series import HOUR_MS, Bar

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
        skipped: 没有回填的（事件，窗口）数，按原因；`past_dev_end` 是窗口越过开发区终点的。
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


def _read_events(
    path: Path, symbol: str, dev_end_ms: int
) -> tuple[ReplaySummary, tuple[OutcomeEvent, ...], int]:
    """（汇总，全部事件，开发区终点）；先验封条，再打开事件文件。"""
    summary = _read_summary(path)
    note = summary.files.get(path.name)
    if note is None:
        raise ExchangeFileError(f"{path.name} 不是长回放的产物: 汇总里没有这个文件")
    if summary.symbol != symbol:
        raise ExchangeFileError(f"回放属于 {summary.symbol}，当前标的是 {symbol}")
    end_ms = _sealed_end(path.name, summary, dev_end_ms)
    events = read_checked(path, decode_event, note.rows, note.checksum)
    if any(event.source != "replay" for event in events):
        raise ExchangeFileError(f"{path.name} 里混进了线上事件")
    late = sum(event.ts_ms > end_ms for event in events)
    if late:
        raise ExchangeFileError(
            f"{path.name} 越过了开发区终点 {day_text(end_ms)}（其后的事件 {late} 条），整份拒收；"
            "请把导出截止到开发区终点再回放"
        )
    return summary, events, end_ms


def _sealed_end(name: str, marked: ReplaySummary | Manifest, dev_end_ms: int) -> int:
    """说明文件自称的开发区终点，已经核对过不晚于登记的那一个。

    Args:
        name: 说明文件属于谁，写进报错。
        dev_end_ms: 登记的开发区终点。

    Raises:
        ExchangeFileError: 见模块说明「留出集的封条」。
    """
    problem = seal_problem(name, marked, dev_end_ms)
    if problem is not None or marked.dev_end_ms is None:
        raise ExchangeFileError(
            f"{name} {problem}；请把导出截止到登记的终点，再重新回放："
            "research export bars → market.p4 long-replay"
        )
    return marked.dev_end_ms


def _is_label_series(entry: SeriesFile) -> bool:
    return (entry.venue, entry.market, entry.tf) == (VENUE, MARKET, _TF)


def _read_bars(
    directory: Path, summary: ReplaySummary, dev_end_ms: int
) -> tuple[Manifest, tuple[Bar, ...]]:
    """收益用的 15m 条；必须与回放出自同一份导出，否则触发价与后续走势对不上。"""
    manifest = load_export(directory, lambda _entry: False).manifest
    _sealed_end(f"{directory.name} 的清单", manifest, dev_end_ms)  # 先验封条，再打开序列文件
    if manifest.data_hash != summary.data_hash:
        raise ExchangeFileError(
            f"{directory} 与事件不是同一份导出: {manifest.data_hash[:12]} ≠ "
            f"{summary.data_hash[:12]}"
        )
    bars = load_export(directory, _is_label_series).bars.get((VENUE, MARKET, _TF), ())
    if not bars:
        raise ExchangeFileError(f"{directory} 里没有 {VENUE}.{MARKET}.{_TF} 的 K 线")
    if bars[-1].close_ms > dev_end_ms:  # 清单的区间也是文件自己写的，最后以内容为准
        raise ExchangeFileError(
            f"{directory} 的 K 线到 {day_text(bars[-1].close_ms)}，"
            f"越过了登记的开发区终点 {day_text(dev_end_ms)}，整份拒收"
        )
    return manifest, bars


def _filled(
    events: Sequence[OutcomeEvent], bars: Sequence[Bar], now_ms: int, end_ms: int,
    rules: OutcomeRules,
) -> tuple[list[tuple[OutcomeEvent, Outcome]], Counter[str]]:  # fmt: skip
    """逐（事件，窗口）回填；回放事件没有 1 分钟条可补触发价，缺价格就是算不出。

    Args:
        end_ms: 开发区终点；窗口越过它的不算，记作 `past_dev_end`。
    """
    items: list[tuple[OutcomeEvent, Outcome]] = []
    skipped: Counter[str] = Counter()
    for event in events:
        for window_h in rules.windows_h:
            if event.ts_ms + window_h * HOUR_MS > end_ms:
                skipped["past_dev_end"] += 1
                continue
            got = fill(event, window_h, bars, now_ms, rules, first_open_after=None)
            if got.outcome is not None:
                items.append((event, got.outcome))
            else:
                skipped[got.reason or got.status] += 1
    return items, skipped


def import_outcomes(
    store: P4Store, rules: OutcomeRules, events_file: Path, bars_dir: Path, *, now_ms: int,
    dev_end_ms: int | None = None,
) -> ReplayImport:  # fmt: skip
    """核对、回填并整份替换库里的回放样本。

    Args:
        dev_end_ms: 登记的开发区终点；缺省取随包发布的证据文件。命令行一律用缺省值，另传只供测试。

    Raises:
        ExchangeFileError: 文件不完整、不是同一份导出、标的不符、越过开发区终点，
            或一个窗口都没算出来。以上都发生在写库之前。
        RulesError: 证据文件读不到，不知道登记的终点是哪一刻。
        StorageError: 写库失败，旧样本原样保留；重跑即可。
    """
    registered_ms = registered_dev_end() if dev_end_ms is None else dev_end_ms
    summary, events, end_ms = _read_events(events_file, store.symbol, registered_ms)
    manifest, bars = _read_bars(bars_dir, summary, registered_ms)
    wanted = [event for event in events if event.cat not in rules.exclude_cats]
    items, skipped = _filled(wanted, bars, manifest.to_ms, end_ms, rules)
    if not items:
        raise ExchangeFileError(f"{events_file.name} 里没有一个窗口能回填: {dict(skipped)}")
    span = (min(event.ts_ms for event, _ in items), min(end_ms, manifest.to_ms))
    baseline = measure(bars, span, rules, summary.data_hash)
    save_replay_baseline(store, [outcome for _, outcome in items], baseline, now_ms)
    replaced, rows = store.replace_replay_outcomes(items)
    found = ReplayImport(
        events=len(events), excluded=len(events) - len(wanted), rows=rows, replaced=replaced,
        skipped=dict(skipped),
    )  # fmt: skip
    _log.info(
        "replay_outcomes_imported", file=events_file.name, data_hash=summary.data_hash,
        rule_versions=summary.rule_versions, outcomes_version=rules.rule_version,
        from_ms=summary.from_ms, to_ms=summary.to_ms, dev_end_ms=end_ms,
        registered_dev_end_ms=registered_ms, events=found.events,
        excluded=found.excluded, rows=found.rows, replaced=found.replaced, skipped=found.skipped,
        baseline_n={f"{h}h": sums.n for h, sums in baseline.windows.items()},
    )  # fmt: skip
    return found


def run_outcomes_import_command(settings: Settings, clock: Clock, args: argparse.Namespace) -> None:
    """`outcomes-import --events <jsonl> --bars <导出目录>`。"""
    folder = settings.p4_rules_dir
    rules = load_outcome_rules(None if folder is None else folder / DEFAULT_OUTCOMES_FILE)
    repo = open_repo(settings.db_url)
    try:
        store = open_p4_store(repo, settings.symbol, clock.now_ms())
        import_outcomes(store, rules, args.events, args.bars, now_ms=clock.now_ms())
    finally:
        repo.close()
