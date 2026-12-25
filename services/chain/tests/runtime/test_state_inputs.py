"""状态机的输入没给齐时怎么办：缺口先等、后来补上的历史要让状态从零重建（增量结果 = 重建结果）。"""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Any

import pytest

from chain.domain import MktBar1m, OiPoint, TakerPoint
from chain.rules import CexRules, LiqEstRules
from chain.runtime import states
from chain.runtime.cex_part import CexPart, grace_ms
from chain.runtime.liq_part import LiqPart
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, S_MS, STEP5_MS, Tuning
from chain.testing import NOW_MS, FakeMarketReader, MemoryChainStore
from contract import CexVenue

from .harness import RULES, clock_at

TUNING = Tuning()
VENUES: tuple[CexVenue, ...] = ("binance", "bybit")
DAYS = 3
START = NOW_MS - (DAYS + 2) * DAY_MS


def _cex_rules() -> CexRules:
    """基线窗口缩到 3 天，历史就不用造一个月。"""
    raw = RULES.cex.model_dump()
    raw["baseline"] |= {"window_days": DAYS, "min_hours": 24}
    return CexRules.model_validate(raw)


def _liq_rules() -> LiqEstRules:
    raw = RULES.liq_est.model_dump()
    raw["profiles"]["short"]["window_h"] = 12
    raw["profiles"]["major"]["window_h"] = 24
    return LiqEstRules.model_validate(raw)


CEX = _cex_rules()
LIQ = _liq_rules()
GRACE = grace_ms(CEX, TUNING)


def make_history(
    venue: CexVenue, end_ms: int = NOW_MS + 2 * HOUR_MS, *, flow: bool = True, seed: int = 7
) -> tuple[tuple[MktBar1m, ...], tuple[OiPoint, ...]]:
    """随机游走的 1 分钟条，加 5 分钟 OI。"""
    dice = random.Random(f"{seed}{venue}")  # noqa: S311 —— 造数据，不是密码学用途
    bars: list[MktBar1m] = []
    points: list[OiPoint] = []
    price, oi = 97_000.0, 80_000.0
    for at in range(START, end_ms, MINUTE_MS):
        if at % STEP5_MS == 0:
            oi += dice.gauss(0, 60)
            points.append(OiPoint(venue, "BTC", at, oi, oi * price, "5m"))
        close = price + dice.gauss(0, 25)
        vol = 20 + 10 * dice.random()
        buy = vol * (0.5 + dice.uniform(-0.25, 0.25) + (0.1 if close > price else -0.1))
        bars.append(
            MktBar1m(
                venue, "perp", "BTC", at, price, max(price, close) + 5, min(price, close) - 5,
                close, vol, buy if flow else None, vol - buy if flow else None,
            )
        )  # fmt: skip
        price = close
    points.append(OiPoint(venue, "BTC", end_ms, oi, oi * price, "5m"))
    return tuple(bars), tuple(points)


def upto(rows: Any, now_ms: int, key: str) -> tuple[Any, ...]:
    return tuple(row for row in rows if getattr(row, key) < now_ms)


def cex_part(
    store: MemoryChainStore, market: FakeMarketReader, venue: CexVenue = "binance"
) -> CexPart:
    return CexPart("BTC", (venue,), store, market, CEX, TUNING)


def rebuilt(source: CexPart, *rounds_ms: int) -> Any:
    """同一份行情与 OI，从零重建出来的状态；给几个时刻就依次推进几轮（从没断过的样子）。"""
    store = MemoryChainStore()
    venue = source.venues[0]
    store.upsert_oi(source.store.oi_points(venue, "BTC", "5m", 0, 2**60))
    store.upsert_taker(source.store.taker_points(venue, "BTC", "1h", 0, 2**60))
    part = CexPart("BTC", source.venues, store, source.market, CEX, TUNING)
    for now_ms in rounds_ms:
        part.build(now_ms, None)
    return part._states[venue]


def same_books(left: Any, right: Any) -> bool:
    """两个状态对外看得见的部分一致（ATR 等递推量允许因起点不同有极小差别）。"""
    return (
        left.cursor_ms == right.cursor_ms
        and [b.first_ms for b in left.batches] == [b.first_ms for b in right.batches]
        and [b.remaining_base for b in left.batches]
        == pytest.approx([b.remaining_base for b in right.batches])
        and [lot.open_ms for lot in left.lots] == [lot.open_ms for lot in right.lots]
        and sum(lot.remaining_base for lot in left.lots)
        == pytest.approx(sum(lot.remaining_base for lot in right.lots))
    )


# ---------------------------------------------------------------- 行情缺口
def test_outage_gap_is_awaited_then_equals_a_rebuild() -> None:
    """停机 30 小时：恢复那一刻最新的条已经在，中间的还没回补，不许越过缺口。"""
    bars, oi = make_history("binance")
    store, down = MemoryChainStore(), NOW_MS - 30 * HOUR_MS
    store.upsert_oi(oi)
    market = FakeMarketReader(clock_at(), bars=upto(bars, down, "open_ms"))
    part = cex_part(store, market)
    part.build(down + 80 * S_MS, None)
    assert part._states["binance"].cursor_ms == down

    now = NOW_MS + 80 * S_MS
    tail = tuple(b for b in bars if NOW_MS - 2 * HOUR_MS <= b.open_ms < NOW_MS)
    market.bars = (*upto(bars, down, "open_ms"), *tail)
    part.build(now, None)
    assert part._states["binance"].cursor_ms == down  # 等回补，不推进

    market.bars = upto(bars, NOW_MS, "open_ms")
    part.build(now + 5 * MINUTE_MS, None)
    assert part._states["binance"].cursor_ms == NOW_MS
    steady = rebuilt(part, down + 80 * S_MS, now + 5 * MINUTE_MS)
    assert same_books(part._states["binance"], steady)


def test_gap_that_never_fills_only_delays_and_late_repair_rebuilds() -> None:
    """等够了还没补上就照常往前走；之后补上了，状态从零重建。"""
    bars, oi = make_history("binance")
    store, down = MemoryChainStore(), NOW_MS - 30 * HOUR_MS
    store.upsert_oi(oi)
    market = FakeMarketReader(clock_at(), bars=upto(bars, down, "open_ms"))
    part = cex_part(store, market)
    part.build(down + 80 * S_MS, None)
    holed = tuple(
        b for b in upto(bars, NOW_MS, "open_ms") if not down <= b.open_ms < down + 28 * HOUR_MS
    )
    market.bars = holed
    now = NOW_MS + 80 * S_MS
    part.build(now, None)
    assert part._states["binance"].cursor_ms == down
    later = now + round(TUNING.gap_hold_s * S_MS)
    part.build(later, None)
    assert part._states["binance"].cursor_ms == NOW_MS

    # 换一个进程（状态从库里读回来）也认得出缺口被补上了
    market.bars = upto(bars, NOW_MS, "open_ms")
    fresh = cex_part(store, market)
    fresh.build(later + 5 * MINUTE_MS, None)
    assert same_books(fresh._states["binance"], rebuilt(fresh, later + 5 * MINUTE_MS))
    assert len(fresh._states["binance"].deltas) > 24


def test_fresh_install_catches_up_when_history_arrives() -> None:
    """新装首轮只有最近一天；历史补齐后有效小时、基线与重建一致。"""
    bars, oi = make_history("binance")
    store = MemoryChainStore()
    store.upsert_oi(oi)
    market = FakeMarketReader(
        clock_at(), bars=tuple(b for b in bars if NOW_MS - DAY_MS <= b.open_ms < NOW_MS)
    )
    part = cex_part(store, market)
    now = NOW_MS + 80 * S_MS
    part.build(now, None)
    assert len(part._states["binance"].deltas) == 24
    market.bars = upto(bars, NOW_MS, "open_ms")
    block = part.build(now + 5 * MINUTE_MS, None)
    assert block.batches[0].valid_hours == DAYS * 24
    assert same_books(part._states["binance"], rebuilt(part, now + 5 * MINUTE_MS))


def test_unreadable_market_db_does_not_move_the_cursor() -> None:
    """推进到一半行情库读不到了（返回空）：不能当成「这段没有条」走过去。"""
    bars, oi = make_history("binance")
    store = MemoryChainStore()
    store.upsert_oi(oi)

    class Flaky(FakeMarketReader):
        """前两次读 1 分钟条时库恰好打不开（按约定返回空），最新一条却刚刚还读得到。"""

        misses = 2

        def bars_1m(self, *args: Any) -> Any:
            if self.misses and args[3]:
                self.misses -= 1
                self.dark = True
                return ()
            return super().bars_1m(*args)

        def latest_bar_ms(self, *args: Any) -> int | None:
            if self.dark:
                self.dark = False
                return None
            return super().latest_bar_ms(*args)

        dark = False

    market = Flaky(clock_at(), bars=upto(bars, NOW_MS, "open_ms"))
    part = cex_part(store, market)
    part.build(NOW_MS + 80 * S_MS, None)
    assert store.load_calc_state(states.batch_key("binance")) is None
    part.build(NOW_MS + 5 * MINUTE_MS, None)
    part.build(NOW_MS + 10 * MINUTE_MS, None)
    assert part._states["binance"].cursor_ms == NOW_MS
    assert len(part._states["binance"].deltas) == DAYS * 24


# ---------------------------------------------------------------- OI 历史晚到
def test_late_oi_history_rebuilds_the_venue() -> None:
    bars, oi = make_history("binance")
    store = MemoryChainStore()
    store.upsert_oi([p for p in oi if p.ts_ms >= NOW_MS - 30 * HOUR_MS])
    market = FakeMarketReader(clock_at(), bars=upto(bars, NOW_MS, "open_ms"))
    part = cex_part(store, market)
    now = NOW_MS + 80 * S_MS
    part.build(now, None)
    assert len(part._states["binance"].deltas) == 30
    store.upsert_oi(oi)
    part.build(now + 5 * MINUTE_MS, None)
    assert len(part._states["binance"].deltas) == DAYS * 24
    assert same_books(part._states["binance"], rebuilt(part, now + 5 * MINUTE_MS))


def test_once_computes_in_memory_only() -> None:
    bars, oi = make_history("binance")
    store = MemoryChainStore()
    store.upsert_oi(oi)
    market = FakeMarketReader(clock_at(), bars=upto(bars, NOW_MS, "open_ms"))
    part = CexPart("BTC", ("binance",), store, market, CEX, TUNING, persist=False)
    block = part.build(NOW_MS + 80 * S_MS, None)
    assert block.batches[0].state == "ok"
    assert store.load_calc_state(states.batch_key("binance")) is None


# ---------------------------------------------------------------- OKX 的 1 小时主动买卖量
def _official_hour(at: int, volume: float, net: float) -> TakerPoint:
    """收全了的官方 1 小时值：买卖合计等于这一小时的成交量。"""
    return TakerPoint("okx", "BTC", at, "1h", (volume + net) / 2, (volume - net) / 2)


def _hourly(bars: Any, pick: Any) -> dict[int, float]:
    """按整点把 1 分钟条的某一项加起来。"""
    out: dict[int, float] = {}
    for bar in bars:
        hour = bar.open_ms - bar.open_ms % HOUR_MS
        out[hour] = out.get(hour, 0.0) + (pick(bar) or 0.0)
    return out


def _okx_world() -> tuple[MemoryChainStore, FakeMarketReader, list[TakerPoint]]:
    bars, oi = make_history("okx", flow=False)
    store = MemoryChainStore()
    store.upsert_oi(oi)
    dice = random.Random(3)  # noqa: S311
    volumes = _hourly(bars, lambda bar: bar.vol_base)
    taker = [
        _official_hour(at, volume, dice.gauss(0, 113)) for at, volume in sorted(volumes.items())
    ]
    return store, FakeMarketReader(clock_at(), bars=bars), taker


def test_okx_hour_waits_for_the_hourly_taker_point() -> None:
    store, market, taker = _okx_world()
    bars = market.bars
    store.upsert_taker([p for p in taker if p.ts_ms < NOW_MS - HOUR_MS])
    market.bars = upto(bars, NOW_MS, "open_ms")
    part = cex_part(store, market, "okx")
    part.build(NOW_MS + 80 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS - HOUR_MS  # 主动量还没到，先不推进
    store.upsert_taker([p for p in taker if p.ts_ms < NOW_MS])
    part.build(NOW_MS + 376 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    assert same_books(part._states["okx"], rebuilt(part, NOW_MS + 376 * S_MS))


def test_okx_hour_gives_up_waiting_and_a_late_taker_point_rebuilds() -> None:
    store, market, taker = _okx_world()
    bars = market.bars
    store.upsert_taker([p for p in taker if p.ts_ms < NOW_MS - HOUR_MS])
    market.bars = upto(bars, NOW_MS, "open_ms")
    part = cex_part(store, market, "okx")
    late = NOW_MS + round(TUNING.taker_grace_s * S_MS)
    part.build(late, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    store.upsert_taker([p for p in taker if p.ts_ms < NOW_MS])
    part.build(late + 5 * MINUTE_MS, None)
    assert same_books(part._states["okx"], rebuilt(part, late + 5 * MINUTE_MS))


def _partial_world(missing: int, *hours_back: int) -> tuple[Any, FakeMarketReader, Any]:
    """OKX 成交流基本齐全，只有往回数第 `hours_back` 个小时各缺 `missing` 分钟。

    官方 1 小时值与成交流方向相反，用错了哪一个一眼看得出来。
    """
    bars, oi = make_history("okx")
    holes = {
        NOW_MS - back * HOUR_MS + minute * MINUTE_MS
        for back in hours_back
        for minute in range(missing)
    }
    holed = tuple(
        replace(bar, buy_base=None, sell_base=None) if bar.open_ms in holes else bar
        for bar in upto(bars, NOW_MS, "open_ms")
    )
    nets = _hourly(holed, lambda bar: bar.net_base)
    volumes = _hourly(holed, lambda bar: bar.vol_base)
    taker = tuple(_official_hour(at, volumes[at], -net) for at, net in sorted(nets.items()))
    store = MemoryChainStore()
    store.upsert_oi(oi)
    return store, FakeMarketReader(clock_at(), bars=holed), taker


def _cvd(part: CexPart, hours_back: int) -> float | None:
    """这一份输入下，往回数第几个小时实际采用的净量。"""
    at = NOW_MS - hours_back * HOUR_MS
    venue = part.venues[0]
    (hour,) = part._inputs.read(venue, at, at + HOUR_MS).hours
    return hour.cvd_base


def _taker_debts(part: CexPart) -> list[int]:
    held = part._held[part.venues[0]]
    return [item.start_ms for item in held.receipt.short if item.kind == "taker"]


@pytest.mark.parametrize("missing", [1, 3, 5])
def test_okx_hour_short_of_any_minute_waits_for_the_official_value(missing: int) -> None:
    store, market, taker = _partial_world(missing, 1)
    store.upsert_taker(taker[:-1])
    part = cex_part(store, market, "okx")
    part.build(NOW_MS + 80 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS - HOUR_MS
    store.upsert_taker(taker)
    part.build(NOW_MS + 160 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    official = taker[-1].buy_base - taker[-1].sell_base
    assert _cvd(part, 1) == pytest.approx(official)


def test_okx_hour_with_all_sixty_minutes_does_not_wait() -> None:
    store, market, taker = _partial_world(0, 1)
    store.upsert_taker(taker[:-1])
    part = cex_part(store, market, "okx")
    part.build(NOW_MS + 80 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    assert _taker_debts(part) == []


@pytest.mark.parametrize("restart", [False, True], ids=["同一进程", "重启"])
def test_result_does_not_depend_on_when_the_official_value_arrives(restart: bool) -> None:
    """官方值先到、晚到、重启之后才到，三种次序算出来的批次一样；欠账还清之后不再重建。"""
    store, market, taker = _partial_world(3, 1, 30)
    store.upsert_taker(p for p in taker if p.ts_ms not in {NOW_MS - 30 * HOUR_MS, NOW_MS - HOUR_MS})
    part = cex_part(store, market, "okx")
    late = NOW_MS + round(TUNING.taker_grace_s * S_MS)
    part.build(late, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    assert _taker_debts(part) == [NOW_MS - 30 * HOUR_MS, NOW_MS - HOUR_MS]
    by_flow = _cvd(part, 1)
    assert by_flow is not None  # 57 分钟够门槛，先按成交流算

    store.upsert_taker(taker)
    after = cex_part(store, market, "okx") if restart else part
    after.build(late + 5 * MINUTE_MS, None)
    official_first = rebuilt(after, late + 5 * MINUTE_MS)
    assert after._states["okx"] == official_first
    assert _taker_debts(after) == []
    assert _cvd(after, 1) == pytest.approx(taker[-1].buy_base - taker[-1].sell_base)

    held = after._held["okx"]
    after.build(late + 10 * MINUTE_MS, None)
    assert after._held["okx"] is held


@pytest.mark.parametrize("restart", [False, True], ids=["同一进程", "重启"])
def test_a_half_filled_official_value_counts_as_not_published(restart: bool) -> None:
    """交易所先挂出半截数：照样等；等不到先按成交流走并记账，补全之后从零重建。"""
    store, market, taker = _partial_world(3, 1)
    full = taker[-1]
    half = replace(full, buy_base=full.buy_base * 0.48, sell_base=full.sell_base * 0.48)
    store.upsert_taker((*taker[:-1], half))
    part = cex_part(store, market, "okx")
    part.build(NOW_MS + 80 * S_MS, None)
    assert part._states["okx"].cursor_ms == NOW_MS - HOUR_MS

    late = NOW_MS + round(TUNING.taker_grace_s * S_MS)
    part.build(late, None)
    assert part._states["okx"].cursor_ms == NOW_MS
    assert _taker_debts(part) == [NOW_MS - HOUR_MS]
    assert _cvd(part, 1) != pytest.approx(half.buy_base - half.sell_base)
    held = part._held["okx"]
    part.build(late + 5 * MINUTE_MS, None)
    assert part._held["okx"] is held  # 还是半截，不算补上，不白白重建

    store.upsert_taker(taker)
    after = cex_part(store, market, "okx") if restart else part
    after.build(late + 10 * MINUTE_MS, None)
    assert _taker_debts(after) == []
    assert _cvd(after, 1) == pytest.approx(full.buy_base - full.sell_base)
    assert after._states["okx"] == rebuilt(after, late + 10 * MINUTE_MS)


def test_half_filled_hours_in_a_row_do_not_rebuild_every_round() -> None:
    """连着几个小时都是半截：核对欠账时每个小时都要拿自己的 K 线去比，不能只看第一个。"""
    store, market, taker = _partial_world(3, 3, 2, 1)
    halves = [replace(p, buy_base=p.buy_base * 0.48, sell_base=p.sell_base * 0.48) for p in taker]
    store.upsert_taker((*taker[:-3], *halves[-3:]))
    part = cex_part(store, market, "okx")
    late = NOW_MS + round(TUNING.taker_grace_s * S_MS)
    part.build(late, None)
    held = part._held["okx"]
    (debt,) = (item for item in held.receipt.short if item.kind == "taker")  # 相邻的合成一段
    assert (debt.start_ms, debt.end_ms) == (NOW_MS - 3 * HOUR_MS, NOW_MS)
    part.build(late + 5 * MINUTE_MS, None)
    assert part._held["okx"] is held


@pytest.mark.parametrize("restart", [False, True], ids=["同一进程", "重启"])
def test_unreadable_market_db_does_not_settle_a_half_filled_hour(restart: bool) -> None:
    """行情库恰好打不开：没有 K 线可比，不等于官方值收全了，状态保持不动。"""
    store, market, taker = _partial_world(3, 1)
    half = replace(taker[-1], buy_base=1.0, sell_base=1.0)
    store.upsert_taker((*taker[:-1], half))
    part = cex_part(store, market, "okx")
    late = NOW_MS + round(TUNING.taker_grace_s * S_MS)
    part.build(late, None)
    assert _taker_debts(part) == [NOW_MS - HOUR_MS]
    state = part._states["okx"]
    market.available = False
    after = cex_part(store, market, "okx") if restart else part
    after.build(late + MINUTE_MS, None)
    assert after._states["okx"] == state
    assert _taker_debts(after) == [NOW_MS - HOUR_MS]


def test_venue_without_official_hours_neither_waits_nor_owes() -> None:
    """Bybit 没有官方小时值：缺几分钟照旧按门槛用成交流，不等也不记账。"""
    bars, oi = make_history("bybit")
    store = MemoryChainStore()
    store.upsert_oi(oi)
    holed = tuple(
        replace(bar, buy_base=None, sell_base=None)
        if NOW_MS - HOUR_MS <= bar.open_ms < NOW_MS - 57 * MINUTE_MS
        else bar
        for bar in upto(bars, NOW_MS, "open_ms")
    )
    part = cex_part(store, FakeMarketReader(clock_at(), bars=holed), "bybit")
    part.build(NOW_MS + 80 * S_MS, None)
    assert part._states["bybit"].cursor_ms == NOW_MS
    assert _taker_debts(part) == []
    assert _cvd(part, 1) is not None


# ---------------------------------------------------------------- 清算估算模型
def liq_part(store: MemoryChainStore, market: FakeMarketReader, *venues: CexVenue) -> LiqPart:
    return LiqPart("BTC", venues, store, market, LIQ, TUNING, GRACE)


def test_liq_model_rebuilds_after_a_repaired_gap() -> None:
    bars, oi = make_history("binance")
    store, down = MemoryChainStore(), NOW_MS - 10 * HOUR_MS
    store.upsert_oi(oi)
    market = FakeMarketReader(clock_at(), bars=upto(bars, down, "open_ms"))
    part = liq_part(store, market, "binance")
    part.build(down + 80 * S_MS)
    now = NOW_MS + 80 * S_MS
    market.bars = tuple(
        b for b in upto(bars, NOW_MS, "open_ms") if not down <= b.open_ms < down + 8 * HOUR_MS
    )
    part.build(now)
    assert part._state is not None
    assert part._state.cursor_ms == down  # 先等
    later = now + round(TUNING.gap_hold_s * S_MS)
    part.build(later)
    assert part._state.cursor_ms > down
    market.bars = upto(bars, NOW_MS, "open_ms")
    part.build(later + STEP5_MS)
    clean = MemoryChainStore()
    clean.upsert_oi(oi)
    again = liq_part(clean, market, "binance")
    again.build(later + STEP5_MS)
    assert again._state is not None
    assert part._state.cursor_ms == again._state.cursor_ms
    assert part._state.books == again._state.books


def test_dead_venue_leaves_the_mix_and_comes_back_after_backfill() -> None:
    """断更的所不许拿旧仓位继续参与合成；补齐之后重建，结果与从零算的一致。"""
    now = NOW_MS + 80 * S_MS
    store = MemoryChainStore()
    all_bars: list[MktBar1m] = []
    for venue in VENUES:
        bars, oi = make_history(venue)
        all_bars += upto(bars, NOW_MS, "open_ms")
        store.upsert_oi(oi)
    cut = NOW_MS - 3 * HOUR_MS
    full = tuple(all_bars)
    market = FakeMarketReader(
        clock_at(), bars=tuple(b for b in full if b.venue == "binance" or b.open_ms < cut)
    )
    part = liq_part(store, market, "binance", "bybit")
    block = part.build(now)
    assert block.venues_used == ("binance",)
    assert [item.id for item in block.unavailable if item.id.startswith("venue_stale")] == [
        "venue_stale:bybit"
    ]
    market.bars = full
    block = part.build(now + STEP5_MS)
    assert block.venues_used == ("binance", "bybit")
    clean = MemoryChainStore()
    for venue in VENUES:
        clean.upsert_oi(store.oi_points(venue, "BTC", "5m", 0, 2**60))
    again = liq_part(clean, market, "binance", "bybit")
    again.build(now + STEP5_MS)
    assert part._state is not None
    assert again._state is not None
    assert part._state.books == again._state.books
