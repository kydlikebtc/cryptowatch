"""哨兵回放测试的公共件：拿真实的 `SentinelPart` 和中继真实的归档仓储跑一段「线上」，留下两份库。

归档由中继自己的仓储写，所以中继改了表结构、时刻口径或压缩方式，回放的测试会先失败。
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from chain.domain import SRC_HL_LEADERBOARD, SRC_MARKET_DB, BigTradeCell, SourceHealth
from chain.ports import ChainStore
from chain.runtime.budget_log import BudgetLog
from chain.runtime.parts import BudgetLedger
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.sentinel import FillSpan, default_registry
from chain.storage import open_store
from chain.testing import NOW_MS
from contract import (
    CexPositionsBlock,
    FrozenModel,
    HlPositionsBlock,
    LiqEstBlock,
    SentinelEvent,
    SmartEvent,
    build_envelope,
)
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.hl_sample import build_hl_positions_block
from relay.archive.store import ArchiveStore
from relay.archive.thinning import RetentionPolicy, Thinner
from relay.blocks import StoredBlock
from sentinelkit import EngineCfg

from .harness import RULES

CFG = RULES.sentinels
HL = build_hl_positions_block()
QUIET = HL.model_copy(update={"smart_events": (), "liq_events": (), "liq_map": None})
"""没有任何动向、强平与清算地图的 HL 块。"""
CEX = build_cex_positions_block()
WINDOW_MS = 15 * MINUTE_MS


def smart(ts_ms: int, index: int = 0) -> SmartEvent:
    """一笔够格的开仓。"""
    base = next(e for e in HL.smart_events if e.action == "open")
    return base.model_copy(
        update={
            "id": f"{index:012x}:{ts_ms}", "ts_ms": ts_ms, "is_whale": True, "confirmed": True,
            "delta_usd_m": 80.0, "pos_usd_m": 80.0,
        }
    )  # fmt: skip


def with_smart(*events: SmartEvent) -> HlPositionsBlock:
    return QUIET.model_copy(update={"smart_events": events})


def tilt(label: str) -> CexPositionsBlock:
    consensus = CEX.tilt.consensus.model_copy(update={"label": label})
    return CEX.model_copy(update={"tilt": CEX.tilt.model_copy(update={"consensus": consensus})})


def big_cell(ts_ms: int, buy: float = 60.0) -> BigTradeCell:
    return BigTradeCell("binance", "BTC", ts_ms, 97_000.0, 3, buy, 0.0, 1)


@dataclass(slots=True)
class Station:
    """一段「线上」：每一轮照常判定、落库，并把发布的块归档。

    `restart()` 换一个新进程（内存清空，两份库还在）。`spans` 是这个进程记着的强平成交时刻，副本里
    没有它。
    """

    folder: Path
    cfg: EngineCfg = CFG
    spans: Mapping[str, FillSpan] = field(default_factory=dict)
    pushed: list[SentinelEvent] = field(default_factory=list)
    chain_db: Path = field(init=False)
    archive_db: Path = field(init=False)
    store: ChainStore = field(init=False)
    _archive: ArchiveStore = field(init=False)
    _part: SentinelPart = field(init=False)
    _slow: dict[str, tuple[int, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.chain_db, self.archive_db = self.folder / "chain.db", self.folder / "archive.db"
        self.store = open_store(f"sqlite:///{self.chain_db}")
        self._archive = ArchiveStore(f"sqlite:///{self.archive_db}")
        self.restart()

    def restart(self) -> None:
        self._slow = {}
        self._part = SentinelPart(
            self.store, self.cfg, default_registry(), symbol="BTC", big_settle_ms=MINUTE_MS,
            round_gap_ms=3 * MINUTE_MS, fill_spans=lambda: self.spans,
            submit=lambda events: self.pushed.extend(events),
        )  # fmt: skip

    def publish(self, name: str, payload: FrozenModel, generated_ms: int) -> None:
        envelope = build_envelope(name, payload, generated_ms=generated_ms, cadence_s=60)
        self._archive.record(
            StoredBlock.from_envelope(envelope, generated_ms),
            schema_version=envelope.schema_version,
        )

    def slow(self, name: str, payload: FrozenModel, generated_ms: int) -> None:
        """慢车道发布了一份块；之后每一轮都用它，直到换新的。"""
        self._slow[name] = (generated_ms, payload)
        self.publish(name, payload, generated_ms)

    def round(self, now_ms: int, hl: HlPositionsBlock = QUIET) -> None:
        # 块里的生成时刻换成这一轮的：真实的块每轮都不同，归档才会逐轮留一行
        hl = hl.model_copy(update={"as_of_ms": now_ms})
        self.publish("hl_positions", hl, now_ms)
        block = asyncio.run(self._part.round(self._inputs(now_ms, hl)))
        self.publish("chain_sentinels", block, now_ms)

    def _inputs(self, now_ms: int, hl: HlPositionsBlock) -> RoundInputs:
        health = tuple(
            SourceHealth(h.source, h.ok, h.last_ok_ms, h.latency_ms, h.error)
            for h in hl.data_health
        )
        by_source = {entry.source: entry for entry in health}
        budget = BudgetLog(cast(BudgetLedger, None), self.store)  # 只用它读库算次数的那一半
        asyncio.run(budget.restore(now_ms))
        cex, liq_est = self._slow.get("cex_positions"), self._slow.get("liq_est")
        return RoundInputs(
            now_ms=now_ms, hl=hl,
            cex=cex[1] if cex and isinstance(cex[1], CexPositionsBlock) else None,
            liq_est=liq_est[1] if liq_est and isinstance(liq_est[1], LiqEstBlock) else None,
            health=health, hl_enabled=True, market_ok=by_source[SRC_MARKET_DB].ok,
            leaderboard_last_ok_ms=by_source[SRC_HL_LEADERBOARD].last_ok_ms,
            hl_429_10m=budget.rate_limited(now_ms),
        )  # fmt: skip

    def thin(self, now_ms: int) -> int:
        """站在 `now_ms` 按中继的默认设置抽稀一遍，走的是中继自己的代码；返回删掉的行数。"""
        policy = RetentionPolicy(7 * DAY_MS, 30 * DAY_MS, 5 * MINUTE_MS, HOUR_MS, 400 * DAY_MS)
        return sum(Thinner(self._archive, policy).steps(now_ms))

    def close(self) -> None:
        self.store.close()
        self._archive.close()

    def events(self) -> tuple[SentinelEvent, ...]:
        return self.store.sentinel_events(0, 2**60)


def busy_hour(station: Station, minutes: int = 60) -> None:
    """一小时的线上：聪明钱开仓、CEX 倾向变了一次、一个窗口的大额成交，中间停 5 分钟重启一次。"""
    station.store.upsert_big_trades([big_cell(NOW_MS + 7 * MINUTE_MS)])
    seen: Sequence[SmartEvent] = ()
    for minute in range(minutes):
        now_ms = NOW_MS + minute * MINUTE_MS
        if minute in (10, 32):
            seen = (smart(now_ms - 5_000, minute), *seen)  # 契约要求按时刻降序
        if 30 <= minute < 35:
            continue
        if minute == 35:
            station.restart()
        if minute % 5 == 0:  # 慢车道每 5 分钟发一次，内容没变时归档只推进「最近收到」的时刻
            station.slow(
                "cex_positions", tilt("neutral" if minute < 20 else "aligned_short"), now_ms
            )
        station.round(now_ms, with_smart(*seen))


def rewrite(path: Path, sql: str, *params: Any) -> None:
    """直接改库文件里的行，造「旧契约版本」「内容坏了」这类历史。"""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(sql, params)
