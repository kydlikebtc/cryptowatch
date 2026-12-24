"""同期基准：信号所在的那段时间里，BTC 与同所扫描范围的标的各涨跌了多少。

- BTC：信号所在交易所的 BTC 永续合约。
- 同所等权：触发那一轮评过分的全部合约（含信号自己）各自涨跌幅的简单平均，不按成交额加权。成员在
  触发时刻就定下来，之后的涨跌不影响谁算在内。
- 窗口两端都用留存的每轮价格：起点是触发那一轮（与触发价同一次请求），终点是离窗口末端最近的一轮，
  相差不超过 `END_TOLERANCE_MS`。
- 取不到就是 None，不写 0。等权收益的成员太少，或到终点只剩下不多的几个（下架、改名）时也不给：
  剩下的那些往往正是涨得好的。

常驻服务只用留存的价格，不为基准多发请求；停机跨过窗口末端而缺的，用 `python -m squeeze.benchfill`
从历史 K 线补。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from statistics import fmean
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from contract import Exchange
from squeeze.storage import NO_BENCHMARK, ArchiveRepo, Benchmark
from squeeze.windows import MIN_MS, window_bounds

_log = get_logger(__name__)

BTC_INST_IDS: Final[Mapping[Exchange, str]] = MappingProxyType(
    {"binance": "BTCUSDT", "okx": "BTC-USDT-SWAP"}
)
END_TOLERANCE_MS: Final = 15 * MIN_MS
"""终点快照离窗口末端最远多久；大于扫描周期，正常运行时总能取到。"""
MIN_PEERS: Final = 10
"""等权收益至少要有这么多个合约。"""
MIN_PEER_COVERAGE: Final = 0.8
"""触发时的成员到终点至少还剩这个比例有价格。"""
_PCT_DIGITS: Final = 4  # 与归因结果的精度一致


def _ret_pct(start: float | None, end: float | None) -> float | None:
    if start is None or end is None or start <= 0 or end <= 0:
        return None
    return (end / start - 1) * 100


def measure_benchmark(
    exchange: Exchange,
    members: Collection[str],
    start: Mapping[str, float],
    end: Mapping[str, float],
) -> Benchmark:
    """由窗口两端的价格算出两种基准（纯函数）。

    Args:
        exchange: 信号所在的交易所。
        members: 等权收益的成员。
        start: 触发时刻的价格。
        end: 窗口末端的价格。
    """
    btc_id = BTC_INST_IDS[exchange]
    btc = _ret_pct(start.get(btc_id), end.get(btc_id))
    rets = [r for m in members if (r := _ret_pct(start.get(m), end.get(m))) is not None]
    enough = len(rets) >= MIN_PEERS and len(rets) >= MIN_PEER_COVERAGE * len(members)
    return Benchmark(
        btc_ret_pct=None if btc is None else round(btc, _PCT_DIGITS),
        peers_ret_pct=round(fmean(rets), _PCT_DIGITS) if enough else None,
        peers_n=len(rets) if enough else None,
    )


class SnapshotBenchmarks:
    """用留存的每轮价格算基准；同一轮触发的信号共用结果，每轮回填新建一个。"""

    def __init__(self, archive: ArchiveRepo, tolerance_ms: int = END_TOLERANCE_MS) -> None:
        self._archive = archive
        self._tolerance_ms = tolerance_ms
        self._memo: dict[tuple[Exchange, int, int], Benchmark] = {}

    def of(self, exchange: Exchange, triggered_ms: int, window_h: int) -> Benchmark:
        """一个窗口的同期基准；没有留存或留存损坏时为空，不影响归因本身。"""
        key = (exchange, triggered_ms, window_h)
        if key not in self._memo:
            self._memo[key] = self._load(*key)
        return self._memo[key]

    def _load(self, exchange: Exchange, triggered_ms: int, window_h: int) -> Benchmark:
        _, end_ms = window_bounds(triggered_ms, window_h)
        log = _log.bind(exchange=exchange, triggered_ms=triggered_ms, window_h=window_h)
        try:
            start = self._archive.prices_near(exchange, triggered_ms, 0)
            end = self._archive.prices_near(exchange, end_ms, self._tolerance_ms)
        except ValueError as exc:
            log.error("benchmark_snapshot_broken", error=str(exc))
            return NO_BENCHMARK
        if start is None or end is None:
            log.info(
                "benchmark_snapshot_missing",
                has_start=start is not None,
                has_end=end is not None,
                decision="leave_empty",
            )
            return NO_BENCHMARK
        found = measure_benchmark(exchange, start.scanned, start.prices, end.prices)
        log.info(
            "benchmark_measured",
            btc_ret_pct=found.btc_ret_pct,
            peers_ret_pct=found.peers_ret_pct,
            peers_n=found.peers_n,
            members=len(start.scanned),
            end_off_s=(end.at_ms - end_ms) // 1000,
        )
        return found
