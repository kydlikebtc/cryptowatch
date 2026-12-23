"""一轮的编排：快车道（每 60 秒）与慢车道（每 5 分钟，由取数循环触发）。

```
快：权重记账 → 健康汇总 → hl_positions → panorama → chain_ladder → chain_sentinels
    → 小时读数 → 并发发布 → 状态文件
慢：cex_positions → 发布 → liq_est → 发布
```

两条车道经 `Board` 交换最近一份块。每一步单独兜底：哪一步失败，只少它自己那一块。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from chain.calc import ladder as ladder_calc
from chain.domain import SourceHealth
from chain.rules import ChainLadderRules
from chain.runtime.big_trades import BigTradeIngest
from chain.runtime.budget_log import BudgetLog
from chain.runtime.cex_part import CexPart
from chain.runtime.health import HealthBoard, HealthView
from chain.runtime.hl_part import HlPart
from chain.runtime.liq_part import LiqPart
from chain.runtime.metrics import HourlyMetrics
from chain.runtime.outbox import Outbox
from chain.runtime.panorama_part import PanoramaPart
from chain.runtime.parts import Board, Stamped, fresh
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.status import ChainStatus, write_status
from chain.runtime.tuning import S_MS, Tuning
from common.clock import Clock
from common.logging import get_logger
from contract import (
    CexPositionsBlock,
    FrozenModel,
    HlPositionsBlock,
    LadderBlock,
    LiqEstBlock,
    SentinelsBlock,
)

__all__ = ["Cadence", "Parts", "Service"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Cadence:
    """两条车道的周期，秒。"""

    fast_s: int
    slow_s: int


@dataclass(frozen=True, slots=True)
class Parts:
    """各块的部件。HL 停用或装不起来时 `hl` / `budget` 为 None；规则注册表有问题时 `sentinels`
    为 None。"""

    hl: HlPart | None
    cex: CexPart
    liq_est: LiqPart
    panorama: PanoramaPart
    ladder: ChainLadderRules
    sentinels: SentinelPart | None
    big: BigTradeIngest
    budget: BudgetLog | None
    metrics: HourlyMetrics


@dataclass(slots=True)
class Service:
    """见模块说明。`hl_enabled` 是配置里的开关（关掉时不发 `hl_positions`，也不为它报警）。"""

    parts: Parts
    health: HealthBoard
    outbox: Outbox
    board: Board
    cadence: Cadence
    tuning: Tuning
    clock: Clock
    hl_enabled: bool
    status_path: Path | None
    monotonic: Callable[[], float] = time.monotonic
    _published_ms: int | None = None

    # ------------------------------------------------------------ 快车道
    async def fast_round(self) -> bool:
        """跑一轮并发布；返回本轮的块是否全部发布成功。单步失败不抛异常。"""
        began_s, now_ms = self.monotonic(), self.clock.now_ms()
        if self.parts.budget is not None:
            await self.parts.budget.drain(now_ms)
        view = await self.health.collect()
        blocks: dict[str, FrozenModel] = {}
        self._keep(blocks, "hl_positions", await self.refresh_hl(now_ms, view.entries))
        self._keep(blocks, "panorama", await self._stage("panorama", self._panorama(now_ms)))
        self._keep(blocks, "chain_ladder", await self._stage("chain_ladder", self._ladder(now_ms)))
        self._keep(blocks, "chain_sentinels", await self._sentinels(now_ms, view))
        await self._stage("hourly_metrics", self._metrics(now_ms))
        sent = await self.outbox.send(
            blocks, generated_ms=now_ms, cadence_s=self.cadence.fast_s,
            timeout_s=self._publish_timeout_s(began_s, self.cadence.fast_s),
        )  # fmt: skip
        if sent and blocks:
            self._published_ms = self.clock.now_ms()
        await self._write_status(now_ms, view, tuple(blocks))
        _log.info(
            "round_done", now_ms=now_ms, blocks=list(blocks), published=sent,
            elapsed_ms=self._elapsed_ms(began_s),
        )  # fmt: skip
        return sent and bool(blocks)

    async def refresh_hl(
        self, now_ms: int, health: tuple[SourceHealth, ...]
    ) -> HlPositionsBlock | None:
        """算出本轮的 HL 块并放上公告板；停用或失败为 None。"""
        if self.parts.hl is None:
            return None
        block = await self._stage("hl_positions", self.parts.hl.build(now_ms, health))
        if block is not None:
            self.board.hl = Stamped(block, now_ms)
        return block

    async def _panorama(self, now_ms: int) -> FrozenModel:
        return await asyncio.to_thread(self.parts.panorama.build, now_ms)

    async def _ladder(self, now_ms: int) -> LadderBlock | None:
        hl, cex, liq_est = self._latest(now_ms)
        if hl is None and cex is None and liq_est is None:
            return None  # 三个来源都没有：发一张空图不如不发
        return await asyncio.to_thread(
            ladder_calc.build_chain_ladder,
            price=None if hl is None else hl.price, hl=hl, cex=cex, liq_est=liq_est,
            now_ms=now_ms, rules=self.parts.ladder,
        )  # fmt: skip

    async def _sentinels(self, now_ms: int, view: HealthView) -> SentinelsBlock | None:
        part, budget = self.parts.sentinels, self.parts.budget
        if part is None:
            return None
        hl, cex, liq_est = self._latest(now_ms)
        new_cells = self.parts.big.take_new()
        block = await self._stage(
            "chain_sentinels",
            part.round(
                RoundInputs(
                    now_ms=now_ms,
                    hl=hl,
                    cex=cex,
                    liq_est=liq_est,
                    new_big_trades=new_cells,
                    health=view.entries,
                    hl_enabled=self.hl_enabled,
                    market_ok=view.market_ok,
                    leaderboard_last_ok_ms=view.leaderboard_last_ok_ms,
                    hl_429_10m=0 if budget is None else budget.rate_limited(now_ms),
                )
            ),
        )
        if block is None:
            self.parts.big.give_back(new_cells)
        return block

    async def _metrics(self, now_ms: int) -> int:
        hl, cex, _ = self._latest(now_ms)
        return await asyncio.to_thread(
            self.parts.metrics.record, now_ms, hl, cex, hl_enabled=self.hl_enabled
        )

    # ------------------------------------------------------------ 慢车道
    async def slow_round(self) -> bool:
        """推进批次状态机与清算模型，各自算完就发布；返回两块是否都发布成功。"""
        now_ms = self.clock.now_ms()
        hl = fresh(self.board.hl, now_ms, self._max_age_ms(self.cadence.fast_s))
        bands = None if hl is None else hl.cost_bands
        cex = await self._stage(
            "cex_positions", asyncio.to_thread(self.parts.cex.build, now_ms, bands)
        )
        if cex is not None:
            self.board.cex = Stamped(cex, now_ms)
        cex_sent = await self._send_slow("cex_positions", cex)
        now_ms = self.clock.now_ms()  # 首次重建历史要一会儿
        liq_est = await self._stage("liq_est", asyncio.to_thread(self.parts.liq_est.build, now_ms))
        if liq_est is not None:
            self.board.liq_est = Stamped(liq_est, now_ms)
        return await self._send_slow("liq_est", liq_est) and cex_sent

    async def _send_slow(self, name: str, block: FrozenModel | None) -> bool:
        if block is None:
            return False
        return await self.outbox.send(
            {name: block}, generated_ms=self.clock.now_ms(), cadence_s=self.cadence.slow_s,
            timeout_s=self.cadence.fast_s * self.tuning.publish_budget_ratio,
        )  # fmt: skip

    # ------------------------------------------------------------ 内部
    async def _stage[T](self, name: str, job: Awaitable[T]) -> T | None:
        """跑一步并记耗时；失败记日志、返回 None，不影响其他步骤。"""
        began_s = self.monotonic()
        try:
            result = await job
        except Exception as exc:
            _log.exception(
                "stage_failed", stage=name, error=type(exc).__name__,
                elapsed_ms=self._elapsed_ms(began_s),
            )  # fmt: skip
            return None
        _log.info("stage_done", stage=name, elapsed_ms=self._elapsed_ms(began_s))
        return result

    def _latest(
        self, now_ms: int
    ) -> tuple[HlPositionsBlock | None, CexPositionsBlock | None, LiqEstBlock | None]:
        """三份最近的块；太久没更新的当作没有。"""
        fast, slow = self._max_age_ms(self.cadence.fast_s), self._max_age_ms(self.cadence.slow_s)
        return (
            fresh(self.board.hl, now_ms, fast),
            fresh(self.board.cex, now_ms, slow),
            fresh(self.board.liq_est, now_ms, slow),
        )

    def _max_age_ms(self, interval_s: int) -> int:
        return round(self.tuning.block_stale_cycles * interval_s * S_MS)

    def _elapsed_ms(self, began_s: float) -> int:
        return round((self.monotonic() - began_s) * S_MS)

    def _publish_timeout_s(self, began_s: float, interval_s: int) -> float:
        left_s = interval_s * self.tuning.publish_budget_ratio - (self.monotonic() - began_s)
        return max(self.tuning.publish_min_budget_s, left_s)

    @staticmethod
    def _keep(blocks: dict[str, FrozenModel], name: str, block: FrozenModel | None) -> None:
        if block is not None:
            blocks[name] = block

    async def _write_status(self, now_ms: int, view: HealthView, blocks: tuple[str, ...]) -> None:
        if self.status_path is None:
            return
        hl, budget = self.board.hl, self.parts.budget
        status = ChainStatus(
            cycle_ms=now_ms,
            collected_ms=view.collected_ms,
            published_ms=self._published_ms,
            blocks=blocks,
            coverage_pct=None if hl is None else hl.value.coverage.pct,
            hl_weight_1h=None if budget is None else budget.used_1h(),
        )
        await asyncio.to_thread(write_status, self.status_path, status)
