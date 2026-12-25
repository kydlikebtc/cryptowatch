"""契约样例里的行情哨兵事件与真实规则对拍：用样例的同一组数字喂规则，产出必须逐字相同。

契约包不能依赖服务，样例的文案只能另写一份；这里保证它不会与线上走样。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from importlib.resources import files
from typing import Any, Final

import pytest

from contract import PrevRange, RangeInfo, SentinelEvent, WavePhase
from contract.samples import build_options_block, build_sentinel_events
from contract.samples import sentinels_data as data
from contract.samples import structure_data as sd
from contract.samples.data import GENERATED_MS
from contract.samples.structure_sample import build_pivots_block, build_range_block
from market.domain import Bar1m
from market.domain_p2 import BarAgg, Divergence, LiqBucket, Trap
from market.sentinel.context import context_line
from market.sentinel.macro_facts import DailyValue, MacroFacts, ReleaseBars
from market.sentinel.macro_registry import full_registry
from market.sentinel.types import SERIES_PERP_1H, SERIES_PERP_15M, Candidate, EngineCfg, Snapshot

from .factories import DAY, MIN, H, bar, expiry_stat, health, snapshot
from .macro_factories import macro_cfg

EVENTS: Final[tuple[SentinelEvent, ...]] = build_sentinel_events()
RULES: Final = {spec.rule_id: spec for spec in full_registry().specs}
MACRO: Final = frozenset({"macro_upcoming", "macro_reaction", "onchain_loss"})

Rounds = tuple[Snapshot, Snapshot]
"""（上一轮，本轮）。"""


def _pair(event: SentinelEvent, prev: dict[str, Any], now: dict[str, Any]) -> Rounds:
    return (
        snapshot(event.ts_ms - MIN, price=event.price, **prev),
        snapshot(event.ts_ms, price=event.price, **now),
    )


# ---------------------------------------------------------------- 结构
def _box_breakout(event: SentinelEvent) -> Rounds:
    block = build_range_block()
    calm = block.model_copy(update={"range_1h": block.range_1h.model_copy(
        update={"breakout": None}
    )})  # fmt: skip
    return _pair(event, {"range_block": calm}, {"range_block": block})


def _pivot(event: SentinelEvent) -> Rounds:
    block = build_pivots_block()
    small, *others = block.levels

    def with_points(count: int) -> Any:
        level = small.model_copy(update={"confirmed": small.confirmed[:count]})
        return block.model_copy(update={"levels": (level, *others)})

    return _pair(event, {"pivots": with_points(-1)}, {"pivots": with_points(len(small.confirmed))})


def _phase(code: str | None) -> WavePhase:
    """阶段的中文名直接取结构规则文件，不在测试里另抄。"""
    rules = json.loads(files("market.rules").joinpath("structure_v1.json").read_text("utf-8"))
    row = rules["wave"]["idle"] if code is None else rules["wave"]["phases"][code]
    return WavePhase.model_validate({
        "dir": 0, "phase": None if code is None else {"forming": 1, "mature": 2}[code],
        "phase_code": code, "phase_label": row["label"], "tip": row["tip"],
    })  # fmt: skip


def _wave(event: SentinelEvent) -> Rounds:
    block, forming = build_range_block(), ":forming:" in event.dedup_key
    now = block.wave.model_copy(update={"wave": _phase("forming" if forming else "mature")})
    if forming:
        duration = now.phase_duration.model_copy(update={"median_h": data.FORMING_MEDIAN_H})
        now = now.model_copy(update={"history": now.history[:-1], "phase_duration": duration})
    prev = now.model_copy(update={"wave": _phase(None if forming else "forming")})
    before, after = (block.model_copy(update={"wave": wave}) for wave in (prev, now))
    return _pair(event, {"range_block": before}, {"range_block": after})


# ---------------------------------------------------------------- 套单与背离
def _trap(event: SentinelEvent) -> Rounds:
    _, side, zone_lo, zone_hi, *_ = sd.TRAP
    key = event.dedup_key.split(":", 1)[1].removesuffix(":trapped")
    entry_ms, seed = int(key.rsplit(":", 1)[1]), data.TRAP
    assert side == "long"

    def one(status: Any) -> Trap:
        judged = status == "trapped"
        return Trap(
            key, "binance", "long", entry_ms, entry_ms + 4 * H, zone_lo, zone_hi,
            seed.oi_delta, seed.oi_p90, seed.net, "mid" if judged else None,
            seed.strength_ratio if judged else None, status, event.ts_ms, None,
            entry_ms + 76 * H,
        )  # fmt: skip

    if event.rule_id == "new_trap":
        return _pair(event, {}, {"traps": (one("open"),)})
    return _pair(event, {"traps": (one("open"),)}, {"traps": (one("trapped"),)})


def _divergence(event: SentinelEvent) -> Rounds:
    _, second_px, ago_h, _ = sd.DIVERGENCE
    seed, key = data.DIVERGENCE, event.dedup_key.split(":", 1)[1]
    second_ms = int(key.rsplit(":", 1)[1])
    first_ms = event.ts_ms - round((seed.first_ago_h - ago_h) * H)
    found = Divergence(
        key, "bearish", -1, first_ms, seed.first_px, seed.first_cvd, second_ms, second_px,
        seed.second_cvd, event.ts_ms, seed.vol_rel, "tentative", event.ts_ms, event.ts_ms + 6 * H,
    )  # fmt: skip
    return _pair(event, {}, {"divergences": (found,)})


# ---------------------------------------------------------------- 行情、期权、系统
def _maxpain(event: SentinelEvent) -> Rounds:
    then = expiry_stat(data.MAXPAIN_EXPIRY, event.ts_ms - DAY, data.MAXPAIN_OI_24H_AGO, 95_000.0)
    block = build_options_block()
    return _pair(event, {"options": block}, {"options": block, "expiry_stats_prev": (then,)})


def _liq_burst(event: SentinelEvent) -> Rounds:
    seed, start_ms = data.LIQ_BURST, int(event.dedup_key.rsplit(":", 1)[1])
    recent = seed.base_7d_usd / 5 / 2
    older = (30 * seed.base_30d_usd / 5 / 2 - 7 * recent) / 23
    minutes = range(start_ms - 30 * DAY, start_ms, MIN)

    def bucket(venue: Any, open_ms: int, long_usd: float, short_usd: float = 0.0) -> LiqBucket:
        return LiqBucket(venue, "BTC", open_ms, long_usd, short_usd, 1, True, True)

    base = tuple(
        bucket(venue, ms, recent if ms >= start_ms - 7 * DAY else older)
        for ms in minutes
        for venue in ("binance", "bybit")
    )
    burst = tuple(
        bucket(venue, start_ms, seed.long_usd / 2, seed.short_usd / 2)
        for venue in ("binance", "bybit")
    )
    return _pair(event, {}, {"liq": (*base, *burst)})


def _hourly(before_ms: int) -> list[BarAgg]:
    """`before_ms` 之前的 1H 条，每根高低差恰好等于样例的 ATR。"""
    top, half = before_ms // H * H, data.ATR_1H / 2
    return [
        bar("1h", top - i * H, high=97_000.0 + half, low=97_000.0 - half) for i in range(24, 0, -1)
    ]


def _price_spike(event: SentinelEvent) -> Rounds:
    seed, open_ms = data.PRICE_SPIKE, int(event.dedup_key.rsplit(":", 1)[1])
    vol = 1_000.0
    recent = vol / seed.vol_7d
    older = (30 * vol / seed.vol_30d - 7 * recent) / 23
    quarter = [
        bar("15m", open_ms - day * DAY, vol=recent if day <= 7 else older)
        for day in range(30, 0, -1)
    ]
    spike = bar("15m", open_ms, open_px=seed.start_px, close=seed.end_px, vol=vol)
    bars = {SERIES_PERP_15M: [*quarter, spike], SERIES_PERP_1H: _hourly(open_ms)}
    return _pair(event, {}, {"bars": bars})


def _data_health(event: SentinelEvent) -> Rounds:
    source, minutes = data.OUTAGE
    down = (health(source, False, event.ts_ms - minutes * MIN - 20_000),)
    return _pair(event, {"health": down}, {"health": down})


# ---------------------------------------------------------------- 宏观
def _upcoming(event: SentinelEvent) -> Rounds:
    facts = MacroFacts((data.RELEASE,))
    return _pair(event, {"macro": facts}, {"macro": facts})


def _reaction(event: SentinelEvent) -> Rounds:
    rows = data.release_bars()

    def minute(open_ms: int, open_px: float, close: float, vol: float) -> Bar1m:
        top, bottom = max(open_px, close), min(open_px, close)
        return Bar1m(
            "binance", "perp", "BTC", open_ms, open_px, top, bottom, close, vol, None, None
        )

    after = tuple(minute(row.open_ms, row.open, row.close, row.vol) for row in rows)
    usual = sum(row.vol for row in rows) / data.RELEASE_VOL_30D / len(rows)
    base = tuple(
        tuple(minute(row.open_ms - day * DAY, row.open, row.close, usual) for row in rows)
        for day in range(1, 31)
    )
    release_ms = data.RELEASE.ts_ms
    facts = MacroFacts((data.RELEASE,), (ReleaseBars(release_ms, after, base),))
    bars = {SERIES_PERP_1H: _hourly(release_ms)}
    return _pair(event, {}, {"macro": facts, "bars": bars})


def _onchain(event: SentinelEvent) -> Rounds:
    seed = data.ONCHAIN_LOSS
    above_n, above = seed.base_n - seed.below_n, seed.value_usd * 1.2
    below = (seed.mean_usd * seed.base_n - above * above_n) / seed.below_n
    base = tuple(
        DailyValue(seed.day_ms - back * DAY, above if back <= above_n else below)
        for back in range(seed.base_n, 0, -1)
    )
    facts = MacroFacts((), onchain_loss=(*base, DailyValue(seed.day_ms, seed.value_usd)))
    return _pair(event, {}, {"macro": facts})


BUILDERS: Final[dict[str, Callable[[SentinelEvent], Rounds]]] = {
    "box_breakout": _box_breakout,
    "pivot_confirmed": _pivot,
    "wave_phase": _wave,
    "new_trap": _trap,
    "trap_state": _trap,
    "cvd_divergence": _divergence,
    "maxpain_shift": _maxpain,
    "liq_burst": _liq_burst,
    "price_spike": _price_spike,
    "data_health": _data_health,
    "macro_upcoming": _upcoming,
    "macro_reaction": _reaction,
    "onchain_loss": _onchain,
}


def _as_candidate(event: SentinelEvent) -> Candidate:
    return Candidate(
        rule_id=event.rule_id,
        dir=event.dir,
        severity=event.severity,
        title=event.title,
        lines=event.lines,
        kv=event.kv,
        dedup_key=event.dedup_key,
        price=event.price,
    )


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: e.dedup_key)
def test_a_sample_event_is_what_the_rule_really_says(event: SentinelEvent, cfg: EngineCfg) -> None:
    rules = macro_cfg() if event.rule_id in MACRO else cfg
    spec = RULES[event.rule_id]
    prev, now = BUILDERS[event.rule_id](event)
    found = {c.dedup_key: c for c in spec.evaluate(now, prev, rules.rule(event.rule_id))}
    assert found[event.dedup_key] == _as_candidate(event)
    assert (event.cat, event.rule_version) == (spec.cat, rules.rule_version)


def _box_at(event: SentinelEvent) -> RangeInfo:
    """事件那一刻的 4H 箱体：成立之前还在等新箱体，之后按现价与价值区的关系给位置。"""
    info = build_range_block().range_4h
    ago_h = (GENERATED_MS - event.ts_ms) / H
    prev = info.prev_range
    assert isinstance(prev, PrevRange)
    assert event.price is not None
    if ago_h > data.BOX_FORMED_AGO_H:
        waited = {"in_range": False, "wait_h": (event.ts_ms - prev.end_ms) / H, "breakout": None}
        return info.model_copy(update=waited)
    assert info.vah is not None
    assert info.val is not None
    state = "inside"
    if event.price > info.vah:
        state = "above_vah"
    elif event.price < info.val:
        state = "below_val"
    return info.model_copy(update={"dev_state": state})


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: e.dedup_key)
def test_a_sample_context_line_is_what_the_service_writes(event: SentinelEvent) -> None:
    block = build_range_block().model_copy(update={"range_4h": _box_at(event)})
    assert event.context == context_line(snapshot(event.ts_ms, range_block=block))
