"""规则 `liq_burst`：强平放量（P2 规格 4.3）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from market.domain import Venue
from market.domain_p2 import LiqBucket
from market.sentinel.rules._shared import DAY_MS, MINUTE_MS
from market.sentinel.texts import VENUE_LABELS, fmt_mult, fmt_usd_m
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["liq_burst"]

RULE_ID = "liq_burst"
_DAY_MINUTES = DAY_MS // MINUTE_MS


@dataclass(frozen=True, slots=True)
class _Tally:
    """一个或多个场所在当前窗口的强平额，与同长度窗口的基线。

    Attributes:
        venues: 计入的场所（基线覆盖达标的），按出现顺序。
        long_usd / short_usd: 窗口内多头 / 空头被强平的金额。
        base_usd: 基线 = 各场所「每分钟均值 × 窗口分钟数」之和。
        lower_bound: 计入的桶里有抽样 / 限频口径的。
    """

    venues: tuple[Venue, ...] = ()
    long_usd: float = 0.0
    short_usd: float = 0.0
    base_usd: float = 0.0
    lower_bound: bool = False

    @property
    def total_usd(self) -> float:
        return self.long_usd + self.short_usd

    def plus(self, other: _Tally) -> _Tally:
        return _Tally(
            (*self.venues, *other.venues),
            self.long_usd + other.long_usd,
            self.short_usd + other.short_usd,
            self.base_usd + other.base_usd,
            self.lower_bound or other.lower_bound,
        )


def _venue_tally(
    venue: Venue, buckets: Sequence[LiqBucket], start_ms: int, end_ms: int, rule_cfg: RuleCfg
) -> _Tally | None:
    """一个场所的窗口合计与基线；完整桶的覆盖不足 `min_base_days` 天返回 None（该所不计入）。"""
    base_start = start_ms - round(rule_cfg.param("base_days") * DAY_MS)
    base = [b for b in buckets if b.complete and base_start <= b.open_ms < start_ms]
    if len(base) < rule_cfg.param("min_base_days") * _DAY_MINUTES:
        return None
    current = [b for b in buckets if start_ms <= b.open_ms < end_ms]
    per_minute = math.fsum(b.total_usd for b in base) / len(base)
    return _Tally(
        (venue,),
        math.fsum(b.long_usd for b in current),
        math.fsum(b.short_usd for b in current),
        per_minute * (end_ms - start_ms) / MINUTE_MS,
        any(b.lower_bound for b in (*current, *base)),
    )


def _tally(snapshot: Snapshot, start_ms: int, end_ms: int, rule_cfg: RuleCfg) -> _Tally:
    by_venue: dict[Venue, list[LiqBucket]] = {}
    for bucket in snapshot.liq:
        by_venue.setdefault(bucket.venue, []).append(bucket)
    total = _Tally()
    for venue, buckets in by_venue.items():
        part = _venue_tally(venue, buckets, start_ms, end_ms, rule_cfg)
        if part is not None:
            total = total.plus(part)
    return total


def _candidate(tally: _Tally, start_ms: int, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    longs_lead = tally.long_usd >= tally.short_usd
    minutes = f"{rule_cfg.param('window_min'):.0f} 分钟"
    days = f"{rule_cfg.param('base_days'):.0f}"
    multiple = "基线为零" if tally.base_usd <= 0 else fmt_mult(tally.total_usd / tally.base_usd, 1)
    venues = " + ".join(VENUE_LABELS[venue] for venue in tally.venues)
    scope = "下限估计（强平流为抽样 / 限频推送）" if tally.lower_bound else "按强平流逐条累计"
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if longs_lead else 1,
        severity=rule_cfg.severity,
        title=f"{'多头' if longs_lead else '空头'}强平放量",
        lines=(
            f"近 {minutes}强平额 {fmt_usd_m(tally.total_usd)}，"
            f"为近 {days} 日同长度窗口均值的 {multiple}",
            f"多头 {fmt_usd_m(tally.long_usd)} · 空头 {fmt_usd_m(tally.short_usd)}",
        ),
        kv=(
            ("窗口", minutes),
            ("强平额", fmt_usd_m(tally.total_usd)),
            ("多头被强平", fmt_usd_m(tally.long_usd)),
            ("空头被强平", fmt_usd_m(tally.short_usd)),
            (f"近 {days} 日均值", fmt_usd_m(tally.base_usd, 2)),
            ("倍数", multiple),
            ("触发线", f"{fmt_mult(rule_cfg.param('mult'), 1)}且不低于 "
                       f"{fmt_usd_m(rule_cfg.param('min_usd'))}"),
            ("场所", venues),
            ("口径", scope),
        ),
        dedup_key=f"{RULE_ID}:{'long' if longs_lead else 'short'}:{start_ms}",
        price=snapshot.price,
    )  # fmt: skip


def liq_burst(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """强平放量：近 `window_min` 分钟多空合计强平额 ≥ `mult` × 近 `base_days` 日同长度窗口的均值，
    且不低于 `min_usd`。只用 `complete` 的桶算基线，覆盖不足 `min_base_days` 天不判。

    窗口 = 本轮时刻所在分钟之前的 `window_min` 个整分钟（每轮右移一格）。基线按场所分别算
    （每分钟均值 × 窗口分钟数）再相加；基线覆盖不足的场所两边都不计入，全都不足则不判。
    要点行拆多空；多头强平占多（含持平）dir = -1，空头占多 dir = 1。任一场所 `lower_bound` 时在
    kv 注明「下限估计」。不依赖上一轮快照。
    dedup_key：`liq_burst:{long|short}:{窗口起点 open_ms}`（窗口每分钟滑动，持续放量靠规则
    冷却压住）。
    """
    end_ms = snapshot.ts_ms // MINUTE_MS * MINUTE_MS
    start_ms = end_ms - round(rule_cfg.param("window_min") * MINUTE_MS)
    tally = _tally(snapshot, start_ms, end_ms, rule_cfg)
    if not tally.venues or tally.total_usd < rule_cfg.param("min_usd"):
        return []
    if tally.total_usd < rule_cfg.param("mult") * tally.base_usd:
        return []
    return [_candidate(tally, start_ms, snapshot, rule_cfg)]
