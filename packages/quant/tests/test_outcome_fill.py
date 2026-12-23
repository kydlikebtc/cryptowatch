"""单条回填：到期、不用含触发时刻的条、覆盖率、触发价缺失、放弃期限。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from quant.outcomes import Fill, Outcome, OutcomeEvent, due_ms, fill, load_outcome_rules
from quant.series import HOUR_MS, MINUTE_MS, Bar

from .label_bars import Q_MS, T, bar15, flat_bars, path_bars, without

RULES = load_outcome_rules()
TRIGGER = T + 7 * MINUTE_MS
EVENT = OutcomeEvent(
    event_id="a" * 16, rule_id="price_spike", rule_version="v1", cat="market", dir=1,
    severity="warn", ts_ms=TRIGGER, price=100.0, source="live",
)  # fmt: skip
DUE_1H = TRIGGER + HOUR_MS + 15 * MINUTE_MS
BARS = path_bars(T + Q_MS, [103, 98, 102], first_open=101.0)


def _fill(
    event: OutcomeEvent = EVENT, now_ms: int = DUE_1H, *, bars: tuple[Bar, ...] = BARS,
    first_open: float | None = None,
) -> Fill:  # fmt: skip
    return fill(event, 1, bars, now_ms, RULES, first_open_after=first_open)


def test_due_is_trigger_plus_window_plus_settle_delay() -> None:
    assert due_ms(TRIGGER, 1, RULES) == DUE_1H
    assert due_ms(TRIGGER, 72, RULES) == TRIGGER + 72 * HOUR_MS + 15 * MINUTE_MS


def test_not_due_is_never_filled_even_with_complete_bars() -> None:
    assert _fill(now_ms=DUE_1H - 1) == Fill("not_due", None, None)
    assert _fill(now_ms=TRIGGER) == Fill("not_due", None, None)
    assert _fill(now_ms=DUE_1H).status == "filled"


def test_filled_outcome_is_the_long_view_from_the_trigger_price() -> None:
    result = _fill()
    assert (result.status, result.reason) == ("filled", None)
    out = result.outcome
    assert out is not None
    assert (out.ret_pct, out.mfe_pct, out.mae_pct) == pytest.approx((2.0, 3.0, -2.0))
    assert out == Outcome(EVENT.event_id, 1, out.ret_pct, out.mfe_pct, out.mae_pct, 100.0, 3, 3,
                          DUE_1H)  # fmt: skip
    # 空头事件落库的仍是做多视角，方向只在聚合时换算。
    assert _fill(replace(EVENT, dir=-1)).outcome == result.outcome


def test_bar_containing_the_trigger_is_not_used() -> None:
    poison = bar15(T, 100, 9_999, 1, 100)
    assert _fill(bars=(poison, *BARS)).outcome == _fill().outcome


def test_price_falls_back_to_the_first_open_after_the_trigger() -> None:
    result = _fill(replace(EVENT, price=None), first_open=50.0)
    assert result.outcome is not None
    assert result.outcome.entry_px == 50
    assert result.outcome.ret_pct == pytest.approx(104)
    own_price = _fill(first_open=50.0).outcome
    assert own_price is not None
    assert own_price.entry_px == 100, "事件自己有价格时不用后备价"


def test_no_price_is_never_guessed_from_the_bars() -> None:
    event = replace(EVENT, price=None)
    assert _fill(event) == Fill("retry", None, "no_price")
    late = DUE_1H + 48 * HOUR_MS + 1
    assert _fill(event, late) == Fill("give_up", None, "no_price")


@pytest.mark.parametrize(
    ("window_h", "bars", "reason"),
    [
        (1, (), "no_entry"),
        (1, without(BARS, 1), "low_coverage"),
        (24, without(flat_bars(T + Q_MS, 95), 94), "missing_last"),
    ],
)
def test_incomplete_data_retries_until_the_deadline(
    window_h: int, bars: tuple[Bar, ...], reason: str
) -> None:
    due = due_ms(TRIGGER, window_h, RULES)
    deadline = due + 48 * HOUR_MS

    def attempt(now_ms: int) -> Fill:
        return fill(EVENT, window_h, bars, now_ms, RULES, first_open_after=None)

    assert attempt(due) == Fill("retry", None, reason)
    assert attempt(deadline) == Fill("retry", None, reason), "恰好到期限还能再试一次"
    assert attempt(deadline + 1) == Fill("give_up", None, reason)


def test_complete_data_is_filled_even_after_the_deadline() -> None:
    """放弃只针对算不出来的：停机很久之后补登记的旧事件，数据齐全照样回填。"""
    late = DUE_1H + 500 * HOUR_MS
    result = _fill(now_ms=late)
    assert result.outcome is not None
    assert (result.status, result.outcome.filled_ms) == ("filled", late)
