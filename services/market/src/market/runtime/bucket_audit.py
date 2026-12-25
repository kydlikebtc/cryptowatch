"""残缺桶核对：拿同一分钟的 1m K 线，找出标着完整、其实漏了成交的成交流桶，改标不完整。

连接断得不声不响时（主机休眠最典型），断开前最后一分钟会缺一截，却可能已经按完整写进库里：
买卖量少一大半，净量连方向都可能不对。成交流自己看不出漏了多少，交易所的 K 线可以。改标之后，
读端照旧只认完整的桶，这一分钟就按「没有买卖量」处理；Coinbase 的随后由成交回补重新补齐。

只查「比 K 线少」的。多出来的不是漏，而是交易所自己那根 K 线偏小（Coinbase 有个别这样的分钟，
重取也不变）：改标了也补不出别的数，回补还会因为对不上 K 线一直拒收。整段由逐笔回补写入的分钟
同理不查：成交编号连续，已经是全的。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from market.domain import MarketKind, Venue
from market.domain_p6 import ShortBucket
from market.ports_p6 import BucketAuditStore
from market.runtime.tuning import DAY_MS

__all__ = ["MIN_BASE", "MIN_SHARE", "SETTLE_MIN", "audit_buckets"]

_log = get_logger(__name__)

MIN_SHARE: Final = 0.01
MIN_BASE: Final = 0.01
"""比 K 线少的超过 `max(MIN_SHARE × K 线量, MIN_BASE)` 才算漏，单位是币。

两边同源，正常的分钟几乎逐位相等：约 1.9 万个实盘分钟里，没断过线的最多只差 0.28%（0.0023 BTC），
断线前那一分钟漏掉的则从 1.5% 到 95% 都有。所以下限只需盖住清淡分钟的零头，定高了反而会放过
漏得少的。
"""
SETTLE_MIN: Final = 5
"""最近这么多分钟不查：成交流可能还要修订，K 线也可能没写全。与成交回补的 `settle_min` 一致。"""
_SLICE_MS: Final = DAY_MS
"""一次查一天：读写库共用一把锁，一口气查几十天会占住它太久，实时成交流的落库要跟着等。"""
_LISTED_MAX: Final = 50


def audit_buckets(
    store: BucketAuditStore,
    venue: Venue,
    market: MarketKind,
    symbol: str,
    start_ms: int,
    end_ms: int,
) -> tuple[ShortBucket, ...]:
    """核对一条序列的 `[start_ms, end_ms)`，返回这次改标了哪些。可以重复执行。

    Raises:
        StorageError: 读写库失败。
    """
    found = tuple(
        item
        for lo in range(start_ms, end_ms, _SLICE_MS)
        for item in store.distrust_short_buckets(
            venue, market, symbol, lo, min(lo + _SLICE_MS, end_ms),
            min_share=MIN_SHARE, min_base=MIN_BASE,
        )
    )  # fmt: skip
    if found:
        _log.warning(
            "short_buckets_found", venue=venue, market=market, minutes=len(found),
            short_base=round(sum(item.short_base for item in found), 6),
            open_ms=[item.open_ms for item in found[:_LISTED_MAX]],
            reason="标着完整，但比同一分钟的 1m K 线少，已改标不完整",
        )  # fmt: skip
    return found
