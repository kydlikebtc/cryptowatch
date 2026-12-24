"""信号（规格 4.3，P5 规格第 4 节）：候选**进入**非 WATCH 阶段时记一条，冻结当时的候选快照。

- `repeat_in_stage = false`（v0.2 起）：只在进入阶段的那一轮记；停留期间不再重复。
- `repeat_in_stage = true`（v0.1 的行为）：只要处于非 WATCH 阶段，过了冷却期就再记一条。

去重（自定基线）：同 `exchange + inst_id + stage` 在冷却期内不重复写，用来压住阶段来回抖动；
距上次触发恰好等于冷却期时允许再写。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from contract import (
    Outcome,
    SignalOutcomes,
    SignalRow,
    SignalRules,
    SqueezeCandidate,
    StageCode,
)
from squeeze.storage import (
    ContractKey,
    OutcomeValues,
    SignalDraft,
    SignalKey,
    SqueezeRepo,
    StoredSignal,
)

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_NO_SIGNAL_STAGE: Final = "WATCH"
_NO_ENTRIES: Final[Mapping[ContractKey, StageCode | None]] = MappingProxyType({})


def plan_signals(
    candidates: Sequence[SqueezeCandidate],
    last_triggered_ms: Mapping[SignalKey, int],
    *,
    now_ms: int,
    cooldown_h: float,
    repeat_in_stage: bool = True,
    entries: Mapping[ContractKey, StageCode | None] = _NO_ENTRIES,
) -> tuple[SignalDraft, ...]:
    """决定本轮要写哪些信号（纯函数）。

    Args:
        candidates: 本轮候选。
        last_triggered_ms: 每个去重键最近一次触发的时刻。
        now_ms: 本轮时刻，即信号的触发时刻。
        cooldown_h: 冷却期。
        repeat_in_stage: 停留在同一阶段时过了冷却期要不要再记；默认值与契约的默认值一致。
        entries: 本轮进入新阶段的合约 → 之前的阶段（见 `squeeze.spells`）。
    """
    cooldown_ms = cooldown_h * _HOUR_MS
    seen: set[SignalKey] = set()
    drafts: list[SignalDraft] = []
    for c in candidates:
        key: SignalKey = (c.exchange, c.inst_id, c.stage_code)
        contract = (c.exchange, c.inst_id)
        if c.stage_code == _NO_SIGNAL_STAGE or key in seen:
            continue
        if not repeat_in_stage and contract not in entries:
            continue
        last = last_triggered_ms.get(key)
        if last is not None and now_ms - last < cooldown_ms:
            continue
        seen.add(key)
        drafts.append(
            SignalDraft(
                exchange=c.exchange,
                sym=c.sym,
                inst_id=c.inst_id,
                stage_code=c.stage_code,
                score=c.squeeze_score,
                price=c.price,
                triggered_ms=now_ms,
                snapshot_json=c.model_dump_json(),
                prev_stage_code=entries.get(contract),
            )
        )
    return tuple(drafts)


def record_signals(
    repo: SqueezeRepo,
    run_id: int,
    candidates: Sequence[SqueezeCandidate],
    rules: SignalRules,
    *,
    now_ms: int,
    entries: Mapping[ContractKey, StageCode | None],
) -> tuple[int, ...]:
    """对照本轮的进入与库里的最近触发时刻，写入该记的信号，返回新信号的 id。"""
    since_ms = now_ms - int(rules.cooldown_h * _HOUR_MS)
    drafts = plan_signals(
        candidates,
        repo.latest_signal_ms(since_ms),
        now_ms=now_ms,
        cooldown_h=rules.cooldown_h,
        repeat_in_stage=rules.repeat_in_stage,
        entries=entries,
    )
    ids = repo.insert_signals(run_id, drafts)
    active = [c for c in candidates if c.stage_code != _NO_SIGNAL_STAGE]
    entered = sum((c.exchange, c.inst_id) in entries for c in active)
    eligible = len(active) if rules.repeat_in_stage else entered
    _log.info(
        "signals_recorded",
        run_id=run_id,
        active_candidates=len(active),
        entered=entered,
        staying=len(active) - entered,
        written=len(ids),
        suppressed_by_cooldown=eligible - len(ids),
        cooldown_h=rules.cooldown_h,
        repeat_in_stage=rules.repeat_in_stage,
    )
    return ids


def _outcome(values: OutcomeValues | None) -> Outcome | None:
    if values is None:
        return None
    return Outcome(
        ret_pct=values.ret_pct,
        mfe_pct=values.mfe_pct,
        mae_pct=values.mae_pct,
        filled_ms=values.filled_ms,
        btc_ret_pct=values.benchmark.btc_ret_pct,
        peers_ret_pct=values.benchmark.peers_ret_pct,
    )


def to_signal_row(signal: StoredSignal, *, given_up_h: tuple[int, ...] = ()) -> SignalRow:
    """库里的信号 → 契约 `SignalRow`；未回填的窗口为 null。

    `given_up_h` 是其中不会再回填的窗口（见 `squeeze.windows.expired_windows`）。
    """
    return SignalRow(
        id=str(signal.id),
        exchange=signal.exchange,
        sym=signal.sym,
        stage_code=signal.stage_code,
        score=signal.score,
        price=signal.price,
        triggered_ms=signal.triggered_ms,
        outcomes=SignalOutcomes(
            h4=_outcome(signal.outcome(4)),
            h24=_outcome(signal.outcome(24)),
            h48=_outcome(signal.outcome(48)),
            h72=_outcome(signal.outcome(72)),
        ),
        prev_stage_code=signal.prev_stage_code,
        given_up_h=given_up_h,
    )
