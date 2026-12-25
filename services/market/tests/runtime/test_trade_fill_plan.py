"""成交回补的纯计算部分：先补哪一段、与实时桶和 K 线怎么比。"""

from __future__ import annotations

import pytest

from market.domain import Bar1m
from market.domain_p6 import TradeFillBatch
from market.runtime.trade_fill_plan import (
    FillPolicy,
    MinuteFlow,
    Window,
    blocked_windows,
    check_flows,
    plan_window,
    spans,
)
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS

from .tape_fakes import bar, minutes

NOW = 1_797_674_430_000
END = NOW - NOW % MINUTE_MS
POLICY = FillPolicy(days=30)


def _ago(minute: int) -> int:
    return END - minute * MINUTE_MS


def _batch(start_ms: int, end_ms: int, retry_ms: int) -> TradeFillBatch:
    return TradeFillBatch(
        "coinbase", "spot", "BTC", start_ms, end_ms, "rejected", 1, 2, 2, 0, 0, None, 5.0, NOW,
        retry_ms,
    )  # fmt: skip


# ------------------------------------------------------------ 先补哪一段
def test_nothing_to_do() -> None:
    assert plan_window((), (), POLICY) is None


def test_the_latest_gap_comes_first() -> None:
    gaps = (_ago(3000), _ago(2999), _ago(100), _ago(99))
    assert plan_window(gaps, (), POLICY) == Window(_ago(100), _ago(98))


def test_only_gaps_that_touch_share_one_batch() -> None:
    """中间哪怕只隔着一分钟没缺的也分成两批：一批里每一分钟都得是补回来的，每小时核对才认得出。"""
    assert plan_window((_ago(101), _ago(100)), (), POLICY) == Window(_ago(101), _ago(99))
    assert plan_window((_ago(102), _ago(100)), (), POLICY) == Window(_ago(100), _ago(99))


def test_a_long_gap_is_cut_into_batches_from_the_newest_end() -> None:
    gaps = tuple(minutes(_ago(100), _ago(20)))
    first = plan_window(gaps, (), POLICY)
    assert first == Window(_ago(50), _ago(20))
    assert plan_window([g for g in gaps if g < _ago(50)], (), POLICY) == Window(_ago(80), _ago(50))


def test_blocked_minutes_are_stepped_over() -> None:
    gaps = tuple(minutes(_ago(100), _ago(20)))
    blocked = (Window(_ago(50), _ago(20)),)
    assert plan_window(gaps, blocked, POLICY) == Window(_ago(80), _ago(50))
    assert plan_window(gaps, (Window(_ago(100), _ago(20)),), POLICY) is None


def test_a_batch_never_reaches_into_a_blocked_stretch() -> None:
    gaps = (_ago(104), _ago(103), _ago(102), _ago(100))
    blocked = (Window(_ago(103), _ago(101)),)
    window = plan_window(gaps, blocked, POLICY)
    assert window == Window(_ago(100), _ago(99))  # 不跨过被挡住的那一段去并


def test_only_unexpired_batches_block_and_a_clock_step_does_not_block_forever() -> None:
    retry = round(POLICY.retry_h * HOUR_MS)
    batches = (
        _batch(_ago(50), _ago(40), NOW),  # 刚好到点：可以再试
        _batch(_ago(40), _ago(30), NOW + 1),
        _batch(_ago(30), _ago(20), NOW + retry),
        _batch(_ago(20), _ago(10), NOW + retry + 1),  # 比最长的歇息期还远：时钟往回跳过，不认
    )
    assert blocked_windows(batches, NOW, POLICY) == (
        Window(_ago(40), _ago(30)),
        Window(_ago(30), _ago(20)),
    )


def test_minutes_are_grouped_into_touching_stretches() -> None:
    assert spans(frozenset()) == ()
    scattered = frozenset({_ago(98), _ago(100), _ago(99), _ago(90), _ago(88)})
    assert spans(scattered) == (
        Window(_ago(100), _ago(97)),
        Window(_ago(90), _ago(89)),
        Window(_ago(88), _ago(87)),
    )


# ------------------------------------------------------------ 起点
def test_the_range_starts_at_the_configured_days() -> None:
    assert FillPolicy(days=30).start_ms(NOW) == END - 30 * DAY_MS


def test_the_range_keeps_clear_of_the_retention_edge() -> None:
    policy = FillPolicy(days=30, retention_ms=30 * DAY_MS)
    assert policy.start_ms(NOW) == END - 30 * DAY_MS + HOUR_MS
    assert FillPolicy(days=10, retention_ms=30 * DAY_MS).start_ms(NOW) == END - 10 * DAY_MS


@pytest.mark.parametrize(
    "bad",
    [
        {"days": 0},
        {"batch_min": 0},
        {"max_dev_pct": 0.0},
        {"max_odd_pct": 0.0},
        {"max_odd_pct": 100.0},
    ],
)
def test_a_meaningless_policy_is_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="FillPolicy"):
        FillPolicy(**{"days": 1, **bad})  # type: ignore[arg-type]


# ------------------------------------------------------------ 比对
def _flow(buy: float, sell: float) -> MinuteFlow:
    return MinuteFlow(buy, sell, 2)


def _live(open_ms: int, buy: float, sell: float, vol: float | None = None) -> Bar1m:
    base = bar(open_ms, buy + sell if vol is None else vol)
    return Bar1m(
        base.venue, base.market, base.symbol, open_ms, 1, 1, 1, 1, base.vol_base, buy, sell
    )


GAP = Window(_ago(100), _ago(98))


def test_the_batch_passes_when_both_comparisons_agree() -> None:
    bars = (_live(_ago(101), 60.0, 40.0), bar(_ago(100), 10.0), bar(_ago(99), 10.0))
    flows = {
        _ago(101): _flow(60.0, 40.0),
        _ago(100): _flow(6.0, 4.0),
        _ago(99): _flow(3.0, 7.0),
    }
    check = check_flows(bars, flows, GAP, (), POLICY)
    assert check.ok
    assert check.targets == (_ago(100), _ago(99))
    assert (check.overlap_minutes, check.overlap_dev_pct, check.volume_dev_pct) == (1, 0.0, 0.0)


@pytest.mark.parametrize(("buy", "ok"), [(61.0, True), (61.01, False)])
def test_overlap_deviation_of_exactly_one_percent_is_accepted(buy: float, ok: bool) -> None:
    bars = (_live(_ago(101), 60.0, 40.0), bar(_ago(100), 10.0))
    flows = {_ago(101): _flow(buy, 40.0), _ago(100): _flow(6.0, 4.0)}
    check = check_flows(bars, flows, GAP, (), POLICY)
    assert (check.ok, check.live_ok) == (ok, ok)


def test_swapped_sides_are_caught_even_though_the_totals_match() -> None:
    bars = (_live(_ago(101), 60.0, 40.0), bar(_ago(100), 10.0))
    flows = {_ago(101): _flow(40.0, 60.0), _ago(100): _flow(4.0, 6.0)}
    check = check_flows(bars, flows, GAP, (), POLICY)
    assert check.overlap_dev_pct == 40.0
    assert not check.ok


@pytest.mark.parametrize(
    ("live", "ours", "proves"),
    [
        ((50.5, 49.5), (50.5, 49.5), False),  # 买卖之差正好 1%
        ((50.51, 49.49), (50.51, 49.49), True),
        ((49.49, 50.51), (49.49, 50.51), True),
        ((50.2, 49.8), (49.8, 50.2), False),  # 方向弄反了，照样比得过
        ((60.0, 40.0), (40.0, 60.0), False),
        ((0.0, 0.0), (0.0, 0.0), False),  # 那一分钟没有成交
    ],
)
def test_only_minutes_with_a_clear_side_prove_the_source(
    live: tuple[float, float], ours: tuple[float, float], proves: bool
) -> None:
    bars = (_live(_ago(101), *live), bar(_ago(100), 10.0))
    flows = {_ago(101): _flow(*ours), _ago(100): _flow(6.0, 4.0)}
    assert check_flows(bars, flows, GAP, (), POLICY).proves_source is proves


@pytest.mark.parametrize(("vol", "ok"), [(10.1, True), (10.11, False)])
def test_volume_deviation_against_the_bars(vol: float, ok: bool) -> None:
    check = check_flows((bar(_ago(100), 10.0),), {_ago(100): _flow(vol, 0.0)}, GAP, (), POLICY)
    assert check.ok is ok
    assert (check.overlap_minutes, check.overlap_dev_pct, check.live_ok) == (0, None, True)
    assert not check.proves_source


def _bars_with_odd(odd: dict[int, float]) -> tuple[Bar1m, ...]:
    """`_ago(110)` 到 `_ago(100)` 共十分钟的 K 线，个别分钟的量改成给定的数。"""
    return tuple(bar(t, odd.get(t, 10.0)) for t in minutes(_ago(110), _ago(100)))


@pytest.mark.parametrize(("vol", "sign"), [(5.0, "K 线偏小"), (10.7, "K 线偏大")])
def test_a_few_odd_bars_do_not_sink_the_batch(vol: float, sign: str) -> None:
    """成交编号连续就是一笔不少；个别 K 线自己不准，偏大偏小都有，其余分钟逐位相等。"""
    flows = {t: _flow(6.0, 4.0) for t in minutes(_ago(110), _ago(100))}
    bars = _bars_with_odd({_ago(105): vol})
    check = check_flows(bars, flows, Window(_ago(110), _ago(100)), (), POLICY)
    assert check.ok, sign
    assert (check.compared_minutes, check.odd_minutes) == (10, (_ago(105),))
    assert check.volume_dev_pct > 0.6  # 合计偏差照记，只是不再凭它定去留


@pytest.mark.parametrize(("odd", "ok"), [(5, True), (6, False)])
def test_at_least_half_of_the_minutes_must_match_their_bars(odd: int, ok: bool) -> None:
    """过半对不上就不像是个别 K 线的问题：多半是取数或解析错了，整批不写。"""
    flows = {t: _flow(6.0, 4.0) for t in minutes(_ago(110), _ago(100))}
    bars = _bars_with_odd({_ago(110 - i): 20.0 for i in range(odd)})
    check = check_flows(bars, flows, Window(_ago(110), _ago(100)), (), POLICY)
    assert (check.ok, check.live_ok, len(check.odd_minutes)) == (ok, True, odd)


def test_wrong_trades_are_caught_even_when_the_total_happens_to_match() -> None:
    """一半多、一半少，合计正好相等：只看合计会放过。"""
    flows = {t: _flow(6.0, 4.0) for t in minutes(_ago(110), _ago(100))}
    bars = _bars_with_odd({_ago(110 - i): 8.0 if i % 2 else 12.0 for i in range(10)})
    check = check_flows(bars, flows, Window(_ago(110), _ago(100)), (), POLICY)
    assert check.volume_dev_pct == 0.0
    assert not check.ok


def test_neighbours_vouch_for_a_single_minute() -> None:
    """只缺一分钟、偏的又正是它的 K 线：两侧余量里的分钟都对得上，照样写。"""
    flows = {t: _flow(6.0, 4.0) for t in minutes(_ago(102), _ago(97))}
    bars = (
        _live(_ago(102), 6.0, 4.0), _live(_ago(101), 6.0, 4.0), bar(_ago(100), 10.5),
        _live(_ago(99), 6.0, 4.0), _live(_ago(98), 6.0, 4.0),
    )  # fmt: skip
    check = check_flows(bars, flows, Window(_ago(100), _ago(99)), (), POLICY)
    assert check.ok
    assert check.targets == check.odd_minutes == (_ago(100),)
    assert (check.compared_minutes, check.overlap_minutes) == (5, 4)


def test_minutes_nobody_traded_in_say_nothing_about_the_rest() -> None:
    """两边都是 0 的分钟不算「对得上」，否则一堆空分钟会替错的数据作证。"""
    bars = (bar(_ago(100), 5.0), *(bar(_ago(99 - i), 0.0) for i in range(5)))
    check = check_flows(bars, {}, Window(_ago(100), _ago(94)), (), POLICY)
    assert (check.compared_minutes, check.odd_minutes, check.ok) == (1, (_ago(100),), False)


def test_live_minutes_that_disagree_with_their_own_bar_are_not_a_yardstick() -> None:
    # 标成完整、其实少了一半的实时桶：剔除，不拿它来否定补回的数据
    bars = (_live(_ago(101), 30.0, 20.0, vol=100.0), bar(_ago(100), 10.0))
    flows = {_ago(101): _flow(60.0, 40.0), _ago(100): _flow(6.0, 4.0)}
    check = check_flows(bars, flows, GAP, (), POLICY)
    assert check.ok
    assert check.overlap_minutes == 0
    assert check.untrusted == (_ago(101),)


def test_minutes_filled_earlier_are_not_counted_as_live() -> None:
    bars = (_live(_ago(98), 6.0, 4.0), bar(_ago(100), 10.0))
    flows = {_ago(98): _flow(6.0, 4.0), _ago(100): _flow(6.0, 4.0)}
    check = check_flows(bars, flows, GAP, (Window(_ago(98), _ago(90)),), POLICY)
    assert check.ok
    assert check.overlap_minutes == 0


def test_minutes_without_a_bar_are_not_targets() -> None:
    flows = {_ago(100): _flow(6.0, 4.0), _ago(99): _flow(1.0, 1.0)}
    check = check_flows((bar(_ago(100), 10.0),), flows, GAP, (), POLICY)
    assert check.targets == (_ago(100),)


def test_a_minute_nobody_traded_in_is_a_real_zero() -> None:
    check = check_flows((bar(_ago(100), 0.0),), {}, GAP, (), POLICY)
    assert check.ok
    assert check.volume_dev_pct == 0.0


def test_missing_trades_for_a_minute_with_volume_are_a_full_deviation() -> None:
    assert check_flows((bar(_ago(100), 5.0),), {}, GAP, (), POLICY).volume_dev_pct == 100.0
    # K 线说没有成交、成交接口却有：同样对不上
    odd = check_flows((bar(_ago(100), 0.0),), {_ago(100): _flow(1.0, 0.0)}, GAP, (), POLICY)
    assert odd.volume_dev_pct == 100.0
    assert not odd.ok
