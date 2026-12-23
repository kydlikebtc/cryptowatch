"""任务一侧测试的场景：往库里放好宏观数据，再用真实的读取器跑一轮。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from contract import MacroBlock, samples
from contract.macro import MacroItem
from market.config import Settings
from market.domain import Bar1m, BarHtf
from market.p4.api import CycleCtx, JobResult, P4Deps
from market.p4.macro.build import MacroJob, build_job
from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, Point

from .wiring_rig import hourly

TOP = 1_798_016_400_000  # 2026-12-23 09:00 UTC 整点
NOW = TOP + 200_000  # 过了面板的 120 秒：这一格是 09:00
WEEK_H = 168
PLACEHOLDERS = (
    "stablecoin_cap", "etf_flow", "onchain_pnl", "onchain_cdd", "econ_calendar", "kalshi_fed",
    "nasdaq",
)  # fmt: skip
"""P1 规则文件里的占位条目与顺序。"""


def placeholder(item_id: str) -> MacroItem:
    if item_id == "stablecoin_cap":
        return MacroItem(
            id=item_id, title="稳定币总市值", available=True, reason=None, value=312.5,
            unit="usd_bn", change_7d_pct=0.4, as_of_ms=TOP, source="DefiLlama",
        )  # fmt: skip
    return MacroItem(
        id=item_id, title=item_id, available=False, reason="未接入：占位", value=None, unit=None,
        change_7d_pct=None, as_of_ms=None, source=None,
    )  # fmt: skip


def p1_macro() -> MacroBlock:
    """P1 发布的占位块。"""
    return MacroBlock(items=tuple(placeholder(item_id) for item_id in PLACEHOLDERS))


def both_blocks() -> dict[str, BaseModel]:
    return {"macro": p1_macro(), "range": samples.build_range_block()}


@dataclass(frozen=True)
class World:
    """一个库 + 一份配置。"""

    repo: MarketRepo
    store: P4Store
    settings: Settings

    def job(self) -> MacroJob:
        return build_job(self.settings, self.store)

    def deps(self, now_ms: int) -> P4Deps:
        params = ReaderParams(own_min_coverage=0.9, basis_step_ms=300_000, stable_delay_ms=0)
        reader = MarketReader(self.repo, self.store, "BTC", now_ms, params)
        return P4Deps(self.store, reader, self.settings.p4_rules_dir, self.settings, self.repo)

    def run(
        self, now_ms: int = NOW, blocks: Mapping[str, BaseModel] | None = None,
        job: MacroJob | None = None,
    ) -> JobResult:  # fmt: skip
        ctx = CycleCtx(now_ms, both_blocks() if blocks is None else blocks)
        return (job or self.job()).run(ctx, self.deps(now_ms))

    def macro(self, now_ms: int = NOW) -> MacroBlock:
        block = self.run(now_ms).patched["macro"]
        assert isinstance(block, MacroBlock)
        return block

    def item(self, item_id: str, now_ms: int = NOW) -> MacroItem:
        return next(item for item in self.macro(now_ms).items if item.id == item_id)

    # -------------------------------------------------------- 往库里放数据
    def add_onchain(self, days: int = 95, *, seen_ms: int = TOP) -> None:
        """到昨天为止连续 `days` 天；净实现盈亏逐日 +1 百万，最后一天是 1 亿美元。"""
        last = TOP // DAY_MS * DAY_MS - DAY_MS
        stamps = [last - i * DAY_MS for i in range(days)]
        self.store.insert_points(
            {
                "onchain.nrpl_usd": [
                    Point(ts, seen_ms, 1e8 - i * 1e6, None) for i, ts in enumerate(stamps)
                ],
                "onchain.cdd": [Point(ts, seen_ms, 4e7, None) for ts in stamps],
            }
        )

    def add_qqq(self, *bars: BarHtf) -> None:
        self.repo.upsert_bars_htf(bars or qqq_week())

    def add_btc(self, past: float = 100_000.0, now: float = 110_000.0, *, at_ms: int = TOP) -> None:
        """币安永续 1m K 线：`at_ms` 与一周前各放收盘前的 15 根，收盘价分别是 `now` 与 `past`。"""
        ends = ((at_ms - WEEK_H * HOUR_MS, past), (at_ms, now))
        self.repo.upsert_bars_1m(
            [
                Bar1m("binance", "perp", "BTC", end - i * MINUTE_MS, p, p, p, p, 2.0, 1.0, 1.0)
                for end, p in ends
                for i in range(15, 0, -1)
            ]
        )

    def add_agenda(self, *entries: CalendarEntry, source: str = "bea", age_h: float = 1) -> None:
        kinds = frozenset(entry.kind for entry in entries)
        fetched = int(NOW - age_h * HOUR_MS)
        feed = CalendarFeed(source, kinds, tuple(entries), fetched)
        MacroState(self.store).save_feed(feed, fetched)

    def fail(self, source: str, reason: str) -> None:
        MacroState(self.store).record(source, SourceStatus(False, NOW, reason))


def qqq_week(last_close_ms: int = TOP, past: float = 600.0, now: float = 612.0) -> list[BarHtf]:
    return hourly(last_close_ms, [past] * WEEK_H + [now])
