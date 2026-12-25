"""把归档与链上库的副本拼回当时每一轮的输入（P6 规格 4.3，哨兵回放用）。

口径与常驻服务对齐：
- 快车道各块同一轮的 `generated_ms` 相同，就是那一轮的时刻，所以轮次取它们的并集；抽稀过的段落
  只取 HL 块留下的那几轮（见 `_round_times`）；
- 三份块取「不晚于这一轮的最近一份」，超过 `block_stale_cycles` 个周期没再收到就当作没有；
- 大额成交按收完的窗口从链上库取；近 10 分钟的 429 由权重记账算出来；
- 只读市场库与排行榜的状况取自 HL 块自带的数据源健康条目。

归档抽稀之后轮次变疏：7 天内逐轮都在，7–30 天每 5 分钟一份，30 天以上每小时一份（中继的默认设置）。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from chain.domain import (
    SRC_HL_LEADERBOARD,
    SRC_MARKET_DB,
    BigTradeCell,
    BudgetMinute,
    SourceHealth,
)
from chain.ports import CexStore, OpsStore
from chain.runtime.archive_reader import ArchiveReader, Entry
from chain.runtime.sentinel_round import RoundInputs
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, STEP5_MS, floor_to
from chain.sentinel import BigTradeWindow
from contract import CexPositionsBlock, FrozenModel, HlPositionsBlock, LiqEstBlock

__all__ = ["TIERS", "Feed", "FeedCfg", "ReplayRound", "Tier", "TradeWindows", "tier_of"]

Tier = Literal["full", "mid", "coarse"]

_FAST_BLOCKS: Final = ("hl_positions", "chain_ladder", "panorama", "chain_sentinels")
"""同一轮快车道发布的块；哪一轮 HL 没算出来，也还有别的块能证明那一轮跑过。越靠后的块内容越常不变，
归档里留下的行越稀。"""
_RATE_WINDOW_MIN: Final = 11
"""近 10 分钟的 429：口径同 `BudgetLog.rate_limited`，当前这一分钟要走完才计入。"""
TIERS: Final[Mapping[Tier, int]] = {"full": MINUTE_MS, "mid": STEP5_MS, "coarse": HOUR_MS}
"""归档各档相邻两份的间隔；`full` 是快车道的默认周期。"""
_FULL_DAYS: Final = 7
_MID_DAYS: Final = 30


def tier_of(ts_ms: int, newest_ms: int) -> Tier:
    """某一轮落在归档的哪一档；以副本里最新一份的时刻为「现在」，重复回放结果才不变。"""
    age_ms = newest_ms - ts_ms
    if age_ms <= _FULL_DAYS * DAY_MS:
        return "full"
    return "mid" if age_ms <= _MID_DAYS * DAY_MS else "coarse"


def _round_times(archive: ArchiveReader) -> tuple[int, ...]:
    """归档能证明跑过的各轮时刻，升序。

    抽稀是每个块各自留每一格的第一份，各块留下的时刻对不齐。抽稀过的段落若也取并集，会多出
    「HL 块还是几分钟前的内容」的假轮次，规则拿它当上一轮就会把新动作判成旧闻。所以那里只有
    靠前的块当时确实没再收到（不是被抽掉）时，才用靠后的块补上这一轮。

    Raises:
        chain.runtime.archive_reader.ArchiveError: 副本读不了。
    """
    rows = [(rank, e.generated_ms) for rank, name in enumerate(_FAST_BLOCKS)
            for e in archive.entries(name)]  # fmt: skip
    newest_ms = max((ts_ms for _, ts_ms in rows), default=0)

    def thinned_out(rank: int, ts_ms: int) -> bool:
        if tier_of(ts_ms, newest_ms) == "full":
            return False
        held = (archive.latest(name, ts_ms) for name in _FAST_BLOCKS[:rank])
        return any(e is not None and e.generated_ms < ts_ms <= e.last_seen_ms for e in held)

    return tuple(sorted({ts_ms for rank, ts_ms in rows if not thinned_out(rank, ts_ms)}))


@dataclass(frozen=True, slots=True)
class FeedCfg:
    """回放的窗口与常驻服务的节奏。

    Attributes:
        start_ms, end_ms: 回放 `[start_ms, end_ms]` 内的轮次；None 表示归档有多少放多少。
        fast_ms, slow_ms: 快、慢两条车道的周期。
        stale_cycles: 一份块超过多少个周期没再出现就不用了。
    """

    symbol: str
    fast_ms: int
    slow_ms: int
    stale_cycles: float
    start_ms: int | None = None
    end_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ReplayRound:
    """一轮的输入。

    Attributes:
        gap_ms: 距上一轮多久；第一轮为 None。
        is_break: 断档明显长于这一档归档该有的间隔：当时多半是服务重启、中继不可用或机器休眠。
    """

    inputs: RoundInputs
    tier: Tier
    gap_ms: int | None
    is_break: bool


class Feed:
    """按时刻升序给出每一轮的输入。块的内容只留最近用到的一份，不整库读进内存。"""

    def __init__(self, archive: ArchiveReader, store: OpsStore, cfg: FeedCfg) -> None:
        """
        Raises:
            chain.runtime.archive_reader.ArchiveError, chain.errors.StorageError: 副本读不了。
        """
        self._archive = archive
        self._cfg = cfg
        every = _round_times(archive)
        self.newest_ms = every[-1] if every else 0
        lo = cfg.start_ms if cfg.start_ms is not None else 0
        hi = cfg.end_ms if cfg.end_ms is not None else self.newest_ms
        self.times: tuple[int, ...] = tuple(ts for ts in every if lo <= ts <= hi)
        self._budget: tuple[BudgetMinute, ...] = ()
        if self.times:
            since = self.times[0] - _RATE_WINDOW_MIN * MINUTE_MS
            self._budget = store.budget_minutes(since, self.times[-1] + 1)
        self._held: dict[str, tuple[int, FrozenModel | None]] = {}

    def rounds(self) -> Iterator[ReplayRound]:
        """
        Raises:
            chain.runtime.archive_reader.ArchiveError: 副本读不了。
        """
        before: int | None = None
        for now_ms in self.times:
            tier = tier_of(now_ms, self.newest_ms)
            gap_ms = None if before is None else now_ms - before
            step_ms = self._cfg.fast_ms if tier == "full" else TIERS[tier]
            is_break = gap_ms is not None and gap_ms > self._cfg.stale_cycles * step_ms
            yield ReplayRound(self._inputs(now_ms), tier, gap_ms, is_break)
            before = now_ms

    def _inputs(self, now_ms: int) -> RoundInputs:
        hl = self._block("hl_positions", HlPositionsBlock, now_ms)
        health = () if hl is None else tuple(
            SourceHealth(h.source, h.ok, h.last_ok_ms, h.latency_ms, h.error)
            for h in hl.data_health
        )  # fmt: skip
        by_source = {entry.source: entry for entry in health}
        market, board = by_source.get(SRC_MARKET_DB), by_source.get(SRC_HL_LEADERBOARD)
        return RoundInputs(
            now_ms=now_ms,
            hl=hl,
            cex=self._block("cex_positions", CexPositionsBlock, now_ms),
            liq_est=self._block("liq_est", LiqEstBlock, now_ms),
            health=health,
            hl_enabled=bool(self._archive.entries("hl_positions")),
            market_ok=None if market is None else market.ok,
            leaderboard_last_ok_ms=None if board is None else board.last_ok_ms,
            hl_429_10m=self._rate_limited(now_ms),
        )

    def usable(self, block: str, now_ms: int) -> Entry | None:
        """这一轮该用哪一份；没有、或太久没再收到为 None。"""
        cfg, entry = self._cfg, self._archive.latest(block, now_ms)
        period_ms = cfg.fast_ms if block == "hl_positions" else cfg.slow_ms
        if entry is None or now_ms - entry.seen_by(now_ms) > cfg.stale_cycles * period_ms:
            return None
        return entry

    def _block[T: FrozenModel](self, name: str, model: type[T], now_ms: int) -> T | None:
        entry = self.usable(name, now_ms)
        if entry is None:
            return None
        held = self._held.get(name)
        if held is None or held[0] != entry.generated_ms:
            held = entry.generated_ms, self._archive.load(name, entry.generated_ms, model)
            self._held[name] = held
        value = held[1]
        return value if isinstance(value, model) else None

    def _rate_limited(self, now_ms: int) -> int:
        since = now_ms - _RATE_WINDOW_MIN * MINUTE_MS
        rows: Sequence[BudgetMinute] = self._budget
        return sum(row.n_429 for row in rows if since < row.ts_ms <= now_ms - MINUTE_MS)


class TradeWindows:
    """大额成交的窗口。同一窗口连续十几轮都要用，只查一次库。"""

    def __init__(self, store: CexStore, symbol: str, settle_ms: int) -> None:
        self._store = store
        self._symbol = symbol
        self._settle_ms = settle_ms
        self._held: dict[int, BigTradeWindow] = {}

    def at(self, now_ms: int, window_ms: int) -> BigTradeWindow:
        """口径同 `big_trades.closed_window`：最近一个收完且又等满结算时间的窗口。

        库里是最终的单元，包括当时晚到的：线上第一次求值时合计可能还不够门槛，回放会早报几分钟。

        Raises:
            chain.errors.StorageError: 读库失败。
        """
        end_ms = floor_to(now_ms - self._settle_ms, window_ms)
        held = self._held.get(window_ms)
        if held is None or held.end_ms != end_ms:
            cells: tuple[BigTradeCell, ...] = self._store.big_trades(
                self._symbol, end_ms - window_ms, end_ms
            )
            held = BigTradeWindow(end_ms - window_ms, end_ms, cells)
            self._held[window_ms] = held
        return held
