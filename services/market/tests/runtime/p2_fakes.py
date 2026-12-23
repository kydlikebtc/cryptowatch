"""P2 运行时测试的替身：一组「数据驱动、可预期」的假计算器与假哨兵引擎，外加造数据的小工具。

真实的计算器、哨兵规则、推送渠道由别的模块实现；运行时的测试只验证编排本身（取数切片、状态存取、
事件落库与去重、发布时机、隔离），所以这里的假实现规则都极简，但**只依赖传给它的数据与状态**——
这样「回放两次逐字节相同」「截断数据得到前缀」这类性质在假实现上同样成立，测的是框架。

假规则一览：
- 箱体：没有箱体时遇到一根阴线就成立（上下沿取那根的高低）；有箱体时收盘高于上沿即被向上破位。
- 拐点：阴线确认一个高点、阳线确认一个低点，高低交替。
- 背离：成交量 ≥ `SPIKE_VOL` 的那根出一个看跌背离。
- 套单：不出套单，只记被调用了几次、每次拿到多少 OI 快照。
- 哨兵：不在箱体里且有破位 → 每轮都出 `box_breakout` 候选（靠引擎去重）；新确认的拐点、新背离各出
  一个候选；近一分钟强平额 ≥ `LIQ_USD` 出 `liq_burst`（只有线上有强平数据）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from contract import (
    PIVOT_LEVELS,
    SENTINEL_CATS,
    Booster,
    CatCount,
    PivotLevel,
    PivotLevelName,
    PivotPoint,
    PivotsBlock,
    RangeInfo,
    SentinelEvent,
    SentinelsBlock,
    Suspected,
    VpLevels,
    samples,
    sentinel_event_id,
)
from market.calc.states import (
    NO_CURSOR,
    AtrState,
    Box,
    BreakoutState,
    ClosedBox,
    DivergenceState,
    Pivot,
    RangeState,
    TrapState,
    WaveState,
    ZigzagState,
)
from market.calc.structure import BoxCtx, BoxOutput, BoxStates
from market.calc.types_p2 import BoosterInputs, TrapCtx
from market.domain import Bar1m, MarketKind, Venue
from market.domain_p2 import BarAgg, Divergence, LiqBucket, Trap
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.sentinel.registry import Registry
from market.sentinel.types import Candidate, EngineCfg, Snapshot
from market.storage.repo import MarketRepo

from .p2_fake_rules import LIQ_USD as LIQ_USD
from .p2_fake_rules import fake_registry

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
T0 = 1_797_552_000_000  # 2026-12-18 00:00 UTC（周五），整 4H / 1H / 日线边界
SPIKE_VOL = 500.0
SERIES: tuple[tuple[Venue, MarketKind], ...] = (
    ("binance", "perp"), ("binance", "spot"), ("bybit", "perp"), ("okx", "perp"),
    ("coinbase", "spot"),
)  # fmt: skip

_SAMPLE = samples.build_range_block()
_IN, _OUT, _WAVE = _SAMPLE.range_4h, _SAMPLE.range_1h, _SAMPLE.wave


def price_at(minute: int) -> float:
    """确定性的价格路径：几小时一个来回，叠一个更慢的摆动（4H / 1H 上都有阴阳线与突破）。"""
    return 97_000 + 900 * math.sin(minute / 170) + 600 * math.sin(minute / 53)


def bar_1m(venue: Venue, market: MarketKind, minute: int, *, vol: float = 1.0) -> Bar1m:
    """第 `minute` 分钟（自 `T0` 起）的一根 1m 条；只有币安带买卖量。"""
    opened, closed = price_at(minute), price_at(minute + 1)
    flow = (vol * 0.6, vol * 0.4) if venue == "binance" else (None, None)
    return Bar1m(
        venue, market, "BTC", T0 + minute * MIN, opened, max(opened, closed) + 5,
        min(opened, closed) - 5, closed, vol, flow[0], flow[1],
    )  # fmt: skip


def seed_bars(
    repo: MarketRepo, minutes: int, *, start: int = 0, spike_at: Sequence[int] = ()
) -> None:
    """往库里写 `[start, start + minutes)` 分钟的五条序列；`spike_at` 那些分钟成交量放大。"""
    for venue, market in SERIES:
        repo.upsert_bars_1m(
            [
                bar_1m(venue, market, m, vol=SPIKE_VOL * 2 if m in spike_at else 1.0)
                for m in range(start, start + minutes)
            ]
        )


# ---------------------------------------------------------------- 假计算器
def _range_info(state: RangeState, ctx: BoxCtx) -> RangeInfo:
    box = state.active
    if box is not None:
        update: dict[str, Any] = {
            "start_ms": box.start_ms, "high": box.high, "low": box.low, "mid": box.mid,
            "width_usd": box.width, "poc": None, "vah": None, "val": None, "dev_state": None,
            "age_h": (ctx.now_ms - box.start_ms) / HOUR,
        }  # fmt: skip
        return _IN.model_copy(update=update)
    if not state.closed or _OUT.breakout is None:
        return _OUT.model_copy(update={"breakout": None, "wait_h": None, "prev_range": None})
    last = state.closed[-1]
    brk = _OUT.breakout.model_copy(update={"brk_ms": last.end_ms, "brk_px": last.high})
    return _OUT.model_copy(update={"breakout": brk})


def _advance_range(state: RangeState, bar: BarAgg) -> RangeState:
    box = state.active
    state = replace(state, cursor_ms=bar.open_ms, last_close=bar.close)
    if box is None:
        if bar.close < bar.open:
            formed = Box(bar.open_ms, bar.close_ms, bar.high, bar.low, 1.0)
            return replace(state, active=formed)
        return state
    if bar.close <= box.high:
        return state
    ended = ClosedBox(
        box.start_ms, box.formed_ms, bar.close_ms, box.high, box.low, box.atr, 1,
        bar.open_ms, bar.close, bar.vol_base,
    )  # fmt: skip
    return replace(state, active=None, closed=(*state.closed, ended))


@dataclass
class FakeCalcs:
    """假计算器与假引擎，带调用记录；`broken` 里的入口会抛异常。"""

    rules: StructureRules
    broken: set[str] = field(default_factory=set)
    calls: dict[str, int] = field(default_factory=dict)
    trap_oi: list[int] = field(default_factory=list)
    profile_bars: list[int] = field(default_factory=list)

    def _enter(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1
        if name in self.broken:
            raise RuntimeError(f"{name} 坏了")

    # 箱体 / 破位 / 波段
    def init_box(self, timeframe: str, rules: StructureRules) -> BoxStates:
        tf: Any = timeframe
        wave = WaveState(NO_CURSOR) if timeframe == "4h" else None
        return BoxStates(
            RangeState(tf, NO_CURSOR, AtrState(14)), BreakoutState(tf, NO_CURSOR), wave
        )

    def advance(
        self, states: BoxStates, bars: Sequence[BarAgg], ctx: BoxCtx, rules: StructureRules
    ) -> tuple[BoxStates, BoxOutput]:
        self._enter(f"advance:{states.range.timeframe}")
        state = states.range
        for bar in bars:
            if bar.open_ms > state.cursor_ms:
                state = _advance_range(state, bar)
        info = _range_info(state, ctx)
        breakout = replace(states.breakout, cursor_ms=state.cursor_ms)
        if states.wave is None:
            return BoxStates(state, breakout), BoxOutput(info, None)
        phase = _WAVE.wave
        if not info.in_range:
            phase = phase.model_copy(update={"phase": 3, "phase_code": "breakout", "dir": 1})
        boosters = tuple(ctx.boosters) or _WAVE.boosters
        wave = _WAVE.model_copy(
            update={"wave": phase, "breakout": info.breakout, "boosters": boosters}
        )
        return BoxStates(state, breakout, replace(states.wave, cursor_ms=state.cursor_ms)), (
            BoxOutput(info, wave)
        )

    def build_boosters(
        self, inputs: BoosterInputs, now_ms: int, rules: StructureRules
    ) -> tuple[Booster, ...]:
        self._enter("build_boosters")
        return _WAVE.boosters

    def vp_levels(
        self, bars: Sequence[Bar1m], bin_usd: float, value_area_pct: float, price: float | None
    ) -> VpLevels | None:
        self._enter("vp_levels")
        self.profile_bars.append(len(bars))
        if not bars:
            return None
        low, high = min(b.low for b in bars), max(b.high for b in bars)
        return VpLevels(
            val=low, poc=(low + high) / 2, vah=high, bin_usd=bin_usd,
            volume_btc=sum(b.vol_base for b in bars), va_rel=None,
        )  # fmt: skip

    def attach_profile(
        self, info: RangeInfo, levels: VpLevels | None, price: float | None
    ) -> RangeInfo:
        if not info.in_range or levels is None:
            return info
        return info.model_copy(update={"poc": levels.poc, "vah": levels.vah, "val": levels.val})

    # 拐点
    def init_zigzag(self, level: PivotLevelName, rules: StructureRules) -> ZigzagState:
        return ZigzagState(level, rules.pivots.levels[level].timeframe, NO_CURSOR, AtrState(14))

    def step_zigzag(
        self, state: ZigzagState, bars: Sequence[BarAgg], rules: StructureRules
    ) -> tuple[ZigzagState, PivotLevel]:
        self._enter(f"step_zigzag:{state.level}")
        for bar in bars:
            if bar.open_ms <= state.cursor_ms:
                continue
            state = replace(state, cursor_ms=bar.open_ms, last_close=bar.close)
            down = bar.close < bar.open
            if (down and state.leg >= 0) or (not down and state.leg < 0):
                price = bar.high if down else bar.low
                pivot = Pivot(
                    "high" if down else "low", price, bar.open_ms, bar.close_ms, None, None
                )
                state = replace(
                    state, leg=-1 if down else 1, confirmed=(*state.confirmed, pivot)[-20:]
                )
        shown = tuple(
            PivotPoint(
                kind=p.kind, price=p.price, extreme_ms=p.extreme_ms, confirmed_ms=p.confirmed_ms,
                swing_pct=None, swing_atr=None,
            )
            for p in state.confirmed[-5:]
        )  # fmt: skip
        level = PivotLevel(
            level=state.level, timeframe=state.timeframe, unit_usd=None, n=2.0,
            confirmed=shown, pending=None,
        )  # fmt: skip
        return state, level

    def build_pivots_block(
        self, levels: Sequence[PivotLevel], rules: StructureRules
    ) -> PivotsBlock:
        by_name = {level.level: level for level in levels}
        return PivotsBlock(
            levels=tuple(by_name[name] for name in PIVOT_LEVELS),
            suspected=Suspected(available=False, reason="测试"),
            rule_version=rules.rule_version,
        )

    # 背离 / 套单
    def init_divergence(self, rules: StructureRules) -> DivergenceState:
        return DivergenceState(rules.divergence.timeframe, NO_CURSOR)

    def step_divergence(
        self, state: DivergenceState, bars: Sequence[BarAgg], rules: StructureRules
    ) -> tuple[DivergenceState, tuple[Divergence, ...]]:
        self._enter("step_divergence")
        for bar in bars:
            if bar.open_ms <= state.cursor_ms:
                continue
            state = replace(state, cursor_ms=bar.open_ms)
            if bar.vol_base >= SPIKE_VOL:
                found = Divergence(
                    f"bearish:{bar.open_ms}", "bearish", -1, bar.open_ms - HOUR, bar.open, 0.0,
                    bar.open_ms, bar.high, 0.0, bar.close_ms, None, "pending", bar.close_ms,
                    bar.close_ms + 3 * HOUR,
                )  # fmt: skip
                state = replace(state, open=(*state.open, found))
        return state, (*state.open, *state.closed)

    def init_traps(self, venue: Venue) -> TrapState:
        return TrapState(venue, NO_CURSOR)

    def step_traps(
        self, state: TrapState, bars: Sequence[BarAgg], ctx: TrapCtx, rules: StructureRules
    ) -> tuple[TrapState, tuple[Trap, ...]]:
        self._enter(f"step_traps:{state.venue}")
        self.trap_oi.append(len(ctx.oi))
        return replace(state, cursor_ms=bars[-1].open_ms), state.open

    # 哨兵引擎
    def evaluate_rules(
        self, snapshot: Snapshot, prev: Snapshot | None, cfg: EngineCfg, registry: Registry
    ) -> list[Candidate]:
        self._enter("evaluate_rules")
        out: list[Candidate] = []
        for spec in registry.runnable(snapshot.available):
            out.extend(spec.evaluate(snapshot, prev, cfg.rules[spec.rule_id]))
        return out

    def run_engine(
        self,
        candidates: Sequence[Candidate],
        recent_events: Sequence[SentinelEvent],
        now_ms: int,
        cfg: EngineCfg,
        *,
        context: str | None = None,
    ) -> list[SentinelEvent]:
        self._enter("run_engine")
        seen = {e.dedup_key: e.ts_ms for e in recent_events}
        out: list[SentinelEvent] = []
        for cand in candidates:
            last = seen.get(cand.dedup_key)
            if last is not None and last > now_ms - cfg.rules[cand.rule_id].dedup_s * 1000:
                continue
            seen[cand.dedup_key] = now_ms
            event = SentinelEvent(
                id=sentinel_event_id(cand.dedup_key, now_ms), ts_ms=now_ms, cat="structure",
                rule_id=cand.rule_id, rule_version=cfg.rule_version, dir=cand.dir,
                severity=cand.severity, price=cand.price, title=cand.title, lines=cand.lines,
                context=context, kv=cand.kv, dedup_key=cand.dedup_key,
            )  # fmt: skip
            out.append(event)
        return out

    def build_sentinels_block(
        self, events: Sequence[SentinelEvent], now_ms: int, cfg: EngineCfg
    ) -> SentinelsBlock:
        unique = sorted({e.id: e for e in events}.values(), key=lambda e: (-e.ts_ms, e.id))
        counts = tuple(
            CatCount(cat=cat, name=cfg.categories[cat], n=sum(e.cat == cat for e in unique))
            for cat in SENTINEL_CATS
        )
        return SentinelsBlock(
            events=tuple(unique[: cfg.engine.block_events]), counts_24h=counts,
            rule_version=cfg.rule_version,
        )  # fmt: skip

    def context_line(self, snapshot: Snapshot) -> str | None:
        block = snapshot.range_block
        return None if block is None else f"4H poc={block.range_4h.poc}"

    def calcs(self) -> Calcs:
        return Calcs(
            init_box=self.init_box, advance=self.advance, attach_profile=self.attach_profile,
            vp_levels=self.vp_levels, build_boosters=self.build_boosters,
            init_zigzag=self.init_zigzag, step_zigzag=self.step_zigzag,
            build_pivots_block=self.build_pivots_block, init_divergence=self.init_divergence,
            step_divergence=self.step_divergence, init_traps=self.init_traps,
            step_traps=self.step_traps, evaluate_rules=self.evaluate_rules,
            run_engine=self.run_engine, build_sentinels_block=self.build_sentinels_block,
            context_line=self.context_line, registry=fake_registry(),
        )  # fmt: skip


# ---------------------------------------------------------------- 线上一轮用的小工具
class Outbox:
    """推送入队函数的替身：记下每次交来的事件；`broken=True` 时入队即抛异常。"""

    def __init__(self, *, broken: bool = False) -> None:
        self.batches: list[tuple[SentinelEvent, ...]] = []
        self.broken = broken

    def __call__(self, events: Sequence[SentinelEvent]) -> int:
        self.batches.append(tuple(events))
        if self.broken:
            raise RuntimeError("推送队列坏了")
        return len(events)

    @property
    def rules(self) -> list[str]:
        return [event.rule_id for batch in self.batches for event in batch]


def burst(repo: MarketRepo, now_ms: int) -> None:
    """往库里放一分钟的大额强平（强平流任务平时做的事）；假规则据此出 `liq_burst`。"""
    minute = now_ms - now_ms % MIN
    repo.upsert_liq_buckets(
        [LiqBucket("binance", "BTC", minute, LIQ_USD * 2, 0.0, 12, True, False)]
    )
