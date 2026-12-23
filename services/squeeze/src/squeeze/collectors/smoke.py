"""冒烟脚本（不进 CI）：真实拉一次全市场与若干标的的深扫，输出结构化摘要。

    uv run python -m squeeze.collectors.smoke

只访问币安与 OKX 的公开只读行情；需要代理时设置 `SQUEEZE_HTTP_PROXY`。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Final, Protocol

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from squeeze.collectors import CollectorSettings, build_binance_collector, build_okx_collector
from squeeze.collectors.deep import describe
from squeeze.domain import DeepRow, ExchangeCollector, MarketRow

__all__ = ["SmokeTarget", "main", "run_smoke"]

_log = get_logger(__name__)
_DEEP_N: Final = 3
_M15_MS: Final = 900_000
_KLINE_15M_BARS: Final = 8
_USD_M: Final = 1e6


class SmokeTarget(ExchangeCollector, Protocol):
    """冒烟脚本需要的采集器能力：协议方法之外还要能取错误摘要与关闭。"""

    def pop_errors(self) -> tuple[str, ...]: ...

    async def aclose(self) -> None: ...


def _deep_summary(row: DeepRow) -> dict[str, Any]:
    return {
        "inst_id": row.inst_id,
        "oi_m": None if row.oi_usd is None else round(row.oi_usd / _USD_M, 2),
        "oi_hist_points": len(row.oi_hist),
        "fr_int_h": row.fr_int_h,
        "top_ls": row.top_ls,
        "glb_ls": row.glb_ls,
        "taker_bs": None if row.taker_bs is None else round(row.taker_bs, 4),
        "klines_1d": len(row.klines_1d),
        "klines_4h": len(row.klines_4h),
    }


def _universe_summary(rows: Sequence[MarketRow], spot: frozenset[str]) -> dict[str, Any]:
    return {
        "universe": len(rows),
        "spot_bases": len(spot),
        "no_spot": sum(1 for r in rows if r.sym not in spot),
        "with_funding": sum(1 for r in rows if r.funding_pct is not None),
        "with_basis_inputs": sum(1 for r in rows if r.mark_price and r.index_price),
        "negative_funding": sum(1 for r in rows if r.funding_pct is not None and r.funding_pct < 0),
    }


async def run_smoke(
    collector: SmokeTarget, *, deep_n: int = _DEEP_N, clock: Clock | None = None
) -> dict[str, Any]:
    """对一个采集器跑一遍全流程，返回摘要；任何异常都收进摘要而不抛出。"""
    clock = clock if clock is not None else SystemClock()
    summary: dict[str, Any] = {"exchange": collector.name, "ok": False}
    try:
        universe = await collector.fetch_universe()
        spot = await collector.fetch_spot_bases()
        top = sorted(universe, key=lambda r: r.vol_24h_usd, reverse=True)[:deep_n]
        deep = await collector.fetch_deep([r.inst_id for r in top])
        by_id = {row.inst_id: row for row in deep}
        last_closed = (clock.now_ms() // _M15_MS) * _M15_MS
        klines = (
            await collector.fetch_klines_15m(
                top[0].inst_id, last_closed - _KLINE_15M_BARS * _M15_MS, last_closed
            )
            if top
            else []
        )
        summary = {
            **summary,
            **_universe_summary(universe, spot),
            "ok": True,
            "top": [
                f"{r.inst_id} ${r.vol_24h_usd / _USD_M:.0f}M {r.chg_24h_pct:+.2f}%" for r in top
            ],
            "deep": [_deep_summary(by_id[r.inst_id]) for r in top if r.inst_id in by_id],
            "klines_15m": len(klines),
        }
    except Exception as exc:  # 冒烟脚本：把失败原因写进摘要，继续跑下一个交易所。
        _log.exception("smoke_failed", exchange=collector.name)
        summary = {**summary, "error": describe(exc)}
    return {**summary, "health": asdict(collector.health()), "errors": list(collector.pop_errors())}


async def _main_async() -> int:
    settings = CollectorSettings()
    targets: tuple[SmokeTarget, ...] = (
        build_binance_collector(settings),
        build_okx_collector(settings),
    )
    try:
        summaries = await asyncio.gather(*(run_smoke(target) for target in targets))
    finally:
        await asyncio.gather(*(target.aclose() for target in targets))
    for summary in summaries:
        _log.info("smoke_summary", **summary)
    return 0 if all(summary["ok"] for summary in summaries) else 1


def main() -> int:
    configure("squeeze-smoke", stream=sys.stdout)
    return asyncio.run(_main_async())


if __name__ == "__main__":
    sys.exit(main())
