"""发现新地址与成交触发的去抖。"""

from __future__ import annotations

from chain.domain import HlTrade
from chain.rules.hl_universe import EventRules, ProbeRules
from chain.testing import NOW_MS, default_rules, make_trade, synthetic_address
from chain.universe import EventDebouncer, TradeDiscovery

PROBE: ProbeRules = default_rules().universe.probe
EVENT: EventRules = default_rules().universe.event
MINUTE_MS = 60_000
PRICE = 100_000.0


def _addr(*indexes: int) -> tuple[str, ...]:
    return tuple(synthetic_address(i) for i in indexes)


def _trade(tid: int, buyer: int, seller: int, usd: float, ts_ms: int = NOW_MS) -> HlTrade:
    return make_trade(tid, buyer, seller, usd / PRICE, PRICE, ts_ms=ts_ms)


def test_single_large_trade_reports_both_sides_buyer_first() -> None:
    found = TradeDiscovery(PROBE).observe(_trade(1, 5, 6, 25_000), set())
    assert found == _addr(5, 6)


def test_small_trades_accumulate_within_the_window() -> None:
    discovery = TradeDiscovery(PROBE)
    for i in range(4):
        trade = _trade(i, 1, 100 + i, 10_000, ts_ms=NOW_MS + i * MINUTE_MS)
        assert discovery.observe(trade, set()) == ()
    last = _trade(9, 1, 200, 10_000, ts_ms=NOW_MS + 10 * MINUTE_MS)
    assert discovery.observe(last, set()) == _addr(1)


def test_trades_older_than_the_window_do_not_count() -> None:
    discovery = TradeDiscovery(PROBE)
    for i in range(4):
        discovery.observe(_trade(i, 1, 100 + i, 12_000), set())
    late = _trade(9, 1, 200, 12_000, ts_ms=NOW_MS + 60 * MINUTE_MS)
    assert discovery.observe(late, set()) == ()


def test_an_address_is_reported_once_until_forgotten() -> None:
    discovery = TradeDiscovery(PROBE)
    big = _trade(1, 1, 2, 30_000)
    assert discovery.observe(big, set(_addr(2))) == _addr(1)
    assert discovery.observe(big, set(_addr(2))) == ()
    discovery.forget(synthetic_address(1))
    discovery.forget(synthetic_address(999))
    assert discovery.observe(big, set(_addr(2))) == _addr(1)


def test_known_addresses_are_skipped_and_self_trade_counts_once() -> None:
    discovery = TradeDiscovery(PROBE)
    assert discovery.observe(_trade(1, 1, 2, 30_000), set(_addr(1, 2))) == ()
    assert len(discovery) == 0
    assert discovery.observe(_trade(2, 3, 3, 30_000), set()) == _addr(3)
    assert discovery.observe(_trade(3, 4, 4, 20_000), set()) == ()


def test_memory_is_bounded_and_evicts_the_least_recent() -> None:
    discovery = TradeDiscovery(PROBE.model_copy(update={"lru_max": 3}))
    known = set(_addr(0))
    discovery.observe(_trade(1, 1, 0, 20_000), known)
    discovery.observe(_trade(2, 2, 0, 20_000), known)
    discovery.observe(_trade(3, 1, 0, 20_000), known)
    discovery.observe(_trade(4, 3, 0, 20_000), known)
    discovery.observe(_trade(5, 4, 0, 20_000), known)
    assert len(discovery) == 3
    # 1 刚被用过所以还在（累计 4 万），2 被挤掉、从零开始。
    assert discovery.observe(_trade(6, 1, 0, 20_000), known) == _addr(1)
    assert discovery.observe(_trade(7, 2, 0, 20_000), known) == ()


def test_debounce_counts_from_the_first_trade() -> None:
    debouncer = EventDebouncer(EVENT)
    first, second = _addr(1, 2)
    debouncer.touch(first, NOW_MS)
    debouncer.touch(second, NOW_MS + 1_000)
    debouncer.touch(first, NOW_MS + 7_900)
    assert debouncer.pop_due(NOW_MS + 7_999) == ((), 0)
    assert debouncer.pop_due(NOW_MS + 8_000) == ((first,), 0)
    assert debouncer.pop_due(NOW_MS + 9_000) == ((second,), 0)
    debouncer.touch(first, NOW_MS + 9_000)
    assert debouncer.pop_due(NOW_MS + 17_000) == ((first,), 0)


def test_overflow_is_dropped_and_counted_over_a_rolling_minute() -> None:
    debouncer = EventDebouncer(EVENT.model_copy(update={"max_per_min": 3}))
    addresses = _addr(*range(5))
    for address in addresses:
        debouncer.touch(address, NOW_MS)
    due_ms = NOW_MS + 8_000
    assert debouncer.pop_due(due_ms) == (addresses[:3], 2)
    debouncer.touch(addresses[4], due_ms)
    assert debouncer.pop_due(due_ms + MINUTE_MS - 1) == ((), 1)
    debouncer.touch(addresses[4], due_ms)
    assert debouncer.pop_due(due_ms + MINUTE_MS) == ((addresses[4],), 0)
