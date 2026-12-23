"""哨兵引擎核心：求值、去重、冷却、限量（对快照类型参数化，各服务共用）。

全部是纯函数：不碰时钟（时刻由参数传入）、网络、库；状态（近期事件）显式传入，产出的事件由
运行时落库后在下一轮再作为 `recent_events` 传回来。引擎不读快照的任何字段：本轮时刻与具备的
数据种类由调用方显式给出，快照只原样递给规则。
关键决策点都有结构化日志：每条被丢弃的候选记原因（dedup / cooldown / 超限）与其 dedup_key。

日志事件（都带 `ts_ms`，便于和回放对照）：
- `sentinel_rule_failed`（error，带堆栈）：某条规则抛异常；
- `sentinel_candidate_rejected`（warning）：候选的 rule_id / dedup_key 不合约定；
- `sentinel_candidate_hit`（debug）：规则命中的候选及其明细；
- `sentinel_candidate_dropped`（debug：dedup / cooldown；warning：unknown_rule / invalid）；
- `sentinel_event_capped`（warning）：被每轮 / 每小时上限挤掉；
- `sentinel_event`（info）：本轮发出的事件；`sentinel_round`：本轮汇总。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import ValidationError

from common.logging import get_logger
from contract import (
    SEVERITIES,
    SentinelCat,
    SentinelEvent,
    sentinel_event_id,
)
from sentinelkit.candidate import Candidate
from sentinelkit.config import EngineCfg, EngineLimits, RuleCfg
from sentinelkit.recent import Recent, index_recent
from sentinelkit.registry import Registry, RuleSpec

__all__ = ["evaluate_rules", "run"]

_log = get_logger(__name__)

_SEC_MS: Final = 1_000
_DROP_DEDUP: Final = "dedup"
_DROP_COOLDOWN: Final = "cooldown"
_DROP_UNKNOWN: Final = "unknown_rule"
_DROP_INVALID: Final = "invalid"
_ROUTINE_DROPS: Final = frozenset({_DROP_DEDUP, _DROP_COOLDOWN})
"""条件持续成立时每轮都会出现的丢弃原因：只记 debug，免得刷屏。"""
_CAP_ROUND: Final = "max_per_round"
_CAP_HOUR: Final = "max_per_hour"


# ---------------------------------------------------------------- 求值
def _well_formed(cand: object, rule_id: str) -> bool:
    """候选必须是 `Candidate`、属于这条规则、去重键形如 `"{rule_id}:…"`（冒号后非空）。"""
    prefix = f"{rule_id}:"
    return (
        isinstance(cand, Candidate)
        and cand.rule_id == rule_id
        and cand.dedup_key.startswith(prefix)
        and len(cand.dedup_key) > len(prefix)
    )


def _evaluate_one[SnapT, KindT: str](
    spec: RuleSpec[SnapT, KindT],
    snapshot: SnapT,
    prev_snapshot: SnapT | None,
    rule_cfg: RuleCfg,
    ts_ms: int,
) -> list[Candidate]:
    """对一条规则求值；它抛异常或返回的不是候选列表，都只丢它自己的。"""
    try:
        produced = list(spec.evaluate(snapshot, prev_snapshot, rule_cfg))
    except Exception as exc:
        _log.exception(
            "sentinel_rule_failed",
            rule_id=spec.rule_id,
            ts_ms=ts_ms,
            error_type=type(exc).__name__,
        )
        return []
    kept: list[Candidate] = []
    for cand in produced:
        if not _well_formed(cand, spec.rule_id):
            _log.warning(
                "sentinel_candidate_rejected",
                rule_id=spec.rule_id,
                ts_ms=ts_ms,
                got_rule_id=getattr(cand, "rule_id", None),
                dedup_key=getattr(cand, "dedup_key", None),
            )
            continue
        _log.debug(
            "sentinel_candidate_hit",
            rule_id=cand.rule_id,
            ts_ms=ts_ms,
            dedup_key=cand.dedup_key,
            severity=cand.severity,
            dir=cand.dir,
            title=cand.title,
            kv=dict(cand.kv),
        )
        kept.append(cand)
    return kept


def evaluate_rules[SnapT, KindT: str](
    snapshot: SnapT,
    prev_snapshot: SnapT | None,
    cfg: EngineCfg,
    registry: Registry[SnapT, KindT],
    *,
    ts_ms: int,
    available: frozenset[KindT],
) -> list[Candidate]:
    """按注册顺序对 `registry.runnable(available)` 里启用的规则求值，汇总候选。

    - `cfg.rules[rule_id].enabled` 为 false 的规则跳过；规则文件里没有的规则也跳过（记日志）；
    - 单条规则抛异常只丢它自己的候选（记日志，含 rule_id 与异常类型），不影响其他规则；
    - 候选的 `rule_id` 必须等于所属规则、`dedup_key` 必须以 `"{rule_id}:"` 开头，否则丢弃并记日志。

    Args:
        snapshot: 本轮快照，类型由调用方的服务自己定；引擎只把它递给规则。
        prev_snapshot: 上一轮的同类快照；进程刚启动 / 回放第一步为 None。
        ts_ms: 本轮时刻（只用于日志，与 `run` 的 `now_ms` 传同一个值）。
        available: 本轮实际具备的数据种类；依赖不全的规则跳过。

    Returns:
        候选列表，顺序 = 规则注册顺序 × 规则内部顺序（确定性的）。
    """
    out: list[Candidate] = []
    disabled: list[str] = []
    for spec in registry.runnable(available):
        rule_cfg = cfg.rules.get(spec.rule_id)
        if rule_cfg is None:
            _log.warning("sentinel_rule_not_configured", rule_id=spec.rule_id, ts_ms=ts_ms)
            continue
        if not rule_cfg.enabled:
            disabled.append(spec.rule_id)
            continue
        out.extend(_evaluate_one(spec, snapshot, prev_snapshot, rule_cfg, ts_ms))
    _log.debug(
        "sentinel_rules_evaluated",
        ts_ms=ts_ms,
        has_prev=prev_snapshot is not None,
        available=sorted(available),
        skipped=list(registry.skipped(available)),
        disabled=disabled,
        candidates=dict(Counter(cand.rule_id for cand in out)),
    )
    return out


# ---------------------------------------------------------------- 去重 / 冷却 / 限量
def _drop_reason(
    cand: Candidate, rule_cfg: RuleCfg, recent: Recent, taken: set[str], now_ms: int
) -> str | None:
    """候选该不该丢：先去重（含本轮已接受的同键、与本轮同刻的已存事件），再看规则冷却。

    冷却按「规则 + 方向」计：同一规则、同一方向最近一条事件还在冷却期内才丢。
    """
    if cand.dedup_key in taken:
        return _DROP_DEDUP
    last_same_key = recent.last_by_key.get(cand.dedup_key)
    if last_same_key is not None and (
        last_same_key > now_ms - rule_cfg.dedup_s * _SEC_MS or last_same_key == now_ms
    ):
        return _DROP_DEDUP
    last_same_lane = recent.last_by_lane.get((cand.rule_id, cand.dir))
    if (
        rule_cfg.cooldown_s > 0
        and last_same_lane is not None
        and last_same_lane > now_ms - rule_cfg.cooldown_s * _SEC_MS
    ):
        return _DROP_COOLDOWN
    return None


def _to_event(
    cand: Candidate, cat: SentinelCat, now_ms: int, rule_version: str, context: str | None
) -> SentinelEvent | None:
    """候选 → 事件；不符合契约（文本含换行、价格非正等）返回 None。"""
    try:
        return SentinelEvent(
            id=sentinel_event_id(cand.dedup_key, now_ms),
            ts_ms=now_ms,
            cat=cat,
            rule_id=cand.rule_id,
            rule_version=rule_version,
            dir=cand.dir,
            severity=cand.severity,
            price=cand.price,
            title=cand.title,
            lines=cand.lines,
            context=context,
            kv=cand.kv,
            dedup_key=cand.dedup_key,
        )
    except ValidationError as exc:
        _log.warning(
            "sentinel_candidate_dropped",
            reason=_DROP_INVALID,
            rule_id=cand.rule_id,
            dedup_key=cand.dedup_key,
            ts_ms=now_ms,
            error_count=exc.error_count(),
        )
        return None


def _log_drop(cand: Candidate, reason: str, now_ms: int) -> None:
    emit = _log.debug if reason in _ROUTINE_DROPS else _log.warning
    emit(
        "sentinel_candidate_dropped",
        reason=reason,
        rule_id=cand.rule_id,
        dedup_key=cand.dedup_key,
        severity=cand.severity,
        ts_ms=now_ms,
    )


def _accept(
    candidates: Sequence[Candidate],
    recent: Recent,
    now_ms: int,
    cfg: EngineCfg,
    cats: Mapping[str, SentinelCat],
    context: str | None,
) -> tuple[list[SentinelEvent], Counter[str]]:
    """去重与冷却之后、限量之前的事件（按候选原顺序）与各丢弃原因的条数。"""
    events: list[SentinelEvent] = []
    taken: set[str] = set()
    dropped: Counter[str] = Counter()
    for cand in candidates:
        rule_cfg = cfg.rules.get(cand.rule_id)
        cat = cats.get(cand.rule_id)
        if rule_cfg is None or cat is None:
            dropped[_DROP_UNKNOWN] += 1
            _log_drop(cand, _DROP_UNKNOWN, now_ms)
            continue
        reason = _drop_reason(cand, rule_cfg, recent, taken, now_ms)
        if reason is not None:
            dropped[reason] += 1
            _log_drop(cand, reason, now_ms)
            continue
        event = _to_event(cand, cat, now_ms, cfg.rule_version, context)
        if event is None:
            dropped[_DROP_INVALID] += 1
            continue
        events.append(event)
        taken.add(cand.dedup_key)
    return events, dropped


def _cap_reason(rank: int, kept: int, recent: Recent, limits: EngineLimits) -> str | None:
    """这一条该不该被限量挤掉；`kept` 是本轮已保留的条数（按严重度从高到低遍历，都不低于它）。"""
    if kept >= limits.max_per_round:
        return _CAP_ROUND
    if recent.hour_used(rank) + kept >= limits.max_per_hour:
        return _CAP_HOUR
    return None


def _apply_caps(
    events: list[SentinelEvent], recent: Recent, cfg: EngineCfg, now_ms: int
) -> list[SentinelEvent]:
    """每轮与滚动一小时的总量上限：严重度高者优先、同级按原顺序，结果仍按原顺序。

    每小时上限按严重度分层：某一级的事件只和「近一小时内同级及更高级」的事件（加上本轮已保留
    的）抢 `max_per_hour` 个名额——info 记满一小时挤不掉 warn / alert，warn 记满挤不掉 alert。
    """
    limits = cfg.engine
    ranked = sorted(range(len(events)), key=lambda i: (-SEVERITIES.index(events[i].severity), i))
    keep: set[int] = set()
    for position in ranked:
        event = events[position]
        rank = SEVERITIES.index(event.severity)
        reason = _cap_reason(rank, len(keep), recent, limits)
        if reason is None:
            keep.add(position)
            continue
        _log.warning(
            "sentinel_event_capped",
            reason=reason,
            rule_id=event.rule_id,
            dedup_key=event.dedup_key,
            severity=event.severity,
            ts_ms=now_ms,
            kept_this_round=len(keep),
            used_this_hour=recent.hour_used(rank),
            max_per_round=limits.max_per_round,
            max_per_hour=limits.max_per_hour,
        )
    return [event for position, event in enumerate(events) if position in keep]


def _clean_context(context: str | None, now_ms: int) -> str | None:
    """上下文行原样使用；含换行则不符合契约，宁可不带也不让整轮事件作废。"""
    if context is not None and "\n" in context:
        _log.warning("sentinel_context_rejected", ts_ms=now_ms, length=len(context))
        return None
    return context


def run[SnapT, KindT: str](
    candidates: Sequence[Candidate],
    recent_events: Sequence[SentinelEvent],
    now_ms: int,
    cfg: EngineCfg,
    registry: Registry[SnapT, KindT],
    *,
    context: str | None = None,
) -> list[SentinelEvent]:
    """把候选变成本轮要发出的事件：去重、按规则冷却、总量限制、附加上下文行。

    处理顺序（确定性的，回放两次结果逐字节相同）：
    1. 去重：候选的 `dedup_key` 在 `recent_events`（或本轮已接受的事件）里存在，且那条事件的
       `ts_ms > now_ms − dedup_s × 1000` → 丢弃；本轮已接受的同键、以及与本轮同刻的已存事件
       不论 `dedup_s` 多小都算重复（否则事件 id 会撞）；
    2. 规则冷却：`cooldown_s > 0` 且同一 `rule_id`、**同一方向**最近一条事件的
       `ts_ms > now_ms − cooldown_s × 1000` → 丢弃（反方向的事件是另一件事，不受这条冷却约束）；
       同一轮内同一规则有多个候选时，冷却只约束「上一轮及以前」（`ts_ms < now_ms`）的事件，
       本轮的都保留；
    3. 每轮上限 `engine.max_per_round` 与滚动一小时上限 `engine.max_per_hour`：按严重度高者优先
       （alert > warn > info）、同级按候选原顺序保留，被挤掉的记日志。每小时上限按严重度分层——
       某一级的候选只和 `recent_events` 里近一小时**同级及更高级**的事件（加上本轮已保留的）抢
       名额，所以 info 记满一小时不会挤掉 warn / alert；
    4. 产出事件：`ts_ms = now_ms`，`id = contract.sentinel_event_id(dedup_key, now_ms)`，
       `cat` 取规则类别（`registry` 里的注册信息），`rule_version = cfg.rule_version`，
       `context` 原样附上（含换行的上下文不符合契约，改为不带）。

    规则文件或注册表里没有的 `rule_id`、以及不符合事件契约的候选（文本含换行、价格非正）单独
    丢弃并记日志，不影响同一轮的其他候选，也不占用总量上限。

    Args:
        candidates: 本轮候选，`evaluate_rules` 的输出。
        recent_events: 近期已落库的事件（至少覆盖 `engine.recent_window_h`），顺序不限。
        now_ms: 本轮时刻。
        cfg: 引擎与规则配置。
        registry: 规则注册表（提供规则 → 类别）。
        context: 本轮的上下文行，附在每条事件上；没有为 None。

    Returns:
        本轮新事件，按候选原顺序。不含任何 `recent_events` 里的事件。
    """
    if not candidates:
        return []
    recent = index_recent(recent_events, now_ms)
    cats = {spec.rule_id: spec.cat for spec in registry.specs}
    shown_context = _clean_context(context, now_ms)
    accepted, dropped = _accept(candidates, recent, now_ms, cfg, cats, shown_context)
    events = _apply_caps(accepted, recent, cfg, now_ms)
    for event in events:
        _log.info(
            "sentinel_event",
            id=event.id,
            ts_ms=now_ms,
            cat=event.cat,
            rule_id=event.rule_id,
            severity=event.severity,
            dir=event.dir,
            dedup_key=event.dedup_key,
        )
    capped = len(accepted) - len(events)
    summary = _log.info if events or capped else _log.debug
    summary(
        "sentinel_round",
        ts_ms=now_ms,
        candidates=len(candidates),
        recent=len(recent_events),
        used_this_hour=recent.hour_used(0),
        dropped=dict(dropped),
        capped=capped,
        emitted=len(events),
    )
    return events
