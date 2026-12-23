"""规则 `maxpain_shift`：某交割日痛点或持仓相对一天前大幅变动（P2 规格 4.3）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from common.logging import get_logger
from contract import ExpiryRow
from market.domain_p2 import ExpiryStat
from market.sentinel.rules._shared import HOUR_MS, MINUTE_MS, fmt_size, sign
from market.sentinel.texts import ACCUMULATING, fmt_hours, fmt_pct, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["maxpain_shift"]

RULE_ID = "maxpain_shift"
_PCT: Final = 100.0
_log = get_logger(__name__)


def _reference(
    stats: Sequence[ExpiryStat],
    row: ExpiryRow,
    snapshot: Snapshot,
    rule_cfg: RuleCfg,
    *,
    quiet: bool = False,
) -> ExpiryStat | None:
    """该交割日在「`lookback_h` 小时前」的那条记录：时刻偏差不超过 `tolerance_min`，取最近的。

    有记录但都不在容差内时返回 None 并记日志——拿时刻不对的记录算「24 小时变动」等于编数字。
    `quiet=True`（复算上一轮时）不记这条日志，免得同一件事每轮记两遍。
    """
    target_ms = snapshot.ts_ms - round(rule_cfg.param("lookback_h") * HOUR_MS)
    tolerance_ms = round(rule_cfg.param("tolerance_min") * MINUTE_MS)
    mine = [s for s in stats if s.expiry == row.expiry and s.symbol == snapshot.symbol]
    near = [s for s in mine if abs(s.ts_ms - target_ms) <= tolerance_ms]
    if mine and not near and not quiet:
        _log.warning(
            "sentinel_maxpain_reference_off_target",
            expiry=row.expiry,
            target_ms=target_ms,
            tolerance_ms=tolerance_ms,
            record_ts_ms=[s.ts_ms for s in mine],
        )
    return min(near, key=lambda s: (abs(s.ts_ms - target_ms), s.ts_ms), default=None)


def _change_pct(now: float | None, then: float | None) -> float | None:
    """相对变动，百分数；任一侧缺失或基数不为正返回 None（不猜）。"""
    if now is None or then is None or then <= 0:
        return None
    return (now - then) * _PCT / then


def _pct(value: float | None) -> str:
    return ACCUMULATING if value is None else fmt_pct(value)


def _px(value: float | None) -> str:
    return ACCUMULATING if value is None else fmt_usd(value)


def _kv(
    row: ExpiryRow, then: ExpiryStat, snapshot: Snapshot, rule_cfg: RuleCfg
) -> tuple[tuple[str, str], ...]:
    symbol = snapshot.symbol
    return (
        ("交割日", row.expiry),
        ("对比时点", f"{fmt_hours(rule_cfg.param('lookback_h'))}前"),
        ("痛点", _px(row.max_pain)),
        ("此前痛点", _px(then.max_pain)),
        ("痛点变动", _pct(_change_pct(row.max_pain, then.max_pain))),
        ("持仓量", fmt_size(row.oi_btc, symbol)),
        ("此前持仓量", fmt_size(then.oi_base, symbol)),
        ("持仓量变动", _pct(_change_pct(row.oi_btc, then.oi_base))),
        (
            "触发线",
            f"痛点 ≥ {rule_cfg.param('mp_change_pct'):.1f}% 或 "
            f"持仓量 ≥ {rule_cfg.param('oi_change_pct'):.1f}%",
        ),
    )


def _pain_candidate(
    row: ExpiryRow, then: ExpiryStat, change: float, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    ago = f"{fmt_hours(rule_cfg.param('lookback_h'))}前"
    return Candidate(
        rule_id=RULE_ID,
        dir=sign(change),
        severity=rule_cfg.severity,
        title=f"{row.expiry} 交割日痛点{'上移' if change > 0 else '下移'}",
        lines=(
            f"痛点 {_px(then.max_pain)} → {_px(row.max_pain)}（{fmt_pct(change)}），对比 {ago}",
            f"该交割日持仓量 {fmt_size(row.oi_btc, snapshot.symbol)}；痛点仅作参考位观察",
        ),
        kv=_kv(row, then, snapshot, rule_cfg),
        dedup_key=f"{RULE_ID}:{row.expiry}:mp",
        price=snapshot.price,
    )


def _oi_candidate(
    row: ExpiryRow, then: ExpiryStat, change: float, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    ago = f"{fmt_hours(rule_cfg.param('lookback_h'))}前"
    symbol = snapshot.symbol
    return Candidate(
        rule_id=RULE_ID,
        dir=0,
        severity=rule_cfg.severity,
        title=f"{row.expiry} 交割日持仓{'增加' if change > 0 else '减少'}",
        lines=(
            f"持仓量 {fmt_size(then.oi_base, symbol)} → {fmt_size(row.oi_btc, symbol)}"
            f"（{fmt_pct(change)}），对比 {ago}",
            f"该交割日痛点 {_px(row.max_pain)}；关注持仓变动是否集中在个别行权价",
        ),
        kv=_kv(row, then, snapshot, rule_cfg),
        dedup_key=f"{RULE_ID}:{row.expiry}:oi",
        price=snapshot.price,
    )


def _breaches(
    snapshot: Snapshot, rule_cfg: RuleCfg, *, quiet: bool = False
) -> list[tuple[tuple[str, str], Candidate]]:
    """这一轮达线的各项：`((交割日, "mp" | "oi"), 候选)`，先痛点后持仓，交割日按期权块顺序。"""
    if snapshot.options is None or not snapshot.expiry_stats_prev:
        return []
    found: list[tuple[tuple[str, str], Candidate]] = []
    for row in snapshot.options.expiries:
        then = _reference(snapshot.expiry_stats_prev, row, snapshot, rule_cfg, quiet=quiet)
        if then is None:
            continue
        pain = _change_pct(row.max_pain, then.max_pain)
        if pain is not None and abs(pain) >= rule_cfg.param("mp_change_pct"):
            found.append(((row.expiry, "mp"), _pain_candidate(row, then, pain, snapshot, rule_cfg)))
        held = _change_pct(row.oi_btc, then.oi_base)
        if held is not None and abs(held) >= rule_cfg.param("oi_change_pct"):
            found.append(((row.expiry, "oi"), _oi_candidate(row, then, held, snapshot, rule_cfg)))
    return found


def maxpain_shift(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """某交割日痛点或持仓大幅变动：`options.expiries` 对比 `expiry_stats_prev`（同一交割日），
    痛点变动绝对值 ≥ `mp_change_pct`% 或 OI 变动绝对值 ≥ `oi_change_pct`%。

    **边沿触发**（评审 S-09）：只在「上一轮这一项未达线、这一轮达线」时出。条件是拿当前值对比
    一天前，一次变动之后会连续成立约一天；不看上一轮的话同一件事每个去重期都会重报一次。
    上一轮按同一口径用它自己的 `options` / `expiry_stats_prev` 复算；上一轮缺该交割日的参考
    记录时算「未达线」（新挂牌的交割日在第一次有参考时报一次）。没有上一轮、或上一轮没有期权块
    （进程刚启动）时无从判断「刚越线」，不出。去重期仍保留，用来压在触发线附近来回的抖动。

    `expiry_stats_prev` 为空（没有 24 小时前的记录）不判；记录时刻须在 `snapshot.ts_ms −
    lookback_h` 的 ± `tolerance_min` 之内（多条取最近的），否则该交割日不判。痛点任一侧缺失、
    或此前持仓量为 0 的那一项不判。两项都触发出两条，顺序：先痛点后持仓，交割日按期权块顺序。
    痛点变动的 dir 取变动方向，持仓变动 dir = 0。
    dedup_key：`maxpain_shift:{expiry}:{mp|oi}`。
    """
    now = _breaches(snapshot, rule_cfg)
    if not now or prev_snapshot is None or prev_snapshot.options is None:
        return []
    before = {key for key, _ in _breaches(prev_snapshot, rule_cfg, quiet=True)}
    held_over = [key for key, _ in now if key in before]
    if held_over:
        _log.debug("sentinel_maxpain_still_over", ts_ms=snapshot.ts_ms, items=held_over)
    return [cand for key, cand in now if key not in before]
