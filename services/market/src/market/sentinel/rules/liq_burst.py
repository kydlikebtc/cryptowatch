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
        long_base_usd: 同一口径的长基线；计入的场所里有任何一家历史不够长就是 None。
        lower_bound: 计入的桶（没有长基线时只看短基线那一段）里有抽样 / 限频口径的。
    """

    venues: tuple[Venue, ...] = ()
    long_usd: float = 0.0
    short_usd: float = 0.0
    base_usd: float = 0.0
    long_base_usd: float | None = 0.0
    lower_bound: bool = False

    @property
    def total_usd(self) -> float:
        return self.long_usd + self.short_usd

    @property
    def long_multiple(self) -> float | None:
        """当前窗口 ÷ 长基线；历史不够长、或长基线为零时为 None（那一项整个不出现）。"""
        return self.total_usd / self.long_base_usd if self.long_base_usd else None

    def plus(self, other: _Tally) -> _Tally:
        bases = (self.long_base_usd, other.long_base_usd)
        return _Tally(
            (*self.venues, *other.venues),
            self.long_usd + other.long_usd,
            self.short_usd + other.short_usd,
            self.base_usd + other.base_usd,
            None if bases[0] is None or bases[1] is None else bases[0] + bases[1],
            self.lower_bound or other.lower_bound,
        )


def _window_mean(
    complete: Sequence[LiqBucket], start_ms: int, days: float, min_days: float, minutes: float
) -> float | None:
    """窗口之前 `days` 天里，同样长的窗口平均强平多少；完整的分钟凑不满 `min_days` 天为 None。"""
    base_start = start_ms - round(days * DAY_MS)
    base = [b.total_usd for b in complete if base_start <= b.open_ms < start_ms]
    if not base or len(base) < min_days * _DAY_MINUTES:
        return None
    return math.fsum(base) / len(base) * minutes


def _venue_tally(
    venue: Venue, buckets: Sequence[LiqBucket], start_ms: int, end_ms: int, rule_cfg: RuleCfg
) -> _Tally | None:
    """一个场所的窗口合计与基线；完整桶的覆盖不足 `min_base_days` 天返回 None（该所不计入）。"""
    complete = [b for b in buckets if b.complete and b.open_ms < start_ms]
    minutes = (end_ms - start_ms) / MINUTE_MS
    base_days, long_days = rule_cfg.param("base_days"), rule_cfg.param("base_long_days")
    base = _window_mean(complete, start_ms, base_days, rule_cfg.param("min_base_days"), minutes)
    if base is None:
        return None
    long_base = _window_mean(
        complete, start_ms, long_days, rule_cfg.param("min_base_long_days"), minutes
    )
    current = [b for b in buckets if start_ms <= b.open_ms < end_ms]
    used_days = base_days if long_base is None else max(base_days, long_days)
    used_ms = start_ms - round(used_days * DAY_MS)
    return _Tally(
        (venue,),
        math.fsum(b.long_usd for b in current),
        math.fsum(b.short_usd for b in current),
        base,
        long_base,
        any(b.lower_bound for b in (*current, *complete) if b.open_ms >= used_ms),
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


def _nature(tally: _Tally, lead_share: float) -> str:
    """被强平的主要是哪一边：某一边占比达到 `lead_share` 才说「为主」。"""
    if tally.total_usd <= 0 or max(tally.long_usd, tally.short_usd) < lead_share * tally.total_usd:
        return "多空都有"
    return f"以{'多头' if tally.long_usd >= tally.short_usd else '空头'}被动平仓为主"


def _candidate(tally: _Tally, start_ms: int, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    longs_lead = tally.long_usd >= tally.short_usd
    minutes = f"{rule_cfg.param('window_min'):.0f} 分钟"
    days = f"{rule_cfg.param('base_days'):.0f}"
    multiple = "基线为零" if tally.base_usd <= 0 else fmt_mult(tally.total_usd / tally.base_usd, 1)
    long_multiple = tally.long_multiple
    long_days = f"{rule_cfg.param('base_long_days'):.0f}"
    long_text = None if long_multiple is None else fmt_mult(long_multiple, 1)
    nature = _nature(tally, rule_cfg.param("lead_share"))
    venues = " + ".join(VENUE_LABELS[venue] for venue in tally.venues)
    scope = "下限估计（强平流为抽样 / 限频推送）" if tally.lower_bound else "按强平流逐条累计"
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if longs_lead else 1,
        severity=rule_cfg.severity,
        title=f"{'多头' if longs_lead else '空头'}强平放量",
        lines=(
            f"近 {minutes}强平额 {fmt_usd_m(tally.total_usd)}，"
            f"为近 {days} 日同长度窗口均值的 {multiple}"
            + ("" if long_text is None else f"、近 {long_days} 日的 {long_text}"),
            f"多头 {fmt_usd_m(tally.long_usd)} · 空头 {fmt_usd_m(tally.short_usd)}，{nature}",
        ),
        kv=(
            ("窗口", minutes),
            ("强平额", fmt_usd_m(tally.total_usd)),
            ("多头被强平", fmt_usd_m(tally.long_usd)),
            ("空头被强平", fmt_usd_m(tally.short_usd)),
            ("性质", nature),
            (f"近 {days} 日均值", fmt_usd_m(tally.base_usd, 2)),
            ("倍数", multiple),
            *(() if long_text is None else ((f"近 {long_days} 日倍数", long_text),)),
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
    另给一个近 `base_long_days` 日的同口径倍数，只供对照、不参与触发：计入的每个场所都要有
    `min_base_long_days` 天的完整桶，否则这一项整个不出现（运行时取数不够长时自然落在这里）。
    要点行拆多空，一边占比达到 `lead_share` 时写明以它被动平仓为主，否则写「多空都有」；
    多头强平占多（含持平）dir = -1，空头占多 dir = 1。任一场所 `lower_bound` 时在 kv 注明
    「下限估计」。不依赖上一轮快照。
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
