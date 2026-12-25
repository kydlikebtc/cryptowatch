"""拐点盘面测试用的一段行情：1m 条、持仓量、强平、费率，以及数据按到达时刻陆续落库的线上过程。"""

from __future__ import annotations

from dataclasses import dataclass

from market.domain import Bar1m, FundingSnap, OiSnap, Venue
from market.domain_p2 import LiqBucket
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.pivot_contexts import LIVE_SETTLE_MS, PivotContexts
from market.runtime.p2.runner import Runner
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, SERIES, T0, FakeCalcs, bar_1m

OI_VENUES: tuple[Venue, ...] = ("binance", "bybit", "okx")
LIQ_VENUES: tuple[Venue, ...] = ("binance", "bybit")
FUNDING_FROM = T0 - 32 * DAY
SPOT_LATE_MS = 60_000  # 现货那根 1m 条比永续晚一轮到
LIQ_LATE_MS = 4_000  # 强平桶在一分钟走完、再过几秒才落库
LIQ_REVISE_MS = 150_000  # 两分半之后又来一次修订


def oi_snap(venue: Venue, ts_ms: int) -> OiSnap:
    step = (ts_ms - T0) // MIN
    return OiSnap(venue, "BTC", ts_ms, 50_000.0 + step * (1 + len(venue)) / 10, 0.0)


def liq_bucket(venue: Venue, open_ms: int, *, revised: bool = True) -> LiqBucket:
    """`revised=False` 是第一次落库时的样子：少了一笔迟到的强平。"""
    minute = (open_ms - T0) // MIN
    late = 700.0 if revised and minute % 240 == 239 else 0.0  # 4H 收盘前的最后一分钟才有迟到的
    return LiqBucket(
        venue, "BTC", open_ms, 1000.0 + minute % 97 + late, 400.0 + minute % 31, 1,
        not late, venue == "binance",
    )  # fmt: skip


def funding_snap(ts_ms: int) -> FundingSnap:
    return FundingSnap("binance", "BTC", ts_ms, (ts_ms // HOUR * 37 % 101) / 10_000, 8.0)


def seed_rest(repo: MarketRepo, until_ms: int) -> None:
    """`until_ms` 之前的持仓量、强平与费率（都已落定）。"""
    repo.insert_oi([oi_snap(v, ts) for v in OI_VENUES for ts in range(T0, until_ms, 5 * MIN)])
    repo.upsert_liq_buckets(
        [liq_bucket(v, ts) for v in LIQ_VENUES for ts in range(T0, until_ms, MIN)]
    )
    repo.insert_funding([funding_snap(ts) for ts in range(FUNDING_FROM, until_ms, HOUR)])


@dataclass
class Arrivals:
    """线上过程里数据的到达：`until(now)` 把 `now` 之前该到的都落库。"""

    repo: MarketRepo
    from_ms: int
    _done_ms: int = 0

    def __post_init__(self) -> None:
        self._done_ms = self.from_ms

    def _bars(self, now_ms: int) -> list[Bar1m]:
        out: list[Bar1m] = []
        for venue, market in SERIES:
            late = SPOT_LATE_MS if market == "spot" else 0
            first = (self._done_ms - late - T0) // MIN
            last = (now_ms - late - T0) // MIN
            out.extend(bar_1m(venue, market, m) for m in range(first, last))
        return out

    def _liq(self, now_ms: int) -> list[LiqBucket]:
        def span(late_ms: int) -> range:
            first = (self._done_ms - late_ms - T0) // MIN
            return range(T0 + first * MIN, T0 + (now_ms - late_ms - T0) // MIN * MIN, MIN)

        fresh = [liq_bucket(v, ts, revised=False) for v in LIQ_VENUES for ts in span(LIQ_LATE_MS)]
        revised = [liq_bucket(v, ts) for v in LIQ_VENUES for ts in span(LIQ_REVISE_MS)]
        return [*fresh, *revised]

    def until(self, now_ms: int) -> None:
        self.repo.upsert_bars_1m(self._bars(now_ms))
        self.repo.upsert_liq_buckets(self._liq(now_ms))
        first5 = -(-self._done_ms // (5 * MIN)) * 5 * MIN
        self.repo.insert_oi(
            [oi_snap(v, ts) for v in OI_VENUES for ts in range(first5, now_ms, 5 * MIN)]
        )
        first_h = -(-self._done_ms // HOUR) * HOUR
        self.repo.insert_funding([funding_snap(ts) for ts in range(first_h, now_ms, HOUR)])
        self._done_ms = now_ms


def live_pipeline(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs
) -> P2Pipeline:
    params = LiveParams(
        perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
        htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
    )  # fmt: skip
    contexts = PivotContexts(repo, rules, "BTC", settle_ms=LIVE_SETTLE_MS)
    return P2Pipeline(
        Runner(fake.calcs(), rules, cfg, "BTC", contexts=contexts),
        repo,
        LiveFrames(repo, rules, "BTC", BarCache(repo), params),
    )


def rebuild(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, now_ms: int, *, fresh: bool = True
) -> Restored:
    """全新的计算器从零重建到 `now_ms`，等于重启之后看到的样子。"""
    runner = Runner(
        FakeCalcs(rules).calcs(), rules, cfg, "BTC", contexts=PivotContexts(repo, rules, "BTC")
    )
    restored = Bootstrap(runner, repo, Tuning()).restore(now_ms, fresh=fresh)
    assert restored is not None
    return restored
