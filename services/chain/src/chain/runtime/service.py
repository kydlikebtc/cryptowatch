"""一轮的编排：快车道（每 60 秒）、慢车道（每 5 分钟，由取数循环触发）、事后表现（每 15 分钟）。

```
快：权重记账 → 健康汇总 → hl_positions → panorama → chain_ladder → chain_sentinels
    → 小时读数 → 并发发布 → 状态文件
慢：cex_positions → 发布 → liq_est → 发布
事后表现：chain_sentinel_stats → 发布
```

快、慢两条车道经 `Board` 交换最近一份块；事后表现只读写库，单独一条车道，首次回填再久也不拖住
别的块。每一步单独兜底：哪一步失败，只少它自己那一块。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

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
from chain.runtime.outcomes_part import OutcomesPart
from chain.runtime.panorama_part import PanoramaPart
from chain.runtime.parts import Board, Stamped, fresh
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.status import ChainStatus, write_status
from chain.runtime.tuning import S_MS, Tuning
from common.clock import Clock
from common.logging import get_logger
from contract import (
    BLOCK_SPECS,
    CexPositionsBlock,
    FrozenModel,
    HlPositionsBlock,
    LadderBlock,
    LiqEstBlock,
    SentinelsBlock,
)
from publish import Vitals

__all__ = ["Cadence", "Parts", "Service"]

_log = get_logger(__name__)
_STATS: Final = "chain_sentinel_stats"


@dataclass(frozen=True, slots=True)
class Cadence:
    """各车道的周期，秒。`stats_s` 是契约定的，不随环境变量走。"""

    fast_s: int
    slow_s: int
    stats_s: int = BLOCK_SPECS[_STATS].default_cadence_s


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
    outcomes: OutcomesPart


@dataclass(slots=True)
class Service:
    """见模块说明。`hl_enabled` 是配置里的开关（关掉时不发 `hl_positions`，也不为它报警）。

    `vitals` 取写进状态文件的内存与发布次数；`mark` 每做完一步调用一次，看门狗报告卡死时用它
    说明卡在哪一步之后。两个都由 `serve` 接上，缺省什么也不做。
    """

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
    vitals: Callable[[], Vitals] = Vitals
    mark: Callable[[str], None] = lambda _stage: None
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
        self.mark("publish")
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
        hl, _, _ = self._latest(now_ms)
        mark = None if hl is None else hl.price
        return await asyncio.to_thread(self.parts.panorama.build, now_ms, mark)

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
        return await self._stage(
            "chain_sentinels",
            part.round(
                RoundInputs(
                    now_ms=now_ms,
                    hl=hl,
                    cex=cex,
                    liq_est=liq_est,
                    health=view.entries,
                    hl_enabled=self.hl_enabled,
                    market_ok=view.market_ok,
                    leaderboard_last_ok_ms=view.leaderboard_last_ok_ms,
                    hl_429_10m=0 if budget is None else budget.rate_limited(now_ms),
                )
            ),
        )

    async def _metrics(self, now_ms: int) -> int:
        hl, cex, _ = self._latest(now_ms)
        return await asyncio.to_thread(
            self.parts.metrics.record, now_ms, hl, cex,
            cursors=self.board.cex_cursors, hl_enabled=self.hl_enabled,
        )  # fmt: skip

    # ------------------------------------------------------------ 慢车道
    async def slow_round(self) -> bool:
        """推进批次状态机与清算模型，各自算完就发布；返回两块是否都发布成功。"""
        began_s, now_ms = self.monotonic(), self.clock.now_ms()
        hl = fresh(self.board.hl, now_ms, self._max_age_ms(self.cadence.fast_s))
        bands = None if hl is None else hl.cost_bands
        cex = await self._stage(
            "cex_positions", asyncio.to_thread(self.parts.cex.build, now_ms, bands)
        )
        if cex is not None:
            self.board.cex = Stamped(cex, now_ms)
            self.board.cex_cursors = self.parts.cex.cursors
        cex_sent = await self._send_one("cex_positions", cex, self.cadence.slow_s, now_ms, began_s)
        began_s, now_ms = self.monotonic(), self.clock.now_ms()  # 首次重建历史要一会儿
        liq_est = await self._stage("liq_est", asyncio.to_thread(self.parts.liq_est.build, now_ms))
        if liq_est is not None:
            self.board.liq_est = Stamped(liq_est, now_ms)
        sent = await self._send_one("liq_est", liq_est, self.cadence.slow_s, now_ms, began_s)
        return sent and cex_sent

    # ------------------------------------------------------------ 事后表现
    async def stats_round(self) -> bool:
        """登记哨兵事件、到期回填、出成绩单；返回是否发布成功。不碰公告板。"""
        began_s, now_ms = self.monotonic(), self.clock.now_ms()
        block = await self._stage(_STATS, asyncio.to_thread(self.parts.outcomes.build, now_ms))
        return await self._send_one(_STATS, block, self.cadence.stats_s, now_ms, began_s)

    async def _send_one(
        self, name: str, block: FrozenModel | None, cadence_s: int, started_ms: int, began_s: float
    ) -> bool:
        """单独发一块；没算出来就不发，算作失败。`started_ms`、`began_s` 是这一块开始算的时刻。"""
        if block is None:
            return False
        return await self.outbox.send(
            {name: block}, generated_ms=self._generated_ms(name, started_ms, began_s),
            cadence_s=cadence_s, timeout_s=self.cadence.fast_s * self.tuning.publish_budget_ratio,
        )  # fmt: skip

    def _generated_ms(self, name: str, started_ms: int, began_s: float) -> int:
        """信封上的时刻：平时是发布这一刻；算到一半被冻住过就填开始算的时刻。

        主机休眠会把一轮冻在半路，醒来接着算、接着发：内容是按开始那一刻取的，标成现在就等于把
        一小时前的数说成刚算的。同一条车道各轮前后相接，上一轮标的时刻不会晚于这一轮的开始，所以
        不会倒退（倒退了中继也照收，只记一条警告）。快车道的块本来就标开始的时刻，用不着这一步。
        """
        now_ms, limit_s = self.clock.now_ms(), self.tuning.publish_late_s
        if now_ms - started_ms <= limit_s * S_MS:
            return now_ms
        _log.warning(
            "block_published_late", block=name, started_ms=started_ms, now_ms=now_ms,
            gap_s=round((now_ms - started_ms) / S_MS, 1),
            awake_s=round(self.monotonic() - began_s, 1),  # 远小于 gap_s 是睡着了，接近则是真的慢
            limit_s=limit_s,
        )  # fmt: skip
        return started_ms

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
        self.mark(name)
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
            **asdict(self.vitals()),
        )
        await asyncio.to_thread(write_status, self.status_path, status)
