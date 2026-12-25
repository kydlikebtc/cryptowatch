"""`panorama` 块：7 天窗口的分钟数据用尾部缓存读，再交给计算器（规格第 8 节 / 9.4）。

全部同步，在线程里跑。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from chain.calc.panorama import PanoramaInputs, build_panorama_block
from chain.domain import BigTradeCell, CexVenue, LiqMinute, MktBar1m, OiPoint
from chain.errors import MarketDbError
from chain.ports import ChainStore, MarketReader
from chain.rules import PanoramaRules
from chain.runtime.hl_entries import MinuteTrades, by_minute, compact_entries
from chain.runtime.hl_footprint import compact_trades
from chain.runtime.market_view import market_ready, oi_window, read_bars
from chain.runtime.tailcache import TailCache
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, STEP5_MS, Tuning, floor_to
from common.logging import get_logger
from contract import PanoramaBlock

__all__ = ["PanoramaPart", "series_keys", "window_ms"]

_log = get_logger(__name__)
_TRADES_CHUNK_MS = 2 * HOUR_MS


def window_ms(rules: PanoramaRules) -> int:
    """输入窗口：最长的视图，加上它自己的一列（列边界对齐）与一个 5 分钟桶。"""
    longest = max(view.col_min * (view.cols + 1) for view in rules.views)
    return longest * MINUTE_MS + STEP5_MS


def series_keys(rules: PanoramaRules, venues: tuple[CexVenue, ...]) -> tuple[str, ...]:
    """要读的 1 分钟条序列：主序列、净量序列，加各启用场所的永续（分摊 1 小时 ΔOI 用）。"""
    keys = [rules.primary.key, *(ref.key for ref in rules.net_series)]
    return tuple(dict.fromkeys((*keys, *(f"{venue}.perp" for venue in venues))))


@dataclass(slots=True)
class PanoramaPart:
    """全景图的输入缓存与组装。`hl_enabled` 为 False 时 `hl` 层与 `hl_entry` 为 null。"""

    symbol: str
    venues: tuple[CexVenue, ...]
    store: ChainStore
    market: MarketReader
    rules: PanoramaRules
    tuning: Tuning
    hl_enabled: bool
    _bars: dict[str, TailCache[MktBar1m]] = field(init=False)
    _liqs: TailCache[LiqMinute] = field(init=False)
    _cells: TailCache[BigTradeCell] = field(init=False)
    _trades: TailCache[MinuteTrades] = field(init=False)
    _oi: dict[CexVenue, TailCache[OiPoint]] = field(init=False)
    _big_since_ms: int | None = None

    def __post_init__(self) -> None:
        tail = self.tuning.cache_tail_min * MINUTE_MS
        reload_ms = self.tuning.cache_reload_min * MINUTE_MS
        self._bars = {
            key: TailCache(
                self._bar_loader(key), lambda bar: bar.open_ms,
                tail_ms=tail, reload_ms=reload_ms, name=f"bars.{key}",
            )
            for key in series_keys(self.rules, self.venues)
        }  # fmt: skip
        self._liqs = TailCache(
            self._load_liq_rows,
            lambda row: row.open_ms, tail_ms=tail, reload_ms=reload_ms, name="liq_minutes",
        )  # fmt: skip
        self._cells = TailCache(
            lambda lo, hi: self.store.big_trades(self.symbol, lo, hi),
            lambda cell: cell.open_ms, tail_ms=tail, reload_ms=reload_ms, name="big_cells",
        )  # fmt: skip
        self._trades = TailCache(
            self._load_trades, lambda minute: minute.ts_ms, tail_ms=tail, reload_ms=None,
            name="hl_trades",
        )  # fmt: skip
        self._oi = {
            # OI 的 1 小时点会晚到，尾部多重读一段
            venue: TailCache(
                self._oi_loader(venue), lambda point: point.ts_ms,
                tail_ms=max(tail, 2 * HOUR_MS), reload_ms=reload_ms, name=f"oi.{venue}",
            )
            for venue in self.venues
        }  # fmt: skip

    def build(self, now_ms: int, hl_mark_px: float | None = None) -> PanoramaBlock:
        """组装整个块。

        Args:
            hl_mark_px: 本轮的 HL 标记价，加仓统计的参考价；没有新鲜的为 None，该统计为 null。

        Raises:
            chain.errors.StorageError: 读本服务的库失败。
        """
        end_ms = floor_to(now_ms, MINUTE_MS)
        start_ms = end_ms - window_ms(self.rules)
        ready = market_ready(self.market, self.symbol)
        if self._big_since_ms is None:
            self._big_since_ms = self.store.first_big_trade_ms(self.symbol)
        minutes = self._trades.window(start_ms, end_ms) if self.hl_enabled else None
        return build_panorama_block(
            PanoramaInputs(
                symbol=self.symbol,
                now_ms=now_ms,
                bars=self._load_bars(start_ms, end_ms),
                oi={v: cache.window(start_ms, now_ms + 1) for v, cache in self._oi.items()},
                venues=self.venues,
                tracked_trades=(
                    None if minutes is None else tuple(t for m in minutes for t in m.footprint)
                ),
                liq_minutes=self._load_liqs(start_ms, end_ms) if ready else None,
                big_cells=self._cells.window(start_ms, end_ms),
                big_since_ms=self._big_since_ms,
                net_max_lag_ms=self.tuning.net_max_lag_min * MINUTE_MS,
                net_min_cover_pct=self.tuning.net_min_cover_pct,
                entries=None if minutes is None else tuple(f for m in minutes for f in m.entries),
                hl_mark_px=hl_mark_px,
                # 窗口比最长的视图多出一列，最早一分钟落在多出的那段里就说明整个视图都覆盖到了
                entries_since_ms=minutes[0].ts_ms if minutes else None,
            ),
            self.rules,
        )

    # ------------------------------------------------------------ 读取
    def _bar_loader(self, key: str) -> Callable[[int, int], tuple[MktBar1m, ...]]:
        venue, _, market = key.partition(".")
        return lambda lo, hi: read_bars(self.market, venue, market, self.symbol, lo, hi)

    def _oi_loader(self, venue: CexVenue) -> Callable[[int, int], tuple[OiPoint, ...]]:
        return lambda lo, hi: oi_window(self.store, venue, self.symbol, lo, hi)

    def _load_bars(self, start_ms: int, end_ms: int) -> dict[str, tuple[MktBar1m, ...]]:
        """单条序列读不出来就当它没有数据，其余照常。"""
        found: dict[str, tuple[MktBar1m, ...]] = {}
        for key, cache in self._bars.items():
            try:
                found[key] = cache.window(start_ms, end_ms)
            except MarketDbError as exc:
                _log.warning("panorama_bars_failed", series=key, detail=str(exc)[:200])
        return found

    def _load_liqs(self, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...] | None:
        try:
            return self._liqs.window(start_ms, end_ms)
        except MarketDbError as exc:
            _log.warning("panorama_liqs_failed", detail=str(exc)[:200])
            return None

    def _load_liq_rows(self, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...]:
        """库恰好在这一刻打不开时会返回空：抛出去，不让缓存把空窗口记下来。"""
        rows = self.market.liq_minutes(self.symbol, start_ms, end_ms)
        if not rows and not market_ready(self.market, self.symbol):
            raise MarketDbError("行情库现在读不到（强平桶）")
        return rows

    def _load_trades(self, start_ms: int, end_ms: int) -> tuple[MinuteTrades, ...]:
        """分段读，随读随合并成足迹的最细格子与加仓明细。

        7 天的被追踪成交有几百万笔，逐笔留着放不下。`start_ms`、`end_ms` 都是整分钟，
        所以每一格都是完整的，尾部重读时不会重复计入。
        """
        kept: list[MinuteTrades] = []
        for lo in range(start_ms, end_ms, _TRADES_CHUNK_MS):
            rows = self.store.tracked_trades(self.symbol, lo, min(end_ms, lo + _TRADES_CHUNK_MS))
            marks = compact_trades(
                rows, self.symbol, min_pos_usd=self.rules.hl.min_pos_usd,
                bin_usd=self.rules.big.store_bin_usd,
            )  # fmt: skip
            covered = {floor_to(row.ts_ms, MINUTE_MS) for row in rows}
            kept += by_minute(marks, compact_entries(rows), covered)
        return tuple(kept)
