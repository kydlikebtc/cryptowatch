"""哨兵测试共用的小工厂：快照、聚合条、强平桶、背离、套单、P1 块、候选与事件。

所有工厂都返回不可变对象；默认值是一组自洽的数字，测试只改自己关心的字段。
结构类的工厂（箱体、破位、波段、拐点）在 `factories_structure`，这里原样再导出。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from contract import (
    DerivativesBlock,
    OptionsBlock,
    SentinelCat,
    SentinelEvent,
    Severity,
    sentinel_event_id,
)
from contract.samples import build_derivatives_block, build_options_block
from market.domain import SourceHealth, Venue
from market.domain_p2 import (
    TIMEFRAME_MS,
    BarAgg,
    Divergence,
    DivergenceVerdict,
    ExpiryStat,
    LiqBucket,
    Timeframe,
    Trap,
    TrapSide,
    TrapStatus,
    TrapStrength,
)
from market.sentinel.types import DATA_KINDS, Candidate, DataKind, EngineCfg, RuleCfg, Snapshot

from .factories_structure import (
    HIGH,
    LOW,
    T0,
    H,
    box,
    breakout,
    broken,
    never_boxed,
    pivot,
    pivots_block,
    prior,
    range_block,
    segment,
    wave,
)

__all__ = [
    "DAY",
    "HIGH",
    "LOW",
    "MIN",
    "RULE_VERSION",
    "T0",
    "H",
    "bar",
    "box",
    "breakout",
    "broken",
    "candidate",
    "derivatives",
    "divergence",
    "event",
    "expiry_stat",
    "health",
    "liq",
    "never_boxed",
    "options",
    "pivot",
    "pivots_block",
    "prior",
    "range_block",
    "segment",
    "snapshot",
    "trap",
    "wave",
    "with_limits",
    "with_rule",
]

MIN = 60_000
DAY = 86_400_000
RULE_VERSION = "sentinel-rules-v1"
_CATS: dict[str, SentinelCat] = {
    "box_breakout": "structure",
    "breakout_failed": "structure",
    "target_hit": "structure",
    "wave_phase": "structure",
    "pivot_confirmed": "structure",
    "price_spike": "market",
    "liq_burst": "market",
    "basis_extreme": "derivatives",
    "spot_cvd_extreme": "derivatives",
    "new_trap": "positioning",
    "trap_state": "positioning",
    "cvd_divergence": "positioning",
    "divergence_confirmed": "positioning",
    "maxpain_shift": "options",
    "data_health": "system",
}


def with_rule(cfg: EngineCfg, rule_id: str, **changes: Any) -> EngineCfg:
    """返回改了某条规则配置（`params` 为增量合并）的新 `EngineCfg`。"""
    base = cfg.rule(rule_id)
    params = {**base.params, **changes.pop("params", {})}
    rule = RuleCfg.model_validate({**base.model_dump(), **changes, "params": params})
    return cfg.model_copy(update={"rules": {**cfg.rules, rule_id: rule}})


def with_limits(cfg: EngineCfg, **changes: Any) -> EngineCfg:
    """返回改了引擎限额的新 `EngineCfg`。"""
    return cfg.model_copy(update={"engine": cfg.engine.model_copy(update=changes)})


# ---------------------------------------------------------------- 聚合条 / 强平桶
def bar(
    timeframe: Timeframe,
    open_ms: int,
    *,
    open_px: float = 97_000.0,
    close: float = 97_000.0,
    high: float | None = None,
    low: float | None = None,
    vol: float = 100.0,
    net: float | None = 0.0,
    market: Literal["spot", "perp"] = "perp",
) -> BarAgg:
    """一根聚合条；`net` 是主动净买入（None 表示缺买卖量）。"""
    top = high if high is not None else max(open_px, close) + 50.0
    bottom = low if low is not None else min(open_px, close) - 50.0
    buy = None if net is None else (vol + net) / 2
    sell = None if net is None else (vol - net) / 2
    minutes = TIMEFRAME_MS[timeframe] // MIN
    return BarAgg(
        "binance", market, "BTC", timeframe, open_ms, open_px, top, bottom, close, vol, buy, sell,
        minutes,
    )  # fmt: skip


def liq(
    open_ms: int,
    long_usd: float = 0.0,
    short_usd: float = 0.0,
    *,
    venue: Venue = "binance",
    complete: bool = True,
    lower_bound: bool = False,
) -> LiqBucket:
    events = 1 if long_usd or short_usd else 0
    return LiqBucket(venue, "BTC", open_ms, long_usd, short_usd, events, complete, lower_bound)


# ---------------------------------------------------------------- 背离 / 套单
def divergence(
    kind: Literal["bearish", "bullish"] = "bearish",
    *,
    second_ms: int = T0 - H,
    verdict: DivergenceVerdict = "pending",
    vol_rel: float | None = 1.3,
) -> Divergence:
    direction: Literal[1, -1] = -1 if kind == "bearish" else 1
    detected = second_ms + H
    return Divergence(
        f"{kind}:{second_ms}", kind, direction, second_ms - 10 * H, 97_600.0, 150.0, second_ms,
        98_100.0, 90.0, detected, vol_rel, verdict, detected, detected + 6 * H,
    )  # fmt: skip


def trap(
    side: TrapSide = "long",
    *,
    venue: Venue = "binance",
    entry_ms: int = T0 - 8 * H,
    status: TrapStatus = "open",
    strength: TrapStrength | None = None,
    strength_ratio: float | None = None,
) -> Trap:
    detected = entry_ms + 4 * H
    net = 420.0 if side == "long" else -420.0
    return Trap(
        f"{venue}:{side}:{entry_ms}", venue, side, entry_ms, detected, 96_800.0, 97_300.0,
        1_850.0, 1_200.0, net, strength, strength_ratio, status, detected, None,
        detected + 72 * H,
    )  # fmt: skip


# ---------------------------------------------------------------- P1 块
def derivatives(
    alert: Literal["none", "regular", "super"] = "none",
    val_pct: float | None = 0.0392,
    z30: float | None = 0.54,
) -> DerivativesBlock:
    """样例 derivatives 块，只改基差的三项。"""
    raw = build_derivatives_block().model_dump()
    raw["basis"] = {**raw["basis"], "alert": alert, "val_pct": val_pct, "z30": z30}
    return DerivativesBlock.model_validate(raw)


def options(rows: Sequence[tuple[str, float, float | None]]) -> OptionsBlock:
    """样例 options 块，交割日换成 `(expiry, oi_btc, max_pain)`。"""
    raw = build_options_block().model_dump()
    template = raw["expiries"][0]
    total = sum(oi for _, oi, _ in rows) or 1.0
    raw["expiries"] = [
        {**template, "expiry": expiry, "oi_btc": oi, "oi_share": oi / total, "max_pain": mp}
        for expiry, oi, mp in rows
    ]
    return OptionsBlock.model_validate(raw)


def expiry_stat(expiry: str, ts_ms: int, oi_base: float, max_pain: float | None) -> ExpiryStat:
    return ExpiryStat("BTC", ts_ms, expiry, max_pain, oi_base)


def health(source: str, ok: bool, last_ok_ms: int | None) -> SourceHealth:
    return SourceHealth(source, ok, last_ok_ms, None, None if ok else "timeout")


# ---------------------------------------------------------------- 快照 / 候选 / 事件
def snapshot(
    ts_ms: int = T0,
    *,
    price: float | None = 97_000.0,
    available: frozenset[DataKind] = DATA_KINDS,
    bars: Mapping[str, Sequence[BarAgg]] | None = None,
    **fields: Any,
) -> Snapshot:
    """快照；默认具备全部数据种类，其余字段为空。"""
    frozen = MappingProxyType({key: tuple(seq) for key, seq in (bars or {}).items()})
    return Snapshot(ts_ms, "BTC", price, available, bars=frozen, **fields)


def candidate(
    rule_id: str = "box_breakout",
    key: str = "4h:1:up",
    *,
    severity: Severity = "warn",
    direction: Literal[1, -1, 0] = 1,
    price: float | None = 97_000.0,
    title: str = "标题",
) -> Candidate:
    return Candidate(
        rule_id, direction, severity, title, ("要点一", "要点二"), (("键", "值"),),
        f"{rule_id}:{key}", price,
    )  # fmt: skip


def event(
    rule_id: str,
    key: str,
    ts_ms: int,
    *,
    severity: Severity = "warn",
    cat: SentinelCat | None = None,
    direction: Literal[1, -1, 0] = 0,
) -> SentinelEvent:
    """一条已落库的事件（`dedup_key = "{rule_id}:{key}"`）。"""
    dedup_key = f"{rule_id}:{key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=cat or _CATS[rule_id],
        rule_id=rule_id,
        rule_version=RULE_VERSION,
        dir=direction,
        severity=severity,
        price=97_000.0,
        title="旧事件",
        lines=(),
        context=None,
        kv=(),
        dedup_key=dedup_key,
    )
