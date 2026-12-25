"""`sentinel-replay` 命令：检查两份副本、跑回放、组装报告（P6 规格 4.3）。

报告里没有墙上时钟、没有本机路径，同一份副本跑两次逐字节相同；`digest` 是事件流的摘要，比它就行。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from sqlalchemy.engine import make_url

from chain.config import Settings
from chain.ports import ChainStore
from chain.rules import ChainRules
from chain.rules.chain_sentinels import load_chain_sentinels
from chain.runtime import states
from chain.runtime.archive_reader import ArchiveError, ArchiveReader
from chain.runtime.sentinel_compare import Diff, Online, compare_lanes, compare_online
from chain.runtime.sentinel_feed import TIERS, Feed, FeedCfg, TradeWindows
from chain.runtime.sentinel_replay import Lane, ReplayLog, replay_rounds, seed_events
from chain.runtime.tools import Report, ToolError
from chain.runtime.tuning import S_MS, Tuning
from chain.sentinel import LATE_SUFFIX
from chain.sentinel.texts import fmt_utc
from chain.storage import open_store_for_reading
from common.logging import get_logger
from contract import SentinelEvent

__all__ = ["ReplayPlan", "replay_sentinels", "sentinel_replay"]

_log = get_logger(__name__)
_SENTINELS: Final = "chain_sentinels"
_ENGINE_LOGGERS: Final = ("sentinelkit", "chain.sentinel")
_INPUT_BLOCKS: Final = ("hl_positions", "cex_positions", "liq_est", _SENTINELS)

NOTE_CONTEXT: Final = "上下文句不回放：行情侧只留最近一轮的，当时那一句已经没有了，对照时也不比它。"
NOTE_TRADES: Final = (
    "大额成交用的是库里最终的单元，含当时晚到的："
    "线上第一次求值时合计可能还不够门槛，回放会早报几分钟。"
)
NOTE_LATE: Final = (
    "强平的实际成交时刻只在当时的进程内存里，回放拿不到：隔了很久才确认的强平，回放里没有写明"
    f"实际时段的那一行；其中线上标成迟到的（去重键以 {LATE_SUFFIX} 结尾）在回放里不带标记。"
    "同一件事仍配成一条差异，原因写 fill_time。回放把它们当按时的判，会占按时事件的名额。"
)
NOTE_THINNED: Final = (
    "归档按中继的默认设置抽稀：7 天内每轮都在，7–30 天每 5 分钟一份，30 天以上每小时一份。"
    "抽稀的段落里轮次变疏：按「连续几轮」计的条件每一轮代表的时间变长；相邻两轮隔了超过 30 分钟"
    "的（每小时一份的段落基本都是），变化型规则只作基线，不出事件。"
)
NOTE_FIRST: Final = "窗口的第一轮没有上一轮可比：变化型规则只作基线，那一轮不出这类事件。"
NOTE_CHAIN_END: Final = "链上库副本只到 {at}，归档里更晚的轮次没有放。"


@dataclass(frozen=True, slots=True)
class ReplayPlan:
    """一次回放要读哪两份副本、放哪一段、和哪份规则比。

    Attributes:
        start_ms, end_ms: 缺省 = 归档有多少放多少。
        rules: 另一份 `chain_sentinels` 规则文件；None 表示只和线上比。
    """

    archive: Path
    chain_db: Path
    start_ms: int | None = None
    end_ms: int | None = None
    rules: Path | None = None


# ---------------------------------------------------------------- 入口
def sentinel_replay(
    plan: ReplayPlan, settings: Settings, rules: ChainRules, tuning: Tuning
) -> Report:
    """打开两份副本回放一遍；同步、不连网，在线程里跑。

    Raises:
        ToolError: 路径不是副本、文件不存在或窗口里没有任何一轮。
        chain.errors.RuleFileError: 另一份规则文件不合格。
        chain.errors.StorageError: 链上库副本打不开。
    """
    _check_copies(plan, settings.db_url)
    try:
        with _opened(plan) as (archive, store):
            return replay_sentinels(plan, archive, store, settings, rules, tuning)
    except ArchiveError as exc:
        raise ToolError(str(exc)) from exc


def _check_copies(plan: ReplayPlan, live_url: str) -> None:
    """只收副本：线上库所在的目录一律不碰。

    打开链上库时版本落后会就地升级、还会切日志模式，对正在用的库做这些事会影响常驻服务。
    """
    live = make_url(live_url).database
    for label, path in (("归档", plan.archive), ("链上库", plan.chain_db)):
        if not path.is_file():
            raise ToolError(f"{label}副本不存在：先用 sqlite3 的 .backup 复制到临时目录")
        if live and path.resolve().parent == Path(live).resolve().parent:
            raise ToolError(f"{label}在线上库的目录里：回放只读副本，先用 .backup 复制到临时目录")
        if live and Path(live).exists() and path.samefile(live):
            raise ToolError(f"{label}就是线上库本身（经由链接）：先用 .backup 复制到临时目录")


@contextmanager
def _opened(plan: ReplayPlan) -> Iterator[tuple[ArchiveReader, ChainStore]]:
    archive = ArchiveReader(plan.archive)
    try:
        store = open_store_for_reading(f"sqlite:///{plan.chain_db.resolve()}")
        try:
            yield archive, store
        finally:
            store.close()
    finally:
        archive.close()


@contextmanager
def _quiet_engine() -> Iterator[None]:
    """回放期间不打引擎的逐轮日志：几千轮各几条，而且与线上真实触发的长得一样，容易看混。"""
    held = [(log, log.level) for log in map(logging.getLogger, _ENGINE_LOGGERS)]
    try:
        for log, _ in held:
            log.setLevel(logging.WARNING)
        yield
    finally:
        for log, level in held:
            log.setLevel(level)


def replay_sentinels(
    plan: ReplayPlan,
    archive: ArchiveReader,
    store: ChainStore,
    settings: Settings,
    rules: ChainRules,
    tuning: Tuning,
) -> Report:
    """在已经打开的副本上回放并组装报告。

    Raises:
        ToolError: 窗口里没有任何一轮。
        ArchiveError, chain.errors.StorageError: 副本读不了。
        chain.errors.RuleFileError: 另一份规则文件不合格。
    """
    cfgs = [rules.sentinels]
    if plan.rules is not None:
        cfgs.append(load_chain_sentinels(plan.rules))
    covered_ms = _chain_end(store)
    feed_cfg = FeedCfg(
        symbol=settings.symbol, fast_ms=settings.interval_s * S_MS,
        slow_ms=settings.cex_interval_s * S_MS, stale_cycles=tuning.block_stale_cycles,
        start_ms=plan.start_ms, end_ms=_earlier(plan.end_ms, covered_ms),
    )  # fmt: skip
    feed = Feed(archive, store, feed_cfg)
    if not feed.times:
        raise ToolError("这一段归档里没有任何一轮：检查 --from / --to，以及归档副本是不是空的")
    start_ms, end_ms = feed.times[0], feed.times[-1]
    seeds = seed_events(store, start_ms, cfgs)
    lanes = [Lane(cfg, ReplayLog(seeds)) for cfg in cfgs]
    windows = TradeWindows(store, settings.symbol, round(tuning.big_settle_s * S_MS))
    _log.info(
        "sentinel_replay_started", rounds=len(feed.times), start_ms=start_ms, end_ms=end_ms,
        seeds=len(seeds), rules=[cfg.rule_version for cfg in cfgs],
    )  # fmt: skip
    with _quiet_engine():
        replay_rounds(feed, windows, lanes)
    online = Online(
        events=store.sentinel_events(start_ms, end_ms + 1),
        versions=_online_versions(archive, start_ms, end_ms),
        fast_ms=feed_cfg.fast_ms,
        slow_ms=feed_cfg.slow_ms,
    )
    notes = _notes(feed, covered_ms, plan.end_ms)
    body = {
        **_head(settings.symbol, feed, lanes[0], notes),
        "archive": _archive_facts(archive, start_ms, end_ms),
        "seeded_events": len(seeds),
        **_versus_online(lanes[0], online),
        **({} if len(lanes) == 1 else {"rules_compare": _versus_rules(lanes[0], lanes[1])}),
        "digest": _digest(lanes[0].events),
        "events": [_event(event, lanes[0]) for event in lanes[0].events],
    }
    return Report(True, body)


def _earlier(asked_ms: int | None, covered_ms: int | None) -> int | None:
    known = [ms for ms in (asked_ms, covered_ms) if ms is not None]
    return min(known) if known else None


def _chain_end(store: ChainStore) -> int | None:
    """链上库副本覆盖到哪：哨兵每一轮都存一次累计状态，它的时刻就是复制前的最后一轮。"""
    record = store.load_calc_state(states.KEY_COUNTERS)
    return None if record is None else record.cursor_ms


def _online_versions(
    archive: ArchiveReader, start_ms: int, end_ms: int
) -> tuple[tuple[int, str], ...]:
    """线上各时刻的规则版本：取自当时发布的哨兵块，只留有变化的时刻。"""
    out: list[tuple[int, str]] = []
    for entry in archive.entries(_SENTINELS):
        if not start_ms <= entry.generated_ms <= end_ms:
            continue
        payload = archive.payload(_SENTINELS, entry.generated_ms)
        version = None if payload is None else payload.get("rule_version")
        if isinstance(version, str) and (not out or out[-1][1] != version):
            out.append((entry.generated_ms, version))
    return tuple(out)


# ---------------------------------------------------------------- 报告各段
def _notes(feed: Feed, covered_ms: int | None, asked_ms: int | None) -> list[str]:
    notes = [NOTE_THINNED, NOTE_FIRST, NOTE_LATE, NOTE_CONTEXT, NOTE_TRADES]
    if covered_ms is not None and covered_ms < _earlier_or(asked_ms, feed.newest_ms):
        notes.append(NOTE_CHAIN_END.format(at=fmt_utc(covered_ms)))
    return notes


def _earlier_or(asked_ms: int | None, newest_ms: int) -> int:
    return newest_ms if asked_ms is None else min(asked_ms, newest_ms)


def _head(symbol: str, feed: Feed, lane: Lane, notes: Sequence[str]) -> dict[str, Any]:
    tiers = Counter(mark.tier for mark in lane.marks)
    breaks = [
        {
            "at_ms": mark.ts_ms, "at": fmt_utc(mark.ts_ms), "gap_s": (mark.gap_ms or 0) // S_MS,
            "handled": "resumed" if mark.resumed else "baseline",
        }
        for mark in lane.marks
        if mark.resumed or (mark.baseline and mark.gap_ms is not None)
    ]  # fmt: skip
    return {
        "symbol": symbol,
        "rule_version": lane.cfg.rule_version,
        "from_ms": feed.times[0], "from": fmt_utc(feed.times[0]),
        "to_ms": feed.times[-1], "to": fmt_utc(feed.times[-1]),
        "rounds": {"total": len(feed.times), **{tier: tiers[tier] for tier in TIERS}},
        "breaks": breaks,
        "notes": list(notes),
    }  # fmt: skip


def _archive_facts(archive: ArchiveReader, start_ms: int, end_ms: int) -> dict[str, Any]:
    """窗口里各块有几份、是哪些契约版本、几份读不进来。"""
    facts: dict[str, Any] = {}
    for block in _INPUT_BLOCKS:
        found = [e for e in archive.entries(block) if start_ms <= e.generated_ms <= end_ms]
        facts[block] = {
            "count": len(found),
            "schema_versions": dict(sorted(Counter(e.schema_version for e in found).items())),
            "unreadable": archive.unreadable[block],
        }
    return facts


def _versus_online(lane: Lane, online: Online) -> dict[str, Any]:
    same, diffs = compare_online(lane, online)
    versions = [
        {"since_ms": ts_ms, "since": fmt_utc(ts_ms), "rule_version": version}
        for ts_ms, version in online.versions
    ]
    return {
        "rules": _rule_table(lane, {"replay": lane.events, "online": online.events}, diffs),
        "online": {
            "rule_versions": versions,
            "events": len(online.events),
            **_summary(same, diffs),
            "diffs": [_diff(diff, "replay", "online") for diff in diffs],
        },
    }


def _versus_rules(lane: Lane, other: Lane) -> dict[str, Any]:
    same, diffs = compare_lanes(lane, other)
    return {
        "rule_version": other.cfg.rule_version,
        "rules": _rule_table(lane, {"current": lane.events, "other": other.events}, diffs),
        **_summary(same, diffs),
        "diffs": [_diff(diff, "current", "other") for diff in diffs],
        "digest": _digest(other.events),
        "events": [_event(event, other) for event in other.events],
    }


def _rule_table(
    lane: Lane, sides: Mapping[str, Sequence[SentinelEvent]], diffs: Sequence[Diff]
) -> dict[str, dict[str, int]]:
    """各规则两边各几条、几条有差异；规则顺序即求值顺序，一条都没有的规则也列出来。"""
    counts = {side: Counter(event.rule_id for event in events) for side, events in sides.items()}
    differing = Counter(event.rule_id for d in diffs if (event := d.left or d.right) is not None)
    names = dict.fromkeys([*lane.cfg.rules, *(name for found in counts.values() for name in found)])
    return {
        name: {
            **{side: found[name] for side, found in counts.items()},
            "differing": differing[name],
        }
        for name in names
    }


def _summary(same: int, diffs: Sequence[Diff]) -> dict[str, Any]:
    """`by_reason` 只按每条的主因（第一条原因）计数，合计等于差异条数。"""
    return {
        "same": same,
        "by_kind": dict(sorted(Counter(diff.kind for diff in diffs).items())),
        "by_reason": dict(sorted(Counter(diff.reasons[0].code for diff in diffs).items())),
    }


def _diff(diff: Diff, left: str, right: str) -> dict[str, Any]:
    event = diff.left or diff.right
    if event is None:  # pragma: no cover - 构造时至少有一边
        raise ValueError("差异两边都是空的")
    kinds = {"only_left": f"only_{left}", "only_right": f"only_{right}"}
    fields = {
        name: {left: _plain(diff.left, name), right: _plain(diff.right, name)}
        for name in diff.fields
    }
    return {
        "at_ms": event.ts_ms, "at": fmt_utc(event.ts_ms), "rule_id": event.rule_id,
        "dedup_key": event.dedup_key, "title": event.title,
        "kind": kinds.get(diff.kind, diff.kind),
        f"{left}_ms": None if diff.left is None else diff.left.ts_ms,
        f"{right}_ms": None if diff.right is None else diff.right.ts_ms,
        "reasons": [asdict(reason) for reason in diff.reasons],
        **({"fields": fields} if fields else {}),
    }  # fmt: skip


def _plain(event: SentinelEvent | None, name: str) -> Any:
    return None if event is None else event.model_dump(mode="json")[name]


def _event(event: SentinelEvent, lane: Lane) -> dict[str, Any]:
    """事件原样输出；`silent` 表示依赖的数据刚出现，线上只落库、不外推。"""
    return {**event.model_dump(mode="json"), "silent": event.id in lane.silent}


def _digest(events: Sequence[SentinelEvent]) -> str:
    rows = [event.model_dump(mode="json") for event in events]
    text = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
