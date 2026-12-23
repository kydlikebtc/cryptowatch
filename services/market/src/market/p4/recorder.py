"""期权派生量记录（规格 2.3）：每个期权周期把块里的原值换回基础单位，写成 `opt.*` 五条序列。

这些量没有任何历史、也补不回来，所以它是 P4 里第一个上线的东西，不依赖因子库与评分。

时刻用**期权链自己的时刻**而不是本轮时刻：采集失败的那一轮会用旧链重算 `options` 块，
按本轮时刻记就会把同一份旧数据当成新的一点。链没变就不写，缺口留在序列里。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from contract import MarketBlock, OptionsBlock
from market.p4.api import CycleCtx
from market.p4.store_metrics import MetricsRepo
from market.ports import Store
from quant.series import Point

__all__ = ["OPTION_METRICS", "Recorder", "option_points"]

_log = get_logger(__name__)

OPTION_METRICS: Final = (
    "opt.gex_usd", "opt.gamma_flip", "opt.skew_25d_7d", "opt.pc_ratio_oi", "opt.maxpain_pull",
)  # fmt: skip
_USD_PER_M: Final = 1e6


def option_points(
    options: OptionsBlock, market: MarketBlock | None, ts_ms: int
) -> dict[str, tuple[Point, ...]]:
    """从本轮的块取五条序列在 `ts_ms` 的取值；块里为 null 的那一条不写。

    Args:
        ts_ms: 期权链的时刻，同时作为可得时刻。
    """
    pull = None if market is None else market.maxpain_pull
    values: dict[str, float | None] = {
        "opt.gex_usd": None if options.gex_total_m is None else options.gex_total_m * _USD_PER_M,
        "opt.gamma_flip": options.gamma_flip,
        "opt.skew_25d_7d": options.skew_25d_7d,
        "opt.pc_ratio_oi": options.pc_ratio_oi,
        "opt.maxpain_pull": None if pull is None else pull.pull,
    }
    return {
        metric: (Point(ts_ms, ts_ms, value, None),)
        for metric, value in values.items()
        if value is not None
    }


class Recorder:
    """把 `opt.*` 记进 `p4_metric_points`。只在计算线程里用。"""

    def __init__(self, store: Store, points: MetricsRepo, symbol: str, *, gap_ms: int) -> None:
        """
        Args:
            gap_ms: 距上一个点超过它就告警一次（每个缺口只告警一次）。
        """
        self._store = store
        self._points = points
        self._symbol = symbol
        self._gap_ms = gap_ms
        self._last_ms: int | None = None
        self._primed = False
        self._gap_reported = False

    def run(self, ctx: CycleCtx) -> int:
        """本轮算过期权就记一次，返回写入的点数。"""
        if not self._primed:
            stored = [self._points.latest_ts(metric) for metric in OPTION_METRICS]
            self._last_ms = max((ts for ts in stored if ts is not None), default=None)
            self._primed = True
        written = self._record(ctx)
        if written == 0:
            self._check_gap(ctx.now_ms)
        return written

    def _record(self, ctx: CycleCtx) -> int:
        options, market = ctx.blocks.get("options"), ctx.blocks.get("market")
        if not isinstance(options, OptionsBlock):
            return 0  # 没到期权周期，或这一轮没算出来
        chain = self._store.latest_option_chain(self._symbol)
        if chain is None:
            _log.warning("options_recorded_nothing", reason="no_chain", now_ms=ctx.now_ms)
            return 0
        if self._last_ms is not None and chain.ts_ms <= self._last_ms:
            _log.info("options_recorded_nothing", reason="chain_not_newer", now_ms=ctx.now_ms,
                      chain_ms=chain.ts_ms, last_ms=self._last_ms)  # fmt: skip
            return 0
        points = option_points(
            options, market if isinstance(market, MarketBlock) else None, chain.ts_ms
        )
        written = self._points.insert_points(points)
        self._last_ms, self._gap_reported = chain.ts_ms, False
        missing = [metric for metric in OPTION_METRICS if metric not in points]
        _log.info("options_recorded", ts_ms=chain.ts_ms, written=written, missing=missing)
        return written

    def _check_gap(self, now_ms: int) -> None:
        if self._gap_reported or self._last_ms is None or now_ms - self._last_ms <= self._gap_ms:
            return
        self._gap_reported = True
        _log.warning("options_record_gap", last_ms=self._last_ms, now_ms=now_ms,
                     gap_s=(now_ms - self._last_ms) // 1000)  # fmt: skip
