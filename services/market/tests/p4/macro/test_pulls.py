"""三类取数动作：什么时候再来、写进哪里、可得时刻不倒填。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from common.clock import FixedClock
from market.p4.macro.bitview import OnchainDay
from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.pulls import LOSS_METRIC, CalendarPull, OnchainPull, QqqPull
from market.p4.macro.qqq import QqqCollector
from market.p4.macro.ruleset import MacroV2Rules
from market.p4.macro.state import MacroState
from market.p4.macro.wiring_rules import load_wiring_rules
from market.p4.storage import P4Store
from market.runtime.testing import ManualClock
from market.storage.repo import MarketRepo
from netkit import CollectorError, HealthTracker, SourceHealth
from quant.series import DAY_MS, HOUR_MS, Point

from .wiring_rig import Klines, hourly

WIRING = load_wiring_rules()
TOP = 1_798_016_400_000  # 2026-12-23 09:00 UTC 整点
SETTLE = WIRING.qqq_settle_s * 1000


# ------------------------------------------------------------------ 纳指
def _qqq(
    repo: MarketRepo, rules: MacroV2Rules, now_ms: int, primary: Klines, backup: Klines,
    interval_s: int = 3600,
) -> QqqPull:  # fmt: skip
    health = HealthTracker("qqq.rest", fail_threshold=3, stale_after_ms=HOUR_MS)
    collector = QqqCollector(primary, backup, FixedClock(now_ms), rules.qqq, health)
    return QqqPull(collector, repo, WIRING, interval_s=interval_s)


async def test_qqq_bars_go_to_the_market_table(repo: MarketRepo, rules: MacroV2Rules) -> None:
    now = TOP + 10_000
    daily = hourly(TOP - 9 * HOUR_MS, [590.0, 600.0], interval="1d")
    primary = Klines({"1h": hourly(TOP, [600.0, 601.0]), "1d": daily})
    pulled = await _qqq(repo, rules, now, primary, Klines()).run(now)
    assert pulled.written == 4
    assert pulled.next_ms == TOP + HOUR_MS + SETTLE  # 下一个整点一过就来，赶在面板之前
    stored = repo.bars_htf("binance", "perp", "QQQ", "1h", 10)
    assert [b.close for b in stored] == [600.0, 601.0]
    assert len(repo.bars_htf("binance", "perp", "QQQ", "1d", 10)) == 2


async def test_qqq_comes_back_soon_when_the_newest_bar_is_not_there_yet(
    repo: MarketRepo, rules: MacroV2Rules
) -> None:
    now = TOP + 10_000
    primary = Klines({"1h": hourly(TOP - HOUR_MS, [600.0])})
    pulled = await _qqq(repo, rules, now, primary, Klines()).run(now)
    assert pulled.next_ms == now + WIRING.paces.qqq.retry_ms(1)


async def test_qqq_right_after_the_hour_waits_for_the_settle_time(
    repo: MarketRepo, rules: MacroV2Rules
) -> None:
    now = TOP + SETTLE - 1  # 刚过整点：上一小时的条已经齐了，但 09:00 收盘的那根还没到时候
    primary = Klines({"1h": hourly(TOP - HOUR_MS, [600.0])})
    assert (await _qqq(repo, rules, now, primary, Klines()).run(now)).next_ms == TOP + SETTLE


async def test_qqq_longer_interval_is_respected(repo: MarketRepo, rules: MacroV2Rules) -> None:
    now = TOP + 10_000
    for interval_s, hours in ((60, 1), (3600, 1), (3601, 2), (7200, 2)):
        primary = Klines({"1h": hourly(TOP, [600.0])})
        pull = _qqq(repo, rules, now, primary, Klines(), interval_s)
        assert (await pull.run(now)).next_ms == TOP + hours * HOUR_MS + SETTLE


async def test_qqq_falls_back_to_the_other_venue(repo: MarketRepo, rules: MacroV2Rules) -> None:
    now = TOP + 10_000
    backup = Klines({"1h": hourly(TOP, [600.0], venue="bybit")})
    pull = _qqq(repo, rules, now, Klines(), backup)
    assert (await pull.run(now)).written == 1
    assert repo.bars_htf("binance", "perp", "QQQ", "1h", 10) == ()
    assert len(repo.bars_htf("bybit", "perp", "QQQ", "1h", 10)) == 1
    assert pull.health().source == "qqq.rest"
    await pull.aclose()
    with pytest.raises(CollectorError):
        await _qqq(repo, rules, now, Klines(), Klines()).run(now)


# ------------------------------------------------------------------ 链上
class Chain:
    """假的链上采集器：返回到「昨天」为止的若干天；`lag_days` 模拟来源停更。"""

    def __init__(self, clock: ManualClock) -> None:
        self.clock, self.asked, self.lag_days = clock, list[int | None](), 0
        self.missing_cdd = self.missing_loss = False

    async def fetch_daily(self, days: int | None = None) -> tuple[OnchainDay, ...]:
        self.asked.append(days)
        end = (self.clock.now_ms() - 3 * HOUR_MS) // DAY_MS * DAY_MS - self.lag_days * DAY_MS
        out = tuple(
            OnchainDay(end - i * DAY_MS, 1e8 + i, 4e8 + i, 3e8, 4e7)
            for i in range(days or 9, 0, -1)
        )
        last = replace(
            out[-1],
            cdd=None if self.missing_cdd else out[-1].cdd,
            loss_usd=None if self.missing_loss else out[-1].loss_usd,
        )
        return (*out[:-1], last)

    def health(self) -> SourceHealth:
        return SourceHealth("bitview.rest", True)

    async def aclose(self) -> None:
        return None


@pytest.fixture
def manual() -> ManualClock:
    return ManualClock(TOP)


@pytest.fixture
def chain(manual: ManualClock) -> Chain:
    return Chain(manual)


@pytest.fixture
def onchain(chain: Chain, manual: ManualClock, store: P4Store, rules: MacroV2Rules) -> OnchainPull:
    return OnchainPull(chain, manual, store, rules.onchain, WIRING, interval_s=3600)


async def test_first_pull_brings_history_then_only_the_routine_days(
    onchain: OnchainPull, chain: Chain, manual: ManualClock
) -> None:
    first = await onchain.run(TOP)
    assert first.written == 3 * WIRING.onchain_history_days
    assert first.next_ms == TOP + HOUR_MS
    manual.ms = TOP + HOUR_MS
    assert (await onchain.run(manual.ms)).written == 0  # 没有新的一天：旧值不重写、不改可得时刻
    manual.ms += 3 * DAY_MS
    assert (await onchain.run(manual.ms)).written == 9
    assert chain.asked == [100, None, 100]  # 断了一天以上就重新补历史，免得留洞


async def test_points_are_only_available_from_the_moment_we_saw_them(
    onchain: OnchainPull, store: P4Store, manual: ManualClock
) -> None:
    await onchain.run(TOP)
    assert store.points("onchain.nrpl_usd", 0, TOP - 1) == ()
    points = store.points("onchain.nrpl_usd", TOP - 1, TOP)
    assert len(points) == 100
    assert {p.avail_ms for p in points} == {TOP}  # 历史是现在才补到的，不倒填成当天就有
    last = points[-1]
    assert last.ts_ms == TOP // DAY_MS * DAY_MS - DAY_MS
    assert last.ts_ms + DAY_MS + 3 * HOUR_MS <= last.avail_ms


async def test_the_daily_loss_is_stored_as_a_positive_amount(
    onchain: OnchainPull, chain: Chain, store: P4Store
) -> None:
    chain.missing_loss = True  # 最后一天对方没给：少一个点，不写 0，也不影响另外两条
    assert (await onchain.run(TOP)).written == 3 * 100 - 1
    points = store.points(LOSS_METRIC, TOP - 1, TOP)
    assert (len(points), {p.value for p in points}) == (99, {3e8})
    assert (store.latest_ts(LOSS_METRIC) or 0) + DAY_MS == store.latest_ts("onchain.cdd")


async def test_loss_history_is_filled_in_next_to_older_series(
    onchain: OnchainPull, store: P4Store
) -> None:
    """升级后的第一次启动：另外两条早就有历史，亏损这条从零开始，也要一次补齐。"""
    days = [TOP // DAY_MS * DAY_MS - i * DAY_MS for i in range(100, 0, -1)]
    for metric in ("onchain.nrpl_usd", "onchain.cdd"):
        store.insert_points({metric: [Point(day, TOP - HOUR_MS, 1.0, None) for day in days]})
    assert (await onchain.run(TOP)).written == 100
    assert len(store.points(LOSS_METRIC, 0, TOP)) == 100
    assert store.points("onchain.cdd", 0, TOP)[0].value == 1.0  # 旧值先写入为准


async def test_missing_values_are_skipped_not_zeroed(
    onchain: OnchainPull, chain: Chain, store: P4Store
) -> None:
    chain.missing_cdd = True
    assert (await onchain.run(TOP)).written == 3 * 100 - 1
    assert store.latest_ts("onchain.cdd") == (store.latest_ts("onchain.nrpl_usd") or 0) - DAY_MS


async def test_a_source_that_stopped_updating_is_a_failure(
    onchain: OnchainPull, chain: Chain, store: P4Store
) -> None:
    chain.lag_days = 2  # 最新一天结束于 57 小时前：还在 72 小时内，照收
    assert (await onchain.run(TOP)).written == 300
    chain.lag_days = 3
    with pytest.raises(CollectorError, match="停更"):
        await onchain.run(TOP + HOUR_MS)
    # 停更时补来的旧历史会带着「现在」的可得时刻，看着像新数据：整批不要
    assert (store.latest_ts("onchain.cdd") or 0) == TOP // DAY_MS * DAY_MS - 3 * DAY_MS


async def test_an_empty_answer_is_a_failure(
    onchain: OnchainPull, chain: Chain, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(days: int | None = None) -> tuple[OnchainDay, ...]:
        return ()

    monkeypatch.setattr(chain, "fetch_daily", nothing)
    with pytest.raises(CollectorError, match="没有返回"):
        await onchain.run(TOP)


# ------------------------------------------------------------------ 日历
class Agenda:
    def __init__(self, feed: CalendarFeed) -> None:
        self.feed = feed

    async def fetch(self) -> CalendarFeed:
        return self.feed

    def health(self) -> SourceHealth:
        return SourceHealth("bea.rest", True)

    async def aclose(self) -> None:
        return None


async def test_calendar_result_is_kept_and_checked_against_the_table(
    store: P4Store, rules: MacroV2Rules, fallback: Sequence[CalendarEntry],
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    odd = CalendarEntry("pce", TOP + 5 * HOUR_MS + 60_000)
    feed = CalendarFeed("bea", frozenset({"pce"}), (odd,), TOP)
    state = MacroState(store)
    pull = CalendarPull(Agenda(feed), state, fallback, rules.calendar, interval_s=86_400)
    pulled = await pull.run(TOP)
    assert (pulled.written, pulled.next_ms) == (1, TOP + DAY_MS)
    assert state.feed("bea") == feed
    assert "calendar_fallback_mismatch" in caplog.messages
    assert pull.health().source == "bea.rest"
    await pull.aclose()
