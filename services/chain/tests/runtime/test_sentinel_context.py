"""事件附上行情侧最近一轮的上下文句：过期、读不到、旧版库都为空，哨兵照常触发（P6 规格 4.3）。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from chain.marketdb import ContextNote, open_market_reader
from chain.runtime.sentinel_context import MarketContext
from chain.runtime.sentinel_part import SentinelPart
from chain.runtime.tuning import MINUTE_MS, S_MS
from chain.sentinel import default_registry
from chain.testing import NOW_MS, FakeMarketReader, ManualClock, MemoryChainStore, make_settings

from ..marketdb.market_files import KV_DDL, bar, make_market_db, url_of
from .harness import FakePublisher, make_app, make_sources
from .test_sentinel_part import CFG, ROUND_GAP_MS, SETTLE_MS, big_events, inputs, trade_before

LINE = "4H 箱体内，位于价值区上沿附近"
MAX_AGE_MS = 600_000


def fake(note: ContextNote | None) -> FakeMarketReader:
    return FakeMarketReader(ManualClock(NOW_MS), context=note)


@pytest.mark.parametrize(
    ("age_ms", "shown"),
    [(0, True), (MAX_AGE_MS, True), (MAX_AGE_MS + 1, False), (-MINUTE_MS, True),
     (-MINUTE_MS - 1, False)],
)  # fmt: skip
def test_age_limits(age_ms: int, shown: bool) -> None:
    """刚好到上限还算有效；行情侧的时刻比本轮晚出一分钟以上，多半是时钟跳过，不附。"""
    context = MarketContext(fake(ContextNote(NOW_MS - age_ms, LINE)), MAX_AGE_MS)
    assert context.line(NOW_MS) == (LINE if shown else None)


@pytest.mark.parametrize("line", [None, "", "  "])
def test_a_blank_line_is_none(line: str | None) -> None:
    assert MarketContext(fake(ContextNote(NOW_MS, line)), MAX_AGE_MS).line(NOW_MS) is None


def test_a_reader_that_cannot_read_context_is_fine() -> None:
    assert MarketContext(object(), MAX_AGE_MS).line(NOW_MS) is None


def test_a_reader_that_raises_is_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = fake(ContextNote(NOW_MS, LINE))

    def boom(_self: object) -> None:
        raise RuntimeError("意料之外")

    monkeypatch.setattr(FakeMarketReader, "sentinel_context", boom)
    assert MarketContext(reader, MAX_AGE_MS).line(NOW_MS) is None


def market_db(path: Path, *, ts_ms: int | None) -> Path:
    """`ts_ms` 为 None 时是没有键值表的旧版库。"""
    make_market_db(path, version=2 if ts_ms is None else 4, bars=[bar(NOW_MS)])
    if ts_ms is not None:
        with closing(sqlite3.connect(path)) as raw:
            raw.executescript(KV_DDL)
            value = json.dumps({"ts_ms": ts_ms, "line": LINE}, ensure_ascii=False)
            raw.execute("INSERT INTO p4_kv VALUES ('sentinel.context', ?, 1)", (value,))
            raw.commit()
    return path


async def fired_context(url: str | None) -> list[str | None]:
    """在真实读取器上跑一轮带大额成交的哨兵，返回各事件的上下文。"""
    store = MemoryChainStore()
    context = MarketContext(open_market_reader(url, ManualClock(NOW_MS)), MAX_AGE_MS)
    part = SentinelPart(
        store, CFG, default_registry(), symbol="BTC", big_settle_ms=SETTLE_MS,
        round_gap_ms=ROUND_GAP_MS,
        context=context.line,
    )  # fmt: skip
    trade_before(store, NOW_MS)
    block = await part.round(inputs(NOW_MS))
    assert big_events(store), "上下文读不到时哨兵也要照常触发"
    assert [e.id for e in block.events] == [e.id for e in store.latest_sentinel_events(40)]
    return [event.context for event in big_events(store)]


async def test_a_fresh_line_is_attached(tmp_path: Path) -> None:
    path = market_db(tmp_path / "m.db", ts_ms=NOW_MS - MINUTE_MS)
    assert await fired_context(url_of(path)) == [LINE]


async def test_an_expired_line_is_left_out(tmp_path: Path) -> None:
    path = market_db(tmp_path / "m.db", ts_ms=NOW_MS - MAX_AGE_MS - 1)
    assert await fired_context(url_of(path)) == [None]


async def test_an_older_market_database_gives_none(tmp_path: Path) -> None:
    assert await fired_context(url_of(market_db(tmp_path / "m.db", ts_ms=None))) == [None]


async def test_a_missing_market_database_gives_none(tmp_path: Path) -> None:
    assert await fired_context(url_of(tmp_path / "nothing.db")) == [None]
    assert await fired_context(None) == [None]


async def test_a_stored_event_is_never_rewritten() -> None:
    """下一轮的上下文变了，已经写下的事件保持当时的那一句。"""
    store, reader = MemoryChainStore(), fake(ContextNote(NOW_MS, LINE))
    part = SentinelPart(
        store, CFG, default_registry(), symbol="BTC", big_settle_ms=SETTLE_MS,
        round_gap_ms=ROUND_GAP_MS,
        context=MarketContext(reader, MAX_AGE_MS).line,
    )  # fmt: skip
    trade_before(store, NOW_MS)
    await part.round(inputs(NOW_MS))
    reader.context = ContextNote(NOW_MS + MINUTE_MS, "4H 向上突破后等待回踩")
    block = await part.round(inputs(NOW_MS + MINUTE_MS))
    assert [e.context for e in big_events(store)] == [LINE]
    assert {e.context for e in block.events} == {LINE}


async def test_the_real_wiring_passes_the_line_through() -> None:
    clock, store, publisher = ManualClock(NOW_MS), MemoryChainStore(), FakePublisher()
    market = FakeMarketReader(clock, context=ContextNote(NOW_MS, LINE))
    app = make_app(clock, store, publisher, sources=make_sources(clock, market=market))
    trade_before(store, NOW_MS)
    await app.service.fast_round()
    assert [e.context for e in big_events(store)] == [LINE]


@pytest.mark.parametrize(("age_s", "shown"), [(90, True), (91, False)])
async def test_the_age_limit_comes_from_the_settings(age_s: int, shown: bool) -> None:
    clock, store, publisher = ManualClock(NOW_MS), MemoryChainStore(), FakePublisher()
    market = FakeMarketReader(clock, context=ContextNote(NOW_MS - age_s * S_MS, LINE))
    settings = make_settings(
        market_db_url="sqlite:///unused.db", status_path=None, hl_enabled=True,
        context_max_age_s=90,
    )  # fmt: skip
    sources = make_sources(clock, market=market)
    app = make_app(clock, store, publisher, sources=sources, settings=settings)
    trade_before(store, NOW_MS)
    await app.service.fast_round()
    assert [e.context for e in big_events(store)] == [LINE if shown else None]
