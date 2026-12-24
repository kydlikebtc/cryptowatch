"""阶段停留（规格 08 第 4 节）：每个合约何时进入当前阶段、由哪个阶段进入。

对照对象是库里的 `stage_spells`（每个合约最近一次停留的阶段）：

- 同一阶段、中断不超过 `stage_gap_min` 分钟：算一直都在，进入时刻不变。
- 换了阶段，或该合约断档太久之后又出现：算**进入**，进入时刻是本轮；断档太久时来源阶段不明。
- 某所在本轮之前没有任何记录（第一次运行、从旧版升级），或整所断档超过 `stage_gap_min`：
  看到的阶段可能早就开始了。这一轮只记下现状，进入时刻留空、也不算进入，之后换阶段才有确切时刻。
- 某所本轮整体失败：调用方不把它交进来，它的记录原样不动。
- 某合约的评分输入不全（单项请求失败等）：缺的项按 0 分算，阶段只可能偏低。这时看到的**掉档**不
  采信，当作这一轮没见到它；否则一次共用请求失败就会让大批标的「离开又进入」。压到容忍时长为止。

时间差按整分钟比较：每轮的开始时刻会漂几毫秒到几秒，正好漏掉 `stage_gap_min` 时不该算中断。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from typing import Final, Literal

from common.logging import get_logger
from contract import Exchange, SignalRules, SqueezeCandidate, StageCode
from squeeze.scoring import ScoreInput
from squeeze.stage import STAGE_ORDER
from squeeze.storage import ContractKey, SqueezeRepo, StageSpell

_log = get_logger(__name__)
_MIN_MS: Final = 60_000
_NO_SIGNAL_STAGE: Final = "WATCH"
_SCORE_FREE_STAGE: Final = "PUMPING"
_MAX_IDS_IN_LOG: Final = 10
_SCORE_INPUTS: Final = tuple(f.name for f in fields(ScoreInput) if f.name != "has_spot")
"""候选里可能缺的评分输入（字段名与 `ScoreInput` 相同）；`has_spot` 缺没缺只有调用方知道。"""

BaselineReason = Literal["no_history", "interrupted"]
"""no_history 该所没有任何阶段记录；interrupted 该所断档超过容忍时长。"""


@dataclass(frozen=True, slots=True)
class StageBaseline:
    """某所这一轮只记现状：进入时刻不明，不算进入。"""

    exchange: Exchange
    reason: BaselineReason
    last_round_ms: int | None
    """该所上一次成功评分的轮次时刻；没有过为 None。"""
    contracts: int
    active: int
    """其中处于非 WATCH 阶段的合约数（按「只在进入时记信号」的规则，这些不会产生信号）。"""


@dataclass(frozen=True, slots=True)
class StageTracking:
    """一轮评分对照阶段记录的结果。"""

    spells: tuple[StageSpell, ...]
    """本轮评过分的合约的最新记录，待写库。"""
    entries: Mapping[ContractKey, StageCode | None]
    """本轮进入了新阶段的合约 → 之前的阶段（不明为 None）。含进入 WATCH 的。"""
    baselines: tuple[StageBaseline, ...]
    held: tuple[ContractKey, ...] = ()
    """评分输入不全、看起来掉了档，本轮不采信的合约；它们的记录原样不动。"""

    def stamp(self, candidates: Sequence[SqueezeCandidate]) -> tuple[SqueezeCandidate, ...]:
        """给候选填上进入当前阶段的时刻；不明的保持 None。"""
        entered = {spell.key: spell.entered_ms for spell in self.spells}
        return tuple(
            c.model_copy(update={"stage_entered_ms": entered.get((c.exchange, c.inst_id))})
            for c in candidates
        )


def understated(
    candidates: Sequence[SqueezeCandidate], *, spot_known: bool
) -> frozenset[ContractKey]:
    """分数可能偏低的合约：有评分输入没取到，或现货清单没取到（一律按有现货算）。"""
    return frozenset(
        (c.exchange, c.inst_id)
        for c in candidates
        if not spot_known or any(getattr(c, name) is None for name in _SCORE_INPUTS)
    )


def _fell(cand: SqueezeCandidate, old: StageSpell) -> bool:
    """是否掉到了更靠后的阶段；离开主升只看涨幅，与分数无关，不算在内。"""
    return old.stage_code != _SCORE_FREE_STAGE and (
        STAGE_ORDER.index(cand.stage_code) > STAGE_ORDER.index(old.stage_code)
    )


def _within_gap(last_seen_ms: int, now_ms: int, gap_min: int) -> bool:
    return (now_ms - last_seen_ms) // _MIN_MS <= gap_min


def _next_spell(
    cand: SqueezeCandidate, old: StageSpell | None, *, now_ms: int, observed: bool
) -> tuple[StageSpell, bool]:
    """该合约的新记录，以及这次算不算进入。

    Args:
        old: 没有断档的旧记录；断档太久或没见过为 None。
        observed: 该所一直有人看着（没有断档）——只有这样，新阶段才算亲眼看到它进入。
    """
    stays = old is not None and old.stage_code == cand.stage_code
    entered_ms = old.entered_ms if old is not None and stays else (now_ms if observed else None)
    spell = StageSpell(
        exchange=cand.exchange,
        inst_id=cand.inst_id,
        stage_code=cand.stage_code,
        entered_ms=entered_ms,
        last_seen_ms=now_ms,
    )
    return spell, observed and not stays


def _baseline(
    exchange: Exchange, candidates: Sequence[SqueezeCandidate], last_round_ms: int | None
) -> StageBaseline:
    return StageBaseline(
        exchange=exchange,
        reason="no_history" if last_round_ms is None else "interrupted",
        last_round_ms=last_round_ms,
        contracts=len(candidates),
        active=sum(c.stage_code != _NO_SIGNAL_STAGE for c in candidates),
    )


def track_stages(
    scored: Mapping[Exchange, Sequence[SqueezeCandidate]],
    known: Sequence[StageSpell],
    *,
    now_ms: int,
    gap_min: int,
    understated: Collection[ContractKey] = frozenset(),
) -> StageTracking:
    """对照旧记录算出新记录与进入（纯函数）。

    Args:
        scored: 本轮**没有整体失败**的交易所 → 它评过分的全部合约（含不进榜单的 WATCH：
            少了它们就看不到「由 WATCH 进入」）。
        known: 库里的全部阶段记录。
        now_ms: 本轮时刻。
        gap_min: 中断不超过这么多分钟算连续。
        understated: 其中分数可能偏低的合约（见同名函数）：掉档不采信。
    """
    recent = {s.key: s for s in known if _within_gap(s.last_seen_ms, now_ms, gap_min)}
    spells: list[StageSpell] = []
    entries: dict[ContractKey, StageCode | None] = {}
    baselines: list[StageBaseline] = []
    held: list[ContractKey] = []
    for exchange, candidates in scored.items():
        last_round_ms = max((s.last_seen_ms for s in known if s.exchange == exchange), default=None)
        observed = last_round_ms is not None and _within_gap(last_round_ms, now_ms, gap_min)
        if candidates and not observed:
            baselines.append(_baseline(exchange, candidates, last_round_ms))
        for cand in candidates:
            key = (cand.exchange, cand.inst_id)
            old = recent.get(key)
            if old is not None and key in understated and _fell(cand, old):
                held.append(key)
                continue
            spell, entered = _next_spell(cand, old, now_ms=now_ms, observed=observed)
            spells.append(spell)
            if entered:
                entries[key] = None if old is None else old.stage_code
    return StageTracking(tuple(spells), entries, tuple(baselines), tuple(held))


def _log_baselines(tracking: StageTracking, rules: SignalRules, now_ms: int) -> None:
    held = not rules.repeat_in_stage
    for b in tracking.baselines:
        # 中断会让这一轮不出信号，要看得见；第一次运行属于正常，旧规则不靠进入记信号，都只作记录。
        log = _log.warning if held and b.reason == "interrupted" else _log.info
        log(
            "stage_baseline_only",
            exchange=b.exchange,
            reason=b.reason,
            contracts=b.contracts,
            active=b.active,
            silent_min=None if b.last_round_ms is None else (now_ms - b.last_round_ms) // _MIN_MS,
            gap_min=rules.stage_gap_min,
            signals_held=held,
        )


def follow_stages(
    repo: SqueezeRepo,
    scored: Mapping[Exchange, Sequence[SqueezeCandidate]],
    rules: SignalRules,
    *,
    now_ms: int,
    understated: Collection[ContractKey] = frozenset(),
) -> StageTracking:
    """读出旧记录并对照；**只算不写**，由调用方在信号落库之后再写回。

    先写信号后写阶段：两步之间崩溃时，下一轮会再看到一次「进入」，由冷却期去重；反过来就会漏记。
    """
    tracking = track_stages(
        scored,
        repo.stage_spells(),
        now_ms=now_ms,
        gap_min=rules.stage_gap_min,
        understated=understated,
    )
    _log_baselines(tracking, rules, now_ms)
    if tracking.held:
        _log.info(
            "stage_drop_unconfirmed",
            count=len(tracking.held),
            contracts=[":".join(key) for key in tracking.held[:_MAX_IDS_IN_LOG]],
            gap_min=rules.stage_gap_min,
            reason="评分输入不全，分数只会偏低；本轮不当作离开了原阶段",
        )
    return tracking
