"""原始快照归档：每隔一段时间把期权链与两家现货的订单簿各存一份，以及从归档重算期权块。

接在每一轮的末尾：看哪条序列到期，到期的丢到线程里读行情库、压缩、写归档库。主循环不等它，上一次
还没写完就跳过这一轮；归档库写不进（磁盘满、被锁、目录不可写）只记日志、过一阵再试，行情照常。

期权链连同当时算期权块用的「现在」与 DVOL 一起存，所以换规则或事后核对时能重算出一模一样的块。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Final, Protocol

from common.logging import get_logger
from contract import OptionsBlock
from market.calc.options import build_options_block
from market.config import Settings
from market.domain import BookSnap, DvolPoint, MarketKind, OptionChain, Venue
from market.rules import MarketRules
from market.runtime.tuning import DAY_MS, Tuning
from market.storage import StorageError
from market.storage.codec import book_from_row, book_to_row, chain_from_row, chain_to_row
from market.storage.raw import RawArchive, RawKey, RawSnapshot

__all__ = [
    "RawArchiver",
    "book_key",
    "build_raw_archiver",
    "chain_key",
    "rebuild_options",
    "restore_book",
]

_log = get_logger(__name__)
_CHAIN: Final = "option_chain"
_BOOK: Final = "book"
_OPTIONS_VENUE: Final[Venue] = "deribit"
_BOOK_VENUES: Final[tuple[Venue, ...]] = ("binance", "coinbase")
_SOURCES: Final[Mapping[tuple[str, str], str]] = {
    (_CHAIN, "deribit"): "deribit public/get_book_summary_by_currency",
    (_BOOK, "binance"): "binance GET /api/v3/depth",
    (_BOOK, "coinbase"): "coinbase GET /products/{id}/book?level=2",
}
_OPTIONS_BLOCK: Final = "options"
_RETRY_S: Final = 300.0
_MS_PER_S: Final = 1000


def chain_key(symbol: str) -> RawKey:
    return RawKey(_CHAIN, _OPTIONS_VENUE, "option", symbol)


def book_key(venue: Venue, symbol: str) -> RawKey:
    return RawKey(_BOOK, venue, "spot", symbol)


# ------------------------------------------------------------ 归档件的内容
def _nest(row: Mapping[str, Any], *names: str) -> dict[str, Any]:
    """把行里 `<名>_json` 的字符串列展开成同名的结构，归档件里就不用套一层转义。"""
    plain = {k: v for k, v in row.items() if k not in {f"{name}_json" for name in names}}
    return {**plain, **{name: json.loads(row[f"{name}_json"]) for name in names}}


def _flatten(body: Mapping[str, Any], *names: str) -> SimpleNamespace:
    """`_nest` 的逆操作，结果可以直接交给行解码函数。"""
    plain = {k: v for k, v in body.items() if k not in names}
    return SimpleNamespace(**plain, **{f"{name}_json": json.dumps(body[name]) for name in names})


def _chain_body(chain: OptionChain, dvol: DvolPoint | None, rule_version: str) -> dict[str, Any]:
    return {
        "chain": _nest(chain_to_row(chain), "quotes"),
        "dvol": None if dvol is None else {"ts_ms": dvol.ts_ms, "value": dvol.value},
        "rule_version": rule_version,
    }


def _book_body(book: BookSnap) -> dict[str, Any]:
    return _nest(book_to_row(book), "bids", "asks")


def rebuild_options(snapshot: RawSnapshot, rules: MarketRules) -> OptionsBlock:
    """用归档的期权链重算期权块；规则版本与当时相同时，结果与当时发布的逐值一致。"""
    body = snapshot.body
    chain = chain_from_row(_flatten(body["chain"], "quotes"))
    raw = body["dvol"]
    dvol = None if raw is None else DvolPoint(chain.symbol, raw["ts_ms"], raw["value"])
    if body["rule_version"] != rules.rule_version:
        _log.warning(
            "raw_options_rebuilt_with_other_rules",
            archived=body["rule_version"], current=rules.rule_version,
        )  # fmt: skip
    return build_options_block(chain, dvol, snapshot.saved_ms, rules.options, rules.rule_version)


def restore_book(snapshot: RawSnapshot) -> BookSnap:
    """归档的订单簿还原成领域类型。"""
    return book_from_row(_flatten(snapshot.body, "bids", "asks"))


# ------------------------------------------------------------ 归档任务
class SnapStore(Protocol):
    """归档要读的几样（`MarketRepo` 满足）。"""

    def latest_option_chain(self, symbol: str) -> OptionChain | None: ...

    def latest_dvol(self, symbol: str) -> DvolPoint | None: ...

    def latest_books(
        self, venue: Venue, market: MarketKind, symbol: str, limit: int
    ) -> tuple[BookSnap, ...]: ...


@dataclass(frozen=True, slots=True)
class ArchivePlan:
    """归档的参数。

    Attributes:
        interval_ms: 每条序列隔多久存一份。
        keep_ms: 保留多久。
        slack_ms: 到期判断的余量（半个主周期），免得调度抖动让它整整晚一轮。
        dvol_stale_ms: DVOL 点超过多久就当没有；与计算期权块时同一条线，否则重算会对不上。
        fresh_ms: 订单簿超过多久就不存：采集断了，旧簿不该当成现在的。
    """

    interval_ms: int
    keep_ms: int
    slack_ms: int
    dvol_stale_ms: int
    fresh_ms: int


class RawArchiver:
    """归档任务。`after_cycle` 立刻返回，活在线程里干，最多一个在途。"""

    def __init__(
        self,
        archive: RawArchive,
        store: SnapStore,
        symbol: str,
        rule_version: str,
        plan: ArchivePlan,
        *,
        retry_s: float = _RETRY_S,
    ) -> None:
        self._archive = archive
        self._store = store
        self._symbol = symbol
        self._rule_version = rule_version
        self._plan = plan
        self._retry_ms = round(retry_s * _MS_PER_S)
        self._saved_ms: dict[RawKey, int | None] = {}
        self._hold_until_ms: int | None = None
        self._task: asyncio.Task[None] | None = None

    def after_cycle(self, now_ms: int, computed: Collection[str]) -> None:
        """一轮算完之后调用。

        Args:
            now_ms: 这一轮计算用的「现在」。
            computed: 这一轮算出来的块。期权链只在算了期权块的那一轮存，「现在」才对得上。
        """
        if self._task is not None and not self._task.done():
            _log.warning("raw_archive_still_busy")
            return
        hold = self._hold_until_ms
        # 时钟往回跳过的话，歇息期可能一下子变得很远：只认正常长度以内的
        if hold is not None and now_ms < hold <= now_ms + self._retry_ms:
            return
        with_chain = _OPTIONS_BLOCK in computed
        self._task = asyncio.create_task(self._work(now_ms, with_chain=with_chain))

    async def aclose(self, timeout_s: float = 5.0) -> None:
        """停机：等在途的那一次写完（限时），再关库。"""
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task}, timeout=timeout_s)
            if not self._task.done():
                _log.warning("raw_archive_abandoned", timeout_s=timeout_s)
                self._task.cancel()
                return
        self._archive.close()

    async def _work(self, now_ms: int, *, with_chain: bool) -> None:
        try:
            await asyncio.to_thread(self._save_due, now_ms, with_chain)
            self._hold_until_ms = None
        except Exception as exc:  # 归档出任何问题都不许影响行情主流程
            self._hold_until_ms = now_ms + self._retry_ms
            log = _log.error if isinstance(exc, StorageError) else _log.exception
            log(
                "raw_archive_failed", error=type(exc).__name__, detail=str(exc)[:300],
                retry_s=self._retry_ms / _MS_PER_S,
            )  # fmt: skip

    def _is_due(self, key: RawKey, now_ms: int) -> bool:
        if key not in self._saved_ms:  # 刚启动：接着库里最近一份的时刻算，重启不多存
            self._saved_ms = {**self._saved_ms, key: self._archive.last_saved_ms(key)}
        last = self._saved_ms[key]
        plan = self._plan
        # 最近一份比现在还晚：时钟往回跳过，当成到期，别一直等到追上
        return last is None or last > now_ms or now_ms - last >= plan.interval_ms - plan.slack_ms

    def _due_snapshots(self, now_ms: int, with_chain: bool) -> Sequence[RawSnapshot]:
        found: list[RawSnapshot] = []
        key = chain_key(self._symbol)
        if with_chain and self._is_due(key, now_ms):
            chain = self._store.latest_option_chain(self._symbol)
            if chain is not None:
                body = _chain_body(chain, self._dvol(now_ms), self._rule_version)
                found.append(self._snapshot(key, chain.ts_ms, now_ms, body))
        for venue in _BOOK_VENUES:
            key = book_key(venue, self._symbol)
            if not self._is_due(key, now_ms):
                continue
            books = self._store.latest_books(venue, "spot", self._symbol, 1)
            if books and now_ms - books[0].ts_ms <= self._plan.fresh_ms:
                body = _book_body(books[0])
                found.append(self._snapshot(key, books[0].ts_ms, now_ms, body))
        return found

    def _snapshot(
        self, key: RawKey, ts_ms: int, now_ms: int, body: Mapping[str, Any]
    ) -> RawSnapshot:
        return RawSnapshot(key, ts_ms, now_ms, _SOURCES[(key.kind, key.venue)], body)

    def _dvol(self, now_ms: int) -> DvolPoint | None:
        point = self._store.latest_dvol(self._symbol)
        if point is None or now_ms - point.ts_ms > self._plan.dvol_stale_ms:
            return None
        return point

    def _save_due(self, now_ms: int, with_chain: bool) -> None:
        due = self._due_snapshots(now_ms, with_chain)
        if not due:
            return
        sizes: dict[str, int] = {}
        for snapshot in due:
            key = snapshot.key
            sizes[f"{key.kind}.{key.venue}"] = self._archive.save(snapshot)
            self._saved_ms = {**self._saved_ms, key: now_ms}
        pruned = self._archive.prune_before(now_ms - self._plan.keep_ms)
        _log.info("raw_archived", bytes=sizes, pruned=pruned)


def build_raw_archiver(
    settings: Settings, store: SnapStore, rules: MarketRules, tuning: Tuning
) -> RawArchiver | None:
    """按配置装配；没配归档库地址时返回 None（不归档）。"""
    url = settings.raw_archive_db_url
    if url is None:
        _log.info("raw_archive_disabled")
        return None
    cycle_ms = settings.interval_s * _MS_PER_S
    plan = ArchivePlan(
        interval_ms=settings.raw_archive_interval_s * _MS_PER_S,
        keep_ms=settings.raw_archive_days * DAY_MS,
        slack_ms=cycle_ms // 2,
        dvol_stale_ms=int(tuning.options_stale_cycles * settings.options_interval_s * _MS_PER_S),
        fresh_ms=int(tuning.snap_fresh_cycles * cycle_ms),
    )
    return RawArchiver(RawArchive(url), store, settings.symbol, rules.rule_version, plan)
