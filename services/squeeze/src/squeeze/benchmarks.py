"""同期基准：信号所在的那段时间里，BTC 与同所扫描范围的标的各涨跌了多少。

- BTC：信号所在交易所的 BTC 永续合约。
- 同所等权：触发那一轮评过分的全部合约（含信号自己）各自涨跌幅的简单平均，不按成交额加权。成员在
  触发时刻就定下来，之后的涨跌不影响谁算在内。
- 窗口两端都用留存的每轮价格：起点是触发那一轮（与触发价同一次请求），终点是离窗口末端最近的一轮，
  相差不超过 `END_TOLERANCE_MS`。
- 取不到就是 None，不写 0。等权收益的成员太少，或到终点只剩下不多的几个（下架、改名）时也不给：
  剩下的那些往往正是涨得好的。

回填时只用留存的价格，不为基准多发请求；停机或断网跨过窗口末端而缺的，之后由 `squeeze.autofill`
从历史 K 线补，或手动跑 `python -m squeeze.benchfill`。有这样的窗口时每轮合成一条
`benchmark_left_empty`。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from statistics import fmean
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from contract import Exchange
from squeeze.storage import NO_BENCHMARK, ArchiveRepo, Benchmark, RoundPrices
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


def can_benchfill(
    exchange: Exchange, found: Benchmark, start: RoundPrices | None, end: RoundPrices | None
) -> bool:
    """空着的基准里有没有一种是 `squeeze.benchfill` 可能补上的（纯函数）。

    触发那一轮没有留存（或没有名单）时，它用历史 K 线重建起点与名单；有留存就照用，只有终点价取自
    K 线。所以下面几种留空它也补不上，不算在内：

    - 触发时就没有 BTC 的价格，或触发时的成员本来就不够数；
    - 终点有留存，而成员剩得太少：不在的已下架或改名，它同样取不到。
    """
    if start is None or not start.scanned:
        return found.btc_ret_pct is None or found.peers_ret_pct is None
    # 假定终点价一个不缺：这时仍算不出来的，补算也算不出来。
    best = measure_benchmark(exchange, start.scanned, start.prices, start.prices)
    btc = found.btc_ret_pct is None and best.btc_ret_pct is not None
    peers = found.peers_ret_pct is None and best.peers_ret_pct is not None and end is None
    return btc or peers


def log_left_empty(ends_ms: Collection[int]) -> None:
    """一轮里基准空着、补得上的窗口合成一条记录；入参是这些窗口的终点，没有就不记。"""
    if not ends_ms:
        return
    _log.info(
        "benchmark_left_empty",
        count=len(ends_ms),
        first_end_ms=min(ends_ms),
        last_end_ms=max(ends_ms),
        hint="会自动补；设了 SQUEEZE_BENCHFILL_INTERVAL_S=0 就运行 make squeeze-benchfill",
    )


@dataclass(frozen=True, slots=True)
class _Reading:
    """一个窗口的基准，以及空着的部分事后补不补得上。"""

    found: Benchmark
    can_benchfill: bool


class SnapshotBenchmarks:
    """用留存的每轮价格算基准；同一轮触发的信号共用结果，每轮回填新建一个。"""

    def __init__(self, archive: ArchiveRepo, tolerance_ms: int = END_TOLERANCE_MS) -> None:
        self._archive = archive
        self._tolerance_ms = tolerance_ms
        self._memo: dict[tuple[Exchange, int, int], _Reading] = {}

    def of(self, exchange: Exchange, triggered_ms: int, window_h: int) -> Benchmark:
        """一个窗口的同期基准；没有留存或留存损坏时为空，不影响归因本身。"""
        return self._reading(exchange, triggered_ms, window_h).found

    def can_benchfill(self, exchange: Exchange, triggered_ms: int, window_h: int) -> bool:
        """这个窗口的基准是否有空着、但 `squeeze.benchfill` 可能补上的。"""
        return self._reading(exchange, triggered_ms, window_h).can_benchfill

    def _reading(self, exchange: Exchange, triggered_ms: int, window_h: int) -> _Reading:
        key = (exchange, triggered_ms, window_h)
        if key not in self._memo:
            self._memo[key] = self._load(*key)
        return self._memo[key]

    def _kept(self, exchange: Exchange, at_ms: int, tolerance_ms: int) -> RoundPrices | None:
        """留存的一轮；内容损坏的当作没有，与 `squeeze.benchfill` 一致。"""
        try:
            return self._archive.prices_near(exchange, at_ms, tolerance_ms)
        except ValueError as exc:
            _log.error(
                "benchmark_snapshot_broken", exchange=exchange, near_ms=at_ms, error=str(exc)
            )
            return None

    def _load(self, exchange: Exchange, triggered_ms: int, window_h: int) -> _Reading:
        _, end_ms = window_bounds(triggered_ms, window_h)
        log = _log.bind(exchange=exchange, triggered_ms=triggered_ms, window_h=window_h)
        start = self._kept(exchange, triggered_ms, 0)
        end = self._kept(exchange, end_ms, self._tolerance_ms)
        if start is None or end is None:
            fillable = can_benchfill(exchange, NO_BENCHMARK, start, end)
            log.info(
                "benchmark_snapshot_missing",
                has_start=start is not None,
                has_end=end is not None,
                can_benchfill=fillable,
                decision="leave_empty",
            )
            return _Reading(NO_BENCHMARK, fillable)
        found = measure_benchmark(exchange, start.scanned, start.prices, end.prices)
        fillable = can_benchfill(exchange, found, start, end)
        log.info(
            "benchmark_measured",
            btc_ret_pct=found.btc_ret_pct,
            peers_ret_pct=found.peers_ret_pct,
            peers_n=found.peers_n,
            members=len(start.scanned),
            end_off_s=(end.at_ms - end_ms) // 1000,
            can_benchfill=fillable,
        )
        return _Reading(found, fillable)
