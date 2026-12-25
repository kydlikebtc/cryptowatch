"""两串哨兵事件的逐条对照，以及每条差异的原因（P6 规格 4.3，纯函数）。

原因只写有依据的：去重、冷却、限量、断档、缺数据都能从事件表与每一轮的概况里查证；查不到依据而两边
规则版本不同的，如实写「规则版本不同」；再没有就写「没能归因」，不编一个。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from chain.runtime.sentinel_feed import TIERS
from chain.runtime.sentinel_replay import Lane, RoundMark
from chain.runtime.tuning import HOUR_MS, S_MS
from chain.sentinel import LATE_SUFFIX, default_registry, is_late, twin_key
from chain.sentinel.texts import fmt_utc
from contract import SEVERITIES, SentinelEvent
from sentinelkit import EngineCfg

__all__ = ["Diff", "Online", "Reason", "compare_lanes", "compare_online"]

DiffKind = Literal["shifted", "changed", "only_left", "only_right"]
"""时刻不同 / 时刻相同而内容不同 / 只有左边有 / 只有右边有。"""

_NEEDS: Final = {spec.rule_id: spec.needs for spec in default_registry().specs}
_COMPARED: Final = ("title", "severity", "dir", "price", "lines", "kv", "dedup_key")
"""对照的字段。`context` 不比：回放没有当时的上下文句；`rule_version` 另列。去重键只差迟到标记。"""
_LIQ_RULE: Final = "hl_whale_liq"
"""回放不知道它的成交时刻，也就分不清迟没迟到；聪明钱动作的成交时刻写在块里，两边一致。"""
_PHASE_MS: Final = 1_500
"""轮次的间隔偏离整数个周期超过它，说明计时重新开始过：进程重启，或机器休眠后醒来。"""
_SLOW_KINDS: Final = frozenset({"cex", "liq_est"})
_ARCHIVED: Final[frozenset[str]] = frozenset({"hl", "cex", "liq_est", "health"})
"""取自归档的数据种类。"""


@dataclass(frozen=True, slots=True)
class Reason:
    """一条原因：机器可读的代号，与给人看的一句话。"""

    code: str
    text: str


@dataclass(frozen=True, slots=True)
class Diff:
    """一条差异；`left` / `right` 是两边对应的事件，只在一边有时另一边为 None。"""

    kind: DiffKind
    left: SentinelEvent | None
    right: SentinelEvent | None
    reasons: tuple[Reason, ...]
    fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Online:
    """线上那一边：同期落库的事件，与各时刻用的规则版本。

    Attributes:
        versions: (从这一刻起, 规则版本)，升序；取自归档里的哨兵块。
        fast_ms, slow_ms: 快、慢车道的周期。
    """

    events: tuple[SentinelEvent, ...]
    versions: tuple[tuple[int, str], ...]
    fast_ms: int
    slow_ms: int

    def version_at(self, ts_ms: int) -> str | None:
        """那一刻线上用的规则版本；归档里查不到为 None。"""
        at = bisect_right(self.versions, ts_ms, key=lambda row: row[0])
        return self.versions[max(0, at - 1)][1] if self.versions else None

    def ever_reported(self, rule_id: str, version: str) -> bool:
        """这段时间里，线上用这个规则版本时报没报过这条规则。"""
        return any((e.rule_id, e.rule_version) == (rule_id, version) for e in self.events)


# ---------------------------------------------------------------- 配对
def _dedup_ms(cfg: EngineCfg, rule_id: str) -> int:
    rule = cfg.rules.get(rule_id)
    return HOUR_MS if rule is None else round(rule.dedup_s * S_MS)


def _pairs(
    left: Sequence[SentinelEvent], right: Sequence[SentinelEvent], cfg: EngineCfg
) -> list[tuple[SentinelEvent | None, SentinelEvent | None]]:
    """按去重键配对：同一个键在去重期内是同一件事，时刻可以不同；配不上的一边为 None。

    迟到标记不参与：同一条强平线上带、回放不带，仍是同一件事。
    """
    waiting: dict[str, list[SentinelEvent]] = defaultdict(list)
    for event in right:
        waiting[event.dedup_key.removesuffix(LATE_SUFFIX)].append(event)
    out: list[tuple[SentinelEvent | None, SentinelEvent | None]] = []
    for event in left:
        rows, ts_ms = waiting[event.dedup_key.removesuffix(LATE_SUFFIX)], event.ts_ms
        best = min(rows, key=lambda row: abs(row.ts_ms - ts_ms), default=None)
        reach = max(1, _dedup_ms(cfg, event.rule_id))
        if best is not None and abs(best.ts_ms - ts_ms) < reach:
            rows.remove(best)
            out.append((event, best))
        else:
            out.append((event, None))
    out += [(None, event) for rows in waiting.values() for event in rows]
    return sorted(out, key=_order)


def _order(pair: tuple[SentinelEvent | None, SentinelEvent | None]) -> tuple[int, str]:
    event = pair[0] or pair[1]
    return (0, "") if event is None else (event.ts_ms, event.id)


def _changed(left: SentinelEvent, right: SentinelEvent) -> tuple[str, ...]:
    return tuple(name for name in _COMPARED if getattr(left, name) != getattr(right, name))


# ---------------------------------------------------------------- 引擎挡下的
def _blocked(event: SentinelEvent, seen: Sequence[SentinelEvent], cfg: EngineCfg) -> Reason | None:
    """`seen` 那一边在这一刻会不会被去重、冷却或限量挡下；都不会为 None。

    口径同 `SentinelJudge`：去重认得同一件事的两个键；按时的不看迟到的，迟到的两种都看。
    """
    now_ms, rule = event.ts_ms, cfg.rules.get(event.rule_id)
    if rule is None:
        return None
    before = [row for row in seen if row.ts_ms <= now_ms]
    keys = {event.dedup_key, twin_key(event.dedup_key)}
    same = [
        row.ts_ms
        for row in before
        if row.dedup_key in keys and row.ts_ms > now_ms - rule.dedup_s * S_MS
    ]
    if same:
        return Reason("dedup", f"{fmt_utc(max(same))} 已经报过同一件事，去重期内不再报")
    if not is_late(event.dedup_key):
        before = [row for row in before if not is_late(row.dedup_key)]
    cooling = [
        row.ts_ms
        for row in before
        if (row.rule_id, row.dir) == (event.rule_id, event.dir)
        and now_ms - rule.cooldown_s * S_MS < row.ts_ms < now_ms
    ]
    if cooling:
        return Reason("cooldown", f"{fmt_utc(max(cooling))} 刚报过同方向的一条，还在冷却期")
    return _capped(event, before, cfg)


def _capped(event: SentinelEvent, before: Sequence[SentinelEvent], cfg: EngineCfg) -> Reason | None:
    """每轮上限是按时的、迟到的各算各的，每小时上限迟到的要和按时的一起算。"""
    now_ms, rank, limits = event.ts_ms, SEVERITIES.index(event.severity), cfg.engine
    peers = [row for row in before if SEVERITIES.index(row.severity) >= rank]
    late = is_late(event.dedup_key)
    this_round = [row for row in peers if row.ts_ms == now_ms and is_late(row.dedup_key) == late]
    if len(this_round) >= limits.max_per_round:
        return Reason("cap_round", f"这一轮已满 {limits.max_per_round} 条，被每轮上限挤掉")
    hour = sum(1 for row in peers if row.ts_ms > now_ms - HOUR_MS)
    if hour >= limits.max_per_hour:
        return Reason(
            "cap_hour", f"近一小时已有 {hour} 条，被每小时 {limits.max_per_hour} 条的上限挤掉"
        )
    return None


def _blocked_if_late(
    event: SentinelEvent, seen: Sequence[SentinelEvent], cfg: EngineCfg
) -> Reason | None:
    """回放里没带标记的强平，线上可能判成迟到，那样还要和别的迟到的抢名额；只能说到「若是」。"""
    if event.rule_id != _LIQ_RULE or is_late(event.dedup_key):
        return None
    late = event.model_copy(update={"dedup_key": twin_key(event.dedup_key)})
    found = _blocked(late, seen, cfg)
    return None if found is None else Reason(found.code, f"线上若把它判成迟到：{found.text}")


def _logged(lane: Lane, event: SentinelEvent) -> tuple[SentinelEvent, ...]:
    """这一遍回放到这一刻为止、还管得着它的事件：去重期、冷却期与每小时限量都要够得着。"""
    rule = lane.cfg.rules[event.rule_id]
    reach_ms = max(HOUR_MS, round(max(rule.dedup_s, rule.cooldown_s) * S_MS))
    return lane.log.sentinel_events(event.ts_ms - reach_ms, event.ts_ms + 1)


def _held_back(event: SentinelEvent, lane: Lane, slack_ms: int) -> Reason | None:
    """这一刻前后它在这一遍回放里当过候选的话，是被什么挡下的；按回放认得的那个键判。"""
    for key in (event.dedup_key, twin_key(event.dedup_key)):
        if lane.proposed_near(key, event.ts_ms, slack_ms):
            cand = event.model_copy(update={"dedup_key": key})
            return _blocked(cand, _logged(lane, cand), lane.cfg)
    return None


# ---------------------------------------------------------------- 回放那一边为什么没有
def _why_not_replayed(event: SentinelEvent, lane: Lane, online: Online) -> tuple[Reason, ...]:
    """线上在 `event.ts_ms` 报了、回放这一刻没报的原因。"""
    now_ms, rule = event.ts_ms, lane.cfg.rules.get(event.rule_id)
    if rule is None or not rule.enabled:
        return (Reason("rule_off", "回放用的规则文件里没有这条规则，或把它停用了"),)
    found = _round_reason(event, lane.mark_at(now_ms))
    if found is None:
        found = _held_back(event, lane, 2 * online.fast_ms)
    return _with_version(() if found is None else (found,), event, lane, online)


def _round_reason(event: SentinelEvent, mark: RoundMark | None) -> Reason | None:
    """归档这一刻的状况能不能解释。"""
    if mark is None:
        return Reason("no_round", "归档里一轮都没有")
    apart_ms = abs(mark.ts_ms - event.ts_ms)
    if mark.tier != "full" and apart_ms > 0:
        return Reason(
            "thinned", f"这一段归档已抽稀（约每 {TIERS[mark.tier] // 60_000} 分钟一份），没有这一轮"
        )
    if apart_ms > _PHASE_MS:
        return Reason("no_round", f"归档里没有这一轮，最近的一份差 {apart_ms // S_MS} 秒")
    if mark.baseline:
        return Reason("baseline", "回放在这一轮没有上一轮可比，只作基线")
    missing = sorted(_NEEDS.get(event.rule_id, frozenset()) - mark.kinds)
    if missing:
        return Reason("no_data", f"归档里这一刻没有可用的数据：{'、'.join(missing)}")
    return None


def _thinned_around(event: SentinelEvent, lane: Lane) -> Reason | None:
    """这一轮还在、但前后几轮被抽掉了：上一轮换了，连续轮数也数不全。大额成交不取自归档，不受影响。"""
    mark = lane.mark_at(event.ts_ms)
    if mark is None or mark.tier == "full" or not _NEEDS.get(event.rule_id, _ARCHIVED) & _ARCHIVED:
        return None
    return Reason(
        "thinned",
        "这一段归档已抽稀，前后几轮不在：看「刚发生」或「连续几轮」的条件会早报、晚报或不报",
    )


def _with_version(
    found: Sequence[Reason], event: SentinelEvent, lane: Lane, online: Online
) -> tuple[Reason, ...]:
    """附上抽稀与规则版本的影响；一条依据都没有时如实说没能归因。"""
    mine = lane.cfg.rule_version
    version = online.version_at(event.ts_ms) or event.rule_version
    thinned = None if found else _thinned_around(event, lane)
    reasons = [reason for reason in (*found, thinned) if reason is not None]
    if version != mine:
        text = f"线上当时用的是 {version}，回放用的是 {mine}：规则、门槛或口径可能不同"
        fresh = not online.ever_reported(event.rule_id, version)
        if fresh:
            text += "；线上用那个版本时一条都没报过这条规则，可能当时还没有它"
        # 抽稀只是「可能有影响」：线上那个版本从没报过这条规则时，版本才更像主因
        reasons.insert(0 if fresh and not found else len(reasons), Reason("rule_version", text))
    return tuple(reasons) or (
        Reason("unexplained", "没能归因：两边规则版本相同，也不是去重或缺数据"),
    )


# ---------------------------------------------------------------- 线上为什么没有
def _why_not_online(event: SentinelEvent, lane: Lane, online: Online) -> tuple[Reason, ...]:
    """回放在 `event.ts_ms` 报了、线上这一刻没报的原因。"""
    found = (
        _blocked(event, online.events, lane.cfg)
        or _after_restart(event, lane, online)
        or _blocked_if_late(event, online.events, lane.cfg)
    )
    return _with_version(() if found is None else (found,), event, lane, online)


def _after_restart(event: SentinelEvent, lane: Lane, online: Online) -> Reason | None:
    """线上刚重启过：旧版本重启后每类数据第一次出现只作基线。"""
    slow = bool(_NEEDS.get(event.rule_id, frozenset()) & _SLOW_KINDS)
    reach_ms = 2 * online.slow_ms if slow else 0
    at = bisect_right(lane.marks, event.ts_ms, key=lambda mark: mark.ts_ms)
    for mark in reversed(lane.marks[:at]):
        if mark.ts_ms < event.ts_ms - reach_ms:
            return None
        if _restarted(mark, online.fast_ms):
            gap = f"{(mark.gap_ms or 0) / S_MS:.0f} 秒"
            return Reason(
                "online_restart",
                f"{fmt_utc(mark.ts_ms)} 那一轮距上一轮 {gap}，计时重新开始过（重启或休眠）："
                "线上在那之后第一次拿到这类数据时没有可比的上一轮",
            )
    return None


def _restarted(mark: RoundMark, fast_ms: int) -> bool:
    if mark.gap_ms is None or mark.tier != "full":
        return False
    cycles = max(1, round(mark.gap_ms / fast_ms))
    return abs(mark.gap_ms - cycles * fast_ms) > _PHASE_MS


# ---------------------------------------------------------------- 对照
def _shift_reasons(
    ours: SentinelEvent, theirs: SentinelEvent, lane: Lane, online: Online
) -> tuple[Reason, ...]:
    """同一件事两边时刻不同：看先报的那一刻，另一边为什么没有。"""
    if ours.ts_ms < theirs.ts_ms:
        reasons = _why_not_online(ours, lane, online)
    else:
        reasons = _why_not_replayed(theirs, lane, online)
    slow = bool(_NEEDS.get(ours.rule_id, frozenset()) & _SLOW_KINDS)
    apart_ms = abs(ours.ts_ms - theirs.ts_ms)
    if slow and apart_ms <= 2 * online.fast_ms and reasons[0].code in ("unexplained", "no_round"):
        text = "归档记的是慢块发布的时刻，线上用上它的那一轮可能早一轮或晚一轮"
        return (Reason("slow_block_timing", text),)
    return reasons


def compare_online(lane: Lane, online: Online) -> tuple[int, tuple[Diff, ...]]:
    """回放（左）与线上（右）逐条对照；返回完全一致的条数与全部差异，按时刻升序。"""
    same = 0
    diffs: list[Diff] = []
    for ours, theirs in _pairs(lane.events, online.events, lane.cfg):
        if ours is not None and theirs is not None:
            fields = _changed(ours, theirs)
            if ours.ts_ms != theirs.ts_ms:
                reasons = _shift_reasons(ours, theirs, lane, online)
                diffs.append(Diff("shifted", ours, theirs, reasons, fields))
            elif fields:
                reasons = _with_version(_wording(ours, theirs), theirs, lane, online)
                diffs.append(Diff("changed", ours, theirs, reasons, fields))
            else:
                same += 1
        elif ours is not None:
            diffs.append(Diff("only_left", ours, None, _why_not_online(ours, lane, online)))
        elif theirs is not None:
            diffs.append(Diff("only_right", None, theirs, _why_not_replayed(theirs, lane, online)))
    return same, tuple(diffs)


def _wording(ours: SentinelEvent, theirs: SentinelEvent) -> list[Reason]:
    """文案里多出来的行各是什么来历，两种可以同时有；两边一模一样的行不是原因。"""
    # 同时有的情形：睡了十几分钟，线上没重启、还记得成交时刻，回放却把断档当重启
    fill = "强平的实际成交时刻只在当时的进程内存里：回放写不出实际时段那一行，也标不了迟到"
    resume = "重启（或断档）后的第一轮，文案会多一行说明：两边的这一行不同"
    known = {"实际强平在": Reason("fill_time", fill), "重启后发现": Reason("resume_note", resume)}
    return [
        reason
        for prefix, reason in known.items()
        if [line for line in ours.lines if line.startswith(prefix)]
        != [line for line in theirs.lines if line.startswith(prefix)]
    ]


def compare_lanes(left: Lane, right: Lane) -> tuple[int, tuple[Diff, ...]]:
    """同一批输入上两份规则的逐条对照；数据相同，差异只能来自规则文件。"""
    same = 0
    diffs: list[Diff] = []
    for a, b in _pairs(left.events, right.events, left.cfg):
        if a is not None and b is not None:
            fields = _changed(a, b)
            if a.ts_ms == b.ts_ms and not fields:
                same += 1
                continue
            if a.ts_ms == b.ts_ms:
                diffs.append(
                    Diff("changed", a, b, _settings_reason(a.rule_id, left, right), fields)
                )
                continue
            first, late = (a, right) if a.ts_ms < b.ts_ms else (b, left)
            diffs.append(Diff("shifted", a, b, _why_other_rules(first, late, left, right), fields))
        elif a is not None:
            diffs.append(Diff("only_left", a, None, _why_other_rules(a, right, left, right)))
        elif b is not None:
            diffs.append(Diff("only_right", None, b, _why_other_rules(b, left, left, right)))
    return same, tuple(diffs)


def _why_other_rules(
    event: SentinelEvent, absent: Lane, left: Lane, right: Lane
) -> tuple[Reason, ...]:
    """`absent` 那份规则在这一刻没报的原因。"""
    rule = absent.cfg.rules.get(event.rule_id)
    if rule is None or not rule.enabled:
        return (Reason("rule_off", f"{absent.cfg.rule_version} 里停用了这条规则"),)
    found = _held_back(event, absent, 0)
    return _settings_reason(event.rule_id, left, right) if found is None else (found,)


def _settings_reason(rule_id: str, left: Lane, right: Lane) -> tuple[Reason, ...]:
    changes = _settings_diff(rule_id, left.cfg, right.cfg)
    if not changes:
        return (Reason("unexplained", "没能归因：两份文件里这条规则的设置相同"),)
    return (Reason("rule_settings", "这条规则的设置不同：" + "；".join(changes)),)


def _settings_diff(rule_id: str, left: EngineCfg, right: EngineCfg) -> list[str]:
    a, b = left.rules.get(rule_id), right.rules.get(rule_id)
    if a is None or b is None:
        return ["只有一份文件里有这条规则"]
    plain: Mapping[str, tuple[object, object]] = {
        name: (getattr(a, name), getattr(b, name)) for name in ("severity", "dedup_s", "cooldown_s")
    }
    params = {
        name: (a.params.get(name), b.params.get(name)) for name in sorted({*a.params, *b.params})
    }
    return [f"{name} {x} → {y}" for name, (x, y) in {**plain, **params}.items() if x != y]
