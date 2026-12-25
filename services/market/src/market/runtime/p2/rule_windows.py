"""哨兵规则要往回看多久：由规则文件里的参数算出取数窗口。线上与历史回放共用，两边看到的才是
同一段。"""

from __future__ import annotations

from typing import Final

from market.domain_p2 import ExpiryStat, LiqBucket
from market.ports import Store
from market.runtime.p2.frames import DAY_MS, MINUTE_MS
from market.runtime.p2.sliding import SlidingWindow
from market.runtime.tuning import HOUR_MS
from market.sentinel.types import EngineCfg

__all__ = ["LIQ_RULE", "MAXPAIN_RULE", "expiry_reference", "liq_start_ms", "liq_window"]

LIQ_RULE: Final = "liq_burst"
MAXPAIN_RULE: Final = "maxpain_shift"
_BASE_PREFIX: Final = "base_"
_DAYS_SUFFIX: Final = "_days"


def liq_start_ms(cfg: EngineCfg, now_ms: int) -> int | None:
    """强平桶从哪一刻取起：当前窗口之前还要有完整的最长基线（`base_*_days` 里最大的）。

    没有这条规则、或它没有基线参数时返回 None（不取）。
    """
    rule = cfg.rules.get(LIQ_RULE)
    params = {} if rule is None else rule.params
    days = [
        value
        for name, value in params.items()
        if name.startswith(_BASE_PREFIX) and name.endswith(_DAYS_SUFFIX)
    ]
    if not days:
        return None
    window_ms = round(params.get("window_min", 0.0) * MINUTE_MS)
    return now_ms // MINUTE_MS * MINUTE_MS - window_ms - round(max(days) * DAY_MS)


def liq_window(store: Store, symbol: str, *, settled: bool = False) -> SlidingWindow[LiqBucket]:
    """强平桶的滑动窗口；`settled=True` 表示库里的桶都不会再变（历史回放），不必重读。"""

    def fetch(start_ms: int, end_ms: int) -> tuple[LiqBucket, ...]:
        return store.liq_buckets(symbol, start_ms, end_ms)

    def open_ms(bucket: LiqBucket) -> int:
        return bucket.open_ms

    if settled:
        return SlidingWindow("liq", fetch, open_ms, tail_ms=0, full_every_ms=None)
    return SlidingWindow("liq", fetch, open_ms)


def expiry_reference(
    store: Store, symbol: str, cfg: EngineCfg, now_ms: int
) -> tuple[ExpiryStat, ...]:
    """`lookback_h` 小时前（容差内最近）那次期权计算的各交割日痛点与持仓；没有为空。

    Raises:
        StorageError: 读库失败。
    """
    rule = cfg.rules.get(MAXPAIN_RULE)
    if rule is None or not {"lookback_h", "tolerance_min"} <= set(rule.params):
        return ()
    target_ms = now_ms - round(rule.params["lookback_h"] * HOUR_MS)
    slack_ms = round(rule.params["tolerance_min"] * MINUTE_MS)
    end_ms = min(target_ms + slack_ms, now_ms) + 1
    rows = store.expiry_stats(symbol, target_ms - slack_ms, end_ms)
    if not rows:
        return ()
    nearest = min({row.ts_ms for row in rows}, key=lambda ts: (abs(ts - target_ms), ts))
    return tuple(row for row in rows if row.ts_ms == nearest)
