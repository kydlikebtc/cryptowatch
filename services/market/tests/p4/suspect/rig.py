"""疑似拐点任务测试的造数工具：随机游走的 4H 行情、真实的小级 ZigZag、面板行与一套任务。"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path

from pydantic import BaseModel

from contract import PivotsBlock, Suspected, samples
from market.calc.pivots import init_state, step
from market.calc.state_codec import dump_state, state_key
from market.calc.states import ZigzagState
from market.config import Settings
from market.domain_p2 import BarAgg, CalcStateRecord
from market.p4.api import CycleCtx, JobResult, P4Deps
from market.p4.storage import P4Store
from market.p4.suspect_book import PANEL_FACTORS
from market.p4.suspect_job import SuspectJob, build_job
from market.rules.structure_model import StructureRules
from market.runtime.p2.step import StepOutput
from market.storage.repo import MarketRepo
from quant.factors.spec import FactorValue, load_factor_set
from quant.pivots.conditions import CONDITION_IDS, ConditionId, ConditionValue
from quant.pivots.truth import PivotKind, PivotRow
from quant.series import Bar, Point, Tf

from ..helpers import DAY, HOUR, MIN, T0

H4 = 4 * HOUR
WEEK = 7 * DAY
MONDAY = T0 + 3 * DAY
"""2026-12-21 周一 00:00 UTC。"""
START = T0 - 200 * H4
SETTLED = 2 * MIN
"""收盘之后多久跑一轮。"""
BASE_BLOCK: PivotsBlock = samples.build_pivots_block()
FACTORS = load_factor_set().by_id()


@cache
def walk(count: int, seed: int = 11) -> tuple[Bar, ...]:
    """从 `START` 起的随机游走；放量与长影线都会偶尔出现。"""
    rng, close, out = random.Random(seed), 100_000.0, list[Bar]()  # noqa: S311 - 只为造数
    for i in range(count):
        open_, close = close, close * (1 + rng.gauss(0, 0.008))
        vol = 100.0 * (3.0 if rng.random() < 0.15 else rng.uniform(0.6, 1.2))
        buy = vol * rng.uniform(0.35, 0.65)
        out.append(Bar(
            open_ms=START + i * H4, close_ms=START + (i + 1) * H4, open=open_, close=close,
            high=max(open_, close) * (1 + abs(rng.gauss(0, 0.004))),
            low=min(open_, close) * (1 - abs(rng.gauss(0, 0.004))),
            vol_base=vol, buy_base=buy, sell_base=vol - buy, coverage=1.0,
        ))  # fmt: skip
    return tuple(out)


@dataclass
class MemoryReader:
    """内存里的 `SeriesReader`：只有币安永续 4H 条与给定的点序列。"""

    series: Sequence[Bar]
    metrics: Mapping[str, Sequence[Point]] = field(default_factory=dict)
    symbol: str = "BTC"

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        if (venue, market, tf) != ("binance", "perp", "4h"):
            return ()
        return tuple(b for b in self.series if start_ms < b.close_ms <= end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        found = self.metrics.get(metric, ())
        return tuple(p for p in found if start_ms < p.avail_ms <= end_ms)


def _agg(bar: Bar) -> BarAgg:
    return BarAgg("binance", "perp", "BTC", "4h", bar.open_ms, bar.open, bar.high, bar.low,
                  bar.close, bar.vol_base, bar.buy_base, bar.sell_base, 240)  # fmt: skip


def put_panel(store: P4Store, ts_ms: int, ids: Iterable[str] = PANEL_FACTORS) -> None:
    """一格面板里条件要用的因子，全部中性。"""
    store.upsert_factor_values(
        [FactorValue(i, FACTORS[i].version, ts_ms, True, 0.1, None, 0.1, 1.0, 100, 0.0, None, ts_ms)
         for i in ids], "live",
    )  # fmt: skip


@dataclass
class Rig:
    """行情按时间一根根放出来；`run(now)` 相当于主循环里的一轮。"""

    repo: MarketRepo
    store: P4Store
    settings: Settings
    structure: StructureRules
    bars: tuple[Bar, ...] = field(default_factory=lambda: walk(400))
    metrics: Mapping[str, Sequence[Point]] = field(default_factory=dict)
    zigzag: ZigzagState = field(init=False)
    job: SuspectJob = field(init=False)

    def __post_init__(self) -> None:
        self.zigzag = init_state("small", self.structure)
        self.restart()

    def restart(self, rules_dir: Path | None = None) -> None:
        """重启进程：任务重建，库保留。"""
        settings = self.settings.model_copy(update={"p4_rules_dir": rules_dir})
        self.job = build_job(settings, self.store)

    def feed_p2(self, now_ms: int) -> None:
        """P2 的一步：把已收盘的 4H 条喂给真实的 ZigZag，状态落库。"""
        closed = [_agg(b) for b in self.bars if b.close_ms <= now_ms]
        self.zigzag, _ = step(self.zigzag, closed, self.structure)
        self.save_zigzag(now_ms)

    def save_zigzag(self, now_ms: int) -> None:
        self.repo.save_calc_state(CalcStateRecord(
            state_key(ZigzagState, "small"), self.structure.rule_version, self.zigzag.cursor_ms,
            dump_state(self.zigzag), now_ms,
        ))  # fmt: skip

    def cycle(
        self, now_ms: int, blocks: Mapping[str, BaseModel] | None = None, *, ready: bool = True
    ) -> JobResult:
        """只跑任务，不动 P2 与面板。"""
        reader = MemoryReader([b for b in self.bars if b.close_ms <= now_ms], self.metrics)
        deps = P4Deps(self.store, reader, None, self.settings, self.repo)
        output = StepOutput(now_ms, 1.0, pivots=BASE_BLOCK) if ready else None
        shown = {"pivots": BASE_BLOCK} if blocks is None else blocks
        return self.job.run(CycleCtx(now_ms, shown, output), deps)

    def run(self, now_ms: int, *, panel: bool = True) -> Suspected:
        """P2 走一步、面板落这一格、任务跑一轮，返回打进块里的结论。"""
        self.feed_p2(now_ms)
        if panel:
            put_panel(self.store, now_ms // H4 * H4)
        return suspected(self.cycle(now_ms))

    def drain(self, now_ms: int, *, panel: bool = True, limit: int = 20) -> Suspected:
        """跑到补算完为止。"""
        for _ in range(limit):
            view = self.run(now_ms, panel=panel)
            if view.reason is None or "补算" not in view.reason:
                return view
        raise AssertionError(f"{limit} 轮还没补完")


def suspected(result: JobResult) -> Suspected:
    """补丁里的疑似拐点；顺便确认其余内容原样保留。"""
    block = result.patched["pivots"]
    assert isinstance(block, PivotsBlock)
    assert block.levels == BASE_BLOCK.levels
    return block.suspected


# ---------------------------------------------------------------- 直接造样本行
def values_of(hits: Sequence[str] = (), missing: Sequence[str] = ()) -> tuple[ConditionValue, ...]:
    """门槛成立的一行：`hits` 命中，`missing` 不可用，其余未命中。"""

    def one(cid: ConditionId) -> ConditionValue:
        if cid in missing:
            return ConditionValue(cid, None, None, "no_data")
        return ConditionValue(cid, cid == "X1" or cid in hits, 1.23456, None)

    return tuple(one(cid) for cid in CONDITION_IDS)


def row(
    close_ms: int, hits: Sequence[str] = (), *, pivot: bool | None = True,
    kind: PivotKind = "high", missing: Sequence[str] = (), after: int = 2,
) -> PivotRow:  # fmt: skip
    """收盘在 `close_ms` 的样本行，`after` 根之后决出。"""
    decided = None if pivot is None else close_ms + after * H4
    return PivotRow(close_ms - H4, kind, values_of(hits, missing), pivot, decided)


def without_values(rows: Iterable[PivotRow]) -> list[tuple[int, str, bool | None, int | None]]:
    return [(r.bar_ms, r.kind, r.is_pivot, r.decided_ms) for r in rows]


def reset(row: PivotRow) -> PivotRow:
    """去掉判定，只留冻结的部分。"""
    return replace(row, is_pivot=None, decided_ms=None)
