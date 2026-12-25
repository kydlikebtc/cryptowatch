"""4 小时前的真实价格：取自留存的每轮价格，不多发请求。

每轮的开始时刻不会正好差 4 小时，取最近的一轮，相差不超过 `PAST_TOLERANCE_MS`。取不到
（刚装上、停机、那一所当时没扫成、合约那时还没上市）就不给，由 `squeeze.metrics.chg_4h_pct`
退回按 4 小时 K 线估算。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final

from sqlalchemy.exc import SQLAlchemyError

from common.logging import get_logger
from contract import Exchange
from squeeze.storage import ArchiveRepo
from squeeze.windows import HOUR_MS, MIN_MS

_log = get_logger(__name__)
_BACK_MS: Final = 4 * HOUR_MS
PAST_TOLERANCE_MS: Final = 15 * MIN_MS
"""参考价最多偏离「4 小时前」多久。

用 1 分钟价试算（2026-12-24 的 52 轮、80 个上榜合约）：参考时刻偏 15 分钟，涨跌幅的中位误差约
0.45 个百分点；偏到 30 分钟约 0.63，与按 K 线估算的 0.66 相当，再宽就没有意义了。
每 10 分钟一轮，连着漏掉两轮也还取得到。网页「4h」列的提示写了这个数，改时要一起改。
"""


def load_past_prices(
    archive: ArchiveRepo, exchanges: Iterable[Exchange], now_ms: int
) -> dict[Exchange, Mapping[str, float]]:
    """各所 4 小时前那一轮的全市场价格（合约标识 → 价格）；取不到的交易所不在结果里。

    读不出来只记日志：这一列只供查看，不能因此丢掉整轮扫描。
    """
    found: dict[Exchange, Mapping[str, float]] = {}
    target_ms = now_ms - _BACK_MS
    for exchange in exchanges:
        log = _log.bind(exchange=exchange, target_ms=target_ms)
        try:
            kept = archive.prices_near(exchange, target_ms, PAST_TOLERANCE_MS)
        except (SQLAlchemyError, ValueError):
            log.exception("past_prices_unreadable", decision="estimate_from_klines")
            continue
        if kept is None:
            log.info("past_prices_missing", decision="estimate_from_klines")
            continue
        log.info(
            "past_prices_loaded",
            off_s=(kept.at_ms - target_ms) // 1000,
            contracts=len(kept.prices),
        )
        found[exchange] = kept.prices
    return found
