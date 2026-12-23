"""单独跑 HL 冒烟检查（不进 CI）：`python -m chain.collectors.hl`。

    RELAY_INGEST_SECRET=<任意非占位值> uv run python -m chain.collectors.hl

只访问公开只读接口，约 43 权重；需要代理时设置 `CHAIN_HTTP_PROXY`。配置沿用 `load_settings()`，
所以和服务一样要求 `RELAY_INGEST_SECRET` 存在（这里不使用它）。发版前与告警后各跑一次。
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections import Counter
from typing import Final

from chain.collectors.hl import smoke
from chain.config import ConfigError, load_settings
from chain.domain import BUDGET_CATEGORIES, BudgetUsage
from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from netkit import TokenBucket

__all__ = ["SmallBudget", "main"]

_log = get_logger(__name__)
_BURST: Final = 60.0
_RATE_PER_S: Final = 1.0
_EXIT_CONFIG: Final = 2


class SmallBudget:
    """只给这个命令用的小额度预算：和正在运行的服务共用出口 IP 时，不挤占它的余量。

    服务里用的是 `chain.universe.WeightBudget`；采集器不依赖它，所以这里单独有一个最小实现。
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._bucket = TokenBucket(_RATE_PER_S, _BURST)
        self._spent: Counter[str] = Counter()
        self._n_429 = 0

    async def acquire(self, cost: int, category: str) -> None:
        """见 `HlBudget.acquire`。"""
        if not 1 <= cost <= _BURST or category not in BUDGET_CATEGORIES:
            raise ValueError(f"预算参数非法: cost={cost}, category={category}")
        await self._bucket.acquire(cost)
        self._spent[category] += cost

    def note_rate_limited(self) -> None:
        """只计数：命令总共就几个请求，不需要全体暂停。"""
        self._n_429 += 1
        _log.warning("hl_smoke_rate_limited", n_429=self._n_429)

    def usage(self) -> BudgetUsage:
        """命令启动以来的全部花费。"""
        return BudgetUsage(
            ts_ms=self._clock.now_ms(),
            used_60s=self._spent.total(),
            by_category=dict(self._spent),
            rate_per_s=_RATE_PER_S,
            capacity=_BURST,
            paused_until_ms=None,
            half_speed_until_ms=None,
            n_429_24h=self._n_429,
        )


def main() -> int:
    """全部通过返回 0，有失败返回 1，配置有误返回 2。"""
    configure("chain-hl-smoke", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_settings()
    except ConfigError:
        return _EXIT_CONFIG
    clock = SystemClock()
    budget = SmallBudget(clock)
    results = asyncio.run(smoke(settings, budget, clock))
    failed = [result.name for result in results if not result.ok]
    _log.info(
        "hl_smoke_summary",
        ok=not failed,
        checks=len(results),
        failed=failed,
        weight=budget.usage().used_60s,
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
