"""长稳跑用的行情库（`market.runtime.soak`）：按线上的行数与形状灌满若干天。

全部走仓储自己的写入方法，不直接碰表：约束照常检查，表结构改了也不用跟着改这里。按天、按序列一批批
写，与线上回补的写法一致，库文件里各序列的页也就同样交错着放。

没有灌的几样，都与历史长短无关：订单簿与期权链线上也只留最近几份，由头一轮的采集补上；宏观日历、
拐点组合的每周统计由任务自己产生；计算器状态留空，头一轮因此要把结构状态整个重建一遍。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import batched
from typing import Final, Literal

from common.logging import get_logger
from contract import SentinelEvent, sentinel_event_id
from market.domain import DvolPoint, StablecoinCap
from market.domain_p2 import ExpiryStat
from market.domain_p6 import TakerHour
from market.p4.score_rules import BoundScorer
from market.p4.storage import P4Store, ScoreRecord
from market.runtime.soak_tape import (
    BAR_SERIES,
    FUNDING_VENUES,
    LIQ_VENUES,
    OI_VENUES,
    PRICE_VENUES,
    TRADE_SERIES,
    PriceTape,
    wobble,
)
from market.runtime.tuning import DAY_MS, HOUR_MS, HTF_MS, MINUTE_MS
from market.storage.repo import MarketRepo
from quant.factors.metrics import BREAKOUT_STATES, METRICS, WAVE_PHASES, MetricSpec
from quant.factors.spec import FactorSet, FactorSpec, FactorValue
from quant.outcomes import Outcome, OutcomeEvent
from quant.pivots.conditions import CONDITION_IDS, ConditionValue
from quant.pivots.truth import PivotRow
from quant.scorer.score import Contribution, band_of
from quant.series import OFFICIAL_STEP_MS, Point, is_official

__all__ = ["SeedPlan", "expiry_days", "seed"]

_log = get_logger(__name__)

_OPTIONS_MS: Final = 5 * MINUTE_MS
_EXPIRIES: Final = 13
_EVENTS_PER_DAY: Final = 12
_EVENT_KEEP_DAYS: Final = 30
_REPLAY_PER_DAY: Final = 6
_REPLAY_PRICE: Final = 60_000.0
"""长回放比造的走势更早，没有对应的价；统计只用收益率，给个定值即可。"""
_BATCH: Final = 5000
_SEED_BASELINE_N: Final = 1080

_METRIC_LEVELS: Final[dict[str, tuple[float, float]]] = {
    "opt.gex_usd": (1.2e7, 6e7), "opt.gamma_flip": (97_000.0, 9_000.0),
    "opt.skew_25d_7d": (4.0, 6.0), "opt.pc_ratio_oi": (0.7, 0.3),
    "opt.maxpain_pull": (3.0, 6.0), "ls.top_pos": (2.1, 0.8), "ls.global_acct": (1.9, 0.8),
    "ls.acct": (2.0, 0.8), "onchain.nrpl_usd": (3e8, 9e8), "onchain.loss_usd": (2e8, 3e8),
    "onchain.cdd": (1.5e7, 2e7), "p2.booster.O_dvol_pct": (50.0, 100.0),
    "p2.range4h.in_range": (0.5, 1.0), "p2.range4h.pos_pct": (50.0, 100.0),
    "p2.range4h.age_rel": (1.0, 1.6), "p2.range4h.edge_dist_atr": (1.0, 1.8),
}  # fmt: skip
"""数值序列的（中心, 全幅）；没列的按 z 值那样在 0 上下取。"""
_METRIC_STEPS: Final[tuple[tuple[str, int], ...]] = (
    ("opt.", _OPTIONS_MS), ("ls.", _OPTIONS_MS), ("p2.", HOUR_MS), ("onchain.", DAY_MS),
)  # fmt: skip
"""落在点序列表里的几类与各自的间隔；其余序列来自别的表或别的库。"""
_EVENT_RULES: Final[tuple[tuple[str, str], ...]] = (
    ("price_spike", "market"), ("box_breakout", "structure"), ("cvd_divergence", "market"),
    ("basis_extreme", "derivatives"), ("maxpain_shift", "options"), ("trap_state", "structure"),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class SeedPlan:
    """灌多少。

    Attributes:
        now_ms: 灌到哪一刻（不含）；整分钟。
        days: 往回灌多少天。
        history_days: 可回灌的因子（正式格）与长回放样本另有多少天，接在上面那段之前；0 为没有。
    """

    now_ms: int
    days: int
    history_days: int = 0

    @property
    def start_ms(self) -> int:
        return self.now_ms - self.days * DAY_MS


def expiry_days(now_ms: int) -> tuple[int, ...]:
    """挂着的交割日（UTC 零点）：近几天、近几周、近几月，与线上的条数相同。"""
    today = now_ms // DAY_MS * DAY_MS
    ahead = (1, 2, 3, 7, 14, 21, 28, 56, 84, 112, 182, 273, 364)
    return tuple(today + day * DAY_MS for day in ahead)


def _steps(start_ms: int, end_ms: int, step_ms: int) -> range:
    """`[start_ms, end_ms)` 里能被 `step_ms` 整除的各个时刻。"""
    return range(-(-start_ms // step_ms) * step_ms, end_ms, step_ms)


class _Seeder:
    """灌一份库；`counts` 记各类写了多少行。"""

    def __init__(
        self, repo: MarketRepo, p4: P4Store, bound: BoundScorer, tape: PriceTape, plan: SeedPlan
    ) -> None:
        self._repo = repo
        self._p4 = p4
        self._bound = bound
        self._tape = tape
        self._plan = plan
        self.counts: Counter[str] = Counter()

    def _put[T](self, name: str, write: Callable[[Sequence[T]], int], rows: Iterable[T]) -> None:
        for batch in batched(rows, _BATCH):
            self.counts[name] += write(batch)

    # ------------------------------------------------------------ 每分钟的几类
    def day(self, start_ms: int, end_ms: int) -> None:
        """一天的 K 线、成交、强平与快照。"""
        tape, repo = self._tape, self._repo
        minutes = _steps(start_ms, end_ms, MINUTE_MS)
        for venue, market in BAR_SERIES:
            bars = (tape.bar(venue, market, at) for at in minutes)
            self._put("bars_1m", repo.upsert_bars_1m, bars)
        for venue, market in TRADE_SERIES:
            trades = (tape.trades(venue, market, at) for at in minutes)
            self._put("trade_buckets", repo.upsert_trade_buckets, trades)
        for venue in LIQ_VENUES:
            liq = (tape.liquidations(venue, at) for at in minutes)
            self._put("liq_buckets", repo.upsert_liq_buckets, liq)
        for venue in OI_VENUES:
            self._put("oi_snaps", repo.insert_oi, (tape.oi(venue, at) for at in minutes))
        for venue in FUNDING_VENUES:
            rates = (tape.funding(venue, at) for at in minutes)
            self._put("funding_snaps", repo.insert_funding, rates)
        for venue in PRICE_VENUES:
            self._put("price_snaps", repo.insert_prices, (tape.prices(venue, at) for at in minutes))
        self._options(start_ms, end_ms)

    def _options(self, start_ms: int, end_ms: int) -> None:
        """一天的 DVOL 与各交割日的痛点。"""
        symbol = self._tape.symbol
        times = _steps(start_ms, end_ms, _OPTIONS_MS)
        dvol = (DvolPoint(symbol, at, 45 + 12 * wobble(at // HOUR_MS, 11)) for at in times)
        self._put("dvol_points", self._repo.upsert_dvol, dvol)
        stats = (
            ExpiryStat(
                symbol, at, datetime.fromtimestamp(day / 1000, UTC).date().isoformat(),
                round(self._tape.price(at), -3), 9_000.0 * (1 + wobble(at, index)),
            )
            for at in times
            for index, day in enumerate(expiry_days(at))
        )  # fmt: skip
        self._put("expiry_stats", self._repo.insert_expiry_stats, stats)

    # ------------------------------------------------------------ 稀疏的几类
    def sparse(self) -> None:
        """高周期 K 线、日度序列、小时买卖量。"""
        tape, repo, plan = self._tape, self._repo, self._plan
        for interval in ("1h", "4h", "1d"):
            step = HTF_MS[interval]
            times = _steps(plan.start_ms, plan.now_ms - step + 1, step)
            for symbol in (None, "QQQ"):
                bars = (tape.htf(interval, at, symbol) for at in times)
                self._put("bars_htf", repo.upsert_bars_htf, bars)
        days = _steps(plan.start_ms, plan.now_ms, DAY_MS)
        caps = (StablecoinCap(at, 2.6e11 + (at - plan.start_ms) / DAY_MS * 1e8) for at in days)
        self._put("stablecoin_caps", repo.upsert_stablecoin_caps, caps)
        hours = (
            TakerHour("okx", "perp", tape.symbol, at, 1000 + 400 * wobble(at, 21), 1200.0)
            for at in _steps(plan.start_ms, plan.now_ms - HOUR_MS + 1, HOUR_MS)
        )
        self._put("taker_hours", repo.upsert_taker_hours, hours)

    def metrics(self) -> None:
        """P4 的点序列：期权派生量、多空比、结构序列、链上日度。"""
        for spec in METRICS:
            step = next((ms for head, ms in _METRIC_STEPS if spec.name.startswith(head)), None)
            if step is None:
                continue
            for name in [f"{spec.name}:{venue}" for venue in spec.venues] or [spec.name]:
                points = _metric_points(spec, name, self._plan, step)
                self._put(
                    "p4_metric_points",
                    lambda batch, name=name: self._p4.insert_points({name: batch}),  # type: ignore[misc]
                    points,
                )

    # ------------------------------------------------------------ P4 的面板、评分与样本
    def panel(self, factors: FactorSet) -> None:
        """因子面板：每个整点一格；可回灌的因子再加一段只有正式格的长历史。"""
        plan = self._plan
        for spec in factors.factors:
            live = (_factor_value(spec, at) for at in _steps(plan.start_ms, plan.now_ms, HOUR_MS))
            self._put(
                "p4_factor_values", lambda rows: self._p4.upsert_factor_values(rows, "live"), live
            )
            if not spec.seedable or not plan.history_days:
                continue
            first = plan.start_ms - plan.history_days * DAY_MS
            old = (_factor_value(spec, at) for at in _steps(first, plan.start_ms, OFFICIAL_STEP_MS))
            self._put(
                "p4_factor_values", lambda rows: self._p4.upsert_factor_values(rows, "seed"), old
            )

    def scores(self) -> None:
        """线上评分：每个正式格一行，带全部因子的贡献明细。

        最近一格留给任务自己算：它会拿现在的规则重算那一格去核对，造的分数对不上会报错。
        """
        until = self._plan.now_ms - OFFICIAL_STEP_MS
        times = _steps(self._plan.start_ms, until, OFFICIAL_STEP_MS)
        records = (_score(self._bound, at) for at in times)
        self._put("p4_score_values", self._p4.insert_scores, records)

    def pivots(self) -> None:
        """疑似拐点的样本行：平均一天两条，都已有判定。"""
        times = _steps(self._plan.start_ms, self._plan.now_ms - 14 * DAY_MS, 3 * OFFICIAL_STEP_MS)
        self._put("p4_pivot_rows", self._p4.insert_pivot_rows, (_pivot(at) for at in times))

    def events(self, windows_h: Sequence[int], rule_version: str) -> None:
        """哨兵事件（线上只留最近一段）与它们的事后表现（一直留着）。

        版本要用现行的：统计任务不看旧版本，用错了这批行就白灌，那一步的耗时也就没测到。
        """
        plan = self._plan
        step = DAY_MS // _EVENTS_PER_DAY
        times = _steps(plan.start_ms, plan.now_ms, step)
        events = [_event(at, self._tape.price(at), rule_version) for at in times]
        recent = [e for e in events if e.ts_ms >= plan.now_ms - _EVENT_KEEP_DAYS * DAY_MS]
        self._put("sentinel_events", self._repo.insert_sentinel_events, recent)
        self._put("p4_outcome_events", self._p4.register_events, map(_outcome_event, events))
        due = (
            _outcome(event, hours)
            for event in events
            for hours in windows_h
            if event.ts_ms + (hours + 1) * HOUR_MS < plan.now_ms
        )
        self._put("p4_sentinel_outcomes", self._p4.insert_outcomes, due)

    def replayed(self, windows_h: Sequence[int], rule_version: str) -> None:
        """导入过的长回放样本，铺满更早的那段长历史；统计时每次都要整份读出来。"""
        plan = self._plan
        first = plan.start_ms - plan.history_days * DAY_MS
        events = (
            _event(at, _REPLAY_PRICE, rule_version)
            for at in _steps(first, plan.start_ms, DAY_MS // _REPLAY_PER_DAY)
        )
        pairs = (
            (replace(_outcome_event(event), source="replay"), _outcome(event, hours))
            for event in events
            for hours in windows_h
        )
        self._put("p4_replay_outcomes", self._p4.upsert_replay_outcomes, pairs)


# ------------------------------------------------------------ 一行一行怎么造
def _metric_points(spec: MetricSpec, name: str, plan: SeedPlan, step: int) -> Iterable[Point]:
    salt = sum(name.encode())
    states = BREAKOUT_STATES if "breakout" in name else WAVE_PHASES
    center, width = _METRIC_LEVELS.get(spec.name, (0.0, 3.0))
    late_ms = DAY_MS + 3 * HOUR_MS if step == DAY_MS else 0
    for at in _steps(plan.start_ms, plan.now_ms - late_ms, step):
        slow = wobble(at // (6 * HOUR_MS), salt)
        if spec.kind == "text":
            yield Point(at, at, None, states[int(slow * len(states))])
        else:
            value = center + width * (0.8 * slow + 0.2 * wobble(at, salt) - 0.5)
            yield Point(at, at + late_ms, value, None)


def _factor_value(spec: FactorSpec, at: int) -> FactorValue:
    """大约二十格里缺一格，与线上一样不是格格都有数。"""
    salt = sum(spec.id.encode())
    slot, slow = at // HOUR_MS, wobble(at // DAY_MS, salt)
    raw: float | None = 2.0 * slow + wobble(slot, salt) - 1.5
    norm: float | None = max(-1.0, min(1.0, (raw or 0.0) / 1.5))
    category = spec.categories[int(slow * len(spec.categories))] if spec.categories else None
    missing = wobble(slot, salt + 1) < 0.05
    if category is not None or missing:
        raw = norm = None
    return FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=at, official=is_official(at),
        raw=raw, cat=None if missing else category, norm=norm,
        coverage=0.4 if missing else 1.0, baseline_n=0 if norm is None else _SEED_BASELINE_N,
        seed_share=0.0, reason="low_coverage" if missing else None, as_of_ms=at,
    )  # fmt: skip


def _score(bound: BoundScorer, at: int) -> ScoreRecord:
    rules = bound.scorer.rules
    contributions = tuple(
        Contribution(
            factor_id=weight.factor, weight=weight.weight, sign=weight.sign, layer=weight.layer,
            norm=2 * wobble(at, index) - 1, cat=None,
            points=weight.weight * (wobble(at, index + 100) - 0.5), excluded=None,
        )
        for index, weight in enumerate(rules.weights)
        if weight.weight > 0
    )  # fmt: skip
    score = round(sum(item.points or 0.0 for item in contributions))
    return ScoreRecord(
        ts_ms=at, scorer_version=rules.scorer_version, config_hash=bound.scorer.config_hash,
        source="live", role="live", official=True, score=score,
        band=band_of(score, rules.bands).code, coverage=1.0, core_coverage=1.0,
        contributions=contributions, created_ms=at + 2 * MINUTE_MS,
    )  # fmt: skip


def _pivot(at: int) -> PivotRow:
    conditions = tuple(
        ConditionValue(cid, wobble(at, index) < 0.4, wobble(at, index + 50) * 3, None)
        for index, cid in enumerate(CONDITION_IDS)
    )
    kind: Literal["high", "low"] = "high" if wobble(at, 71) < 0.5 else "low"
    return PivotRow(at, kind, conditions, wobble(at, 72) < 0.3, at + 7 * DAY_MS)


def _event(at: int, price: float, rule_version: str) -> SentinelEvent:
    pick = int(wobble(at, 81) * len(_EVENT_RULES))
    rule_id, cat = _EVENT_RULES[pick]
    direction: Literal[1, -1] = 1 if wobble(at, 82) < 0.5 else -1
    key = f"{rule_id}:{direction}"
    return SentinelEvent.model_validate(
        {
            "id": sentinel_event_id(key, at), "ts_ms": at, "cat": cat, "rule_id": rule_id,
            "rule_version": rule_version, "dir": direction, "severity": "info",
            "price": price, "title": "长稳跑造的事件",
            "lines": ("与真实事件一样长的一句说明，占住相近的字节数", "第二句说明"),
            "context": "4H 箱体内，靠近上沿", "kv": (("窗口", "15 分钟"), ("触发线", "1.0%")),
            "dedup_key": key,
        }
    )  # fmt: skip


def _outcome_event(event: SentinelEvent) -> OutcomeEvent:
    return OutcomeEvent(
        event_id=event.id, rule_id=event.rule_id, rule_version=event.rule_version, cat=event.cat,
        dir=event.dir, severity=event.severity, ts_ms=event.ts_ms, price=event.price,
        source="live",
    )  # fmt: skip


def _outcome(event: SentinelEvent, hours: int) -> Outcome:
    move = (wobble(event.ts_ms, hours) - 0.5) * hours**0.5
    return Outcome(
        event_id=event.id, window_h=hours, ret_pct=move, mfe_pct=abs(move) + 0.4,
        mae_pct=-abs(move) - 0.3, entry_px=event.price or 1.0, used=hours * 4,
        expected=hours * 4, filled_ms=event.ts_ms + (hours + 1) * HOUR_MS,
    )  # fmt: skip


def seed(
    repo: MarketRepo,
    p4: P4Store,
    bound: BoundScorer,
    tape: PriceTape,
    plan: SeedPlan,
    *,
    factors: FactorSet,
    windows_h: Sequence[int],
    rule_version: str,
) -> dict[str, int]:
    """把一份空库灌满，返回各类写入的行数。重复执行结果相同（全是幂等写入）。

    Args:
        p4: 与 `repo` 同一个库的 P4 仓储，表已经建好。
        bound: 线上评分规则；`factors` 是面板用的因子集。
        windows_h: 事后表现的各个窗口，小时。
        rule_version: 现行哨兵规则的版本，写进造出来的事件。
    """
    seeder = _Seeder(repo, p4, bound, tape, plan)
    for index in range(plan.days):
        start = plan.start_ms + index * DAY_MS
        seeder.day(start, start + DAY_MS)
        if (index + 1) % 20 == 0:
            _log.info("soak_seeding", days=index + 1, of=plan.days)
    seeder.sparse()
    seeder.metrics()
    seeder.panel(factors)
    seeder.scores()
    seeder.pivots()
    seeder.events(windows_h, rule_version)
    seeder.replayed(windows_h, rule_version)
    _log.info("soak_seeded", days=plan.days, rows=dict(seeder.counts))
    return dict(seeder.counts)
