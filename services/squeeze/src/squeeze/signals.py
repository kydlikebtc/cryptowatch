"""信号（规格 4.3）：候选处于非 WATCH 阶段时记一条，冻结当时的候选快照。

去重（自定基线）：同 `exchange + inst_id + stage` 在冷却期内不重复写；
距上次触发恰好等于冷却期时允许再写。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from common.logging import get_logger
from contract import Outcome, SignalOutcomes, SignalRow, SignalRules, SqueezeCandidate
from squeeze.storage import OutcomeValues, SignalDraft, SignalKey, SqueezeRepo, StoredSignal

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_NO_SIGNAL_STAGE: Final = "WATCH"


def plan_signals(
    candidates: Sequence[SqueezeCandidate],
    last_triggered_ms: Mapping[SignalKey, int],
    *,
    now_ms: int,
    cooldown_h: float,
) -> tuple[SignalDraft, ...]:
    """决定本轮要写哪些信号（纯函数）。"""
    cooldown_ms = cooldown_h * _HOUR_MS
    seen: set[SignalKey] = set()
    drafts: list[SignalDraft] = []
    for c in candidates:
        key: SignalKey = (c.exchange, c.inst_id, c.stage_code)
        if c.stage_code == _NO_SIGNAL_STAGE or key in seen:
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
) -> tuple[int, ...]:
    """对照库里的最近触发时刻去重后写入信号，返回新信号的 id。"""
    since_ms = now_ms - int(rules.cooldown_h * _HOUR_MS)
    drafts = plan_signals(
        candidates, repo.latest_signal_ms(since_ms), now_ms=now_ms, cooldown_h=rules.cooldown_h
    )
    ids = repo.insert_signals(run_id, drafts)
    active = sum(1 for c in candidates if c.stage_code != _NO_SIGNAL_STAGE)
    _log.info(
        "signals_recorded",
        run_id=run_id,
        active_candidates=active,
        written=len(ids),
        suppressed_by_cooldown=active - len(ids),
        cooldown_h=rules.cooldown_h,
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
    )


def to_signal_row(signal: StoredSignal) -> SignalRow:
    """库里的信号 → 契约 `SignalRow`；未回填的窗口为 null。"""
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
    )
