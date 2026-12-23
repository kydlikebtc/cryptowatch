"""info 响应解析：录制的真实响应（已脱敏）+ 边界样例。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from chain.collectors.hl.parse_info import parse_account, parse_fill, parse_fills, parse_meta_ctx
from chain.testing import NOW_MS, synthetic_address
from netkit import ExchangeApiError, ResponseFormatError

from .hl_replay import load_info

ADDRESS = synthetic_address(1)
VICTIM = synthetic_address(2)


# ---------------------------------------------------------------- 账户状态
def test_long_position() -> None:
    state = parse_account(load_info("clearinghouseState_long"), ADDRESS, "BTC")
    position = state.positions[0]
    assert (state.address, state.n_positions, state.ts_ms) == (ADDRESS, 1, 1798016844585)
    assert state.account_value_usd == pytest.approx(50315.302575)
    assert state.total_ntl_usd == pytest.approx(504698.05243)
    assert state.maint_margin_usd == pytest.approx(6308.725655)
    assert state.withdrawable_usd == 0.0
    assert (position.size_base, position.side) == (10.66271, "long")
    assert (position.entry_price, position.leverage, position.margin_mode) == (47347.0, 20, "cross")
    assert position.liq_price == pytest.approx(38756.3471731941)
    assert position.position_usd == pytest.approx(504698.05243)
    assert position.unrealized_usd == pytest.approx(-149.27794)
    assert position.ts_ms == state.ts_ms


def test_short_position_is_negative_and_its_liq_price_is_above() -> None:
    position = parse_account(load_info("clearinghouseState_short"), ADDRESS, "BTC").positions[0]
    assert position.side == "short"
    assert position.size_base == -2.95567
    assert position.liq_price is not None
    assert position.liq_price > position.entry_price


def test_null_liquidation_price_stays_none() -> None:
    position = parse_account(load_info("clearinghouseState_no_liq_px"), ADDRESS, "BTC").positions[0]
    assert position.liq_price is None
    assert position.leverage == 1


def test_other_coins_are_counted_but_not_kept() -> None:
    body = load_info("clearinghouseState_other_coins")
    state = parse_account(body, ADDRESS, "BTC")
    assert state.positions == ()
    assert state.n_positions == len(body["assetPositions"]) == 3


def test_account_without_positions_is_not_an_error() -> None:
    state = parse_account(load_info("clearinghouseState_empty"), ADDRESS, "BTC")
    assert (state.positions, state.n_positions) == ((), 0)


def _with_position(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = load_info("clearinghouseState_long")
    item = body["assetPositions"][0]
    position = {**item["position"], **overrides}
    return {**body, "assetPositions": [{**item, "position": position}]}


def test_closed_positions_are_skipped() -> None:
    state = parse_account(_with_position(szi="0.0"), ADDRESS, "BTC")
    assert (state.positions, state.n_positions) == ((), 0)


def test_unknown_fields_and_margin_modes_are_tolerated() -> None:
    body = _with_position(leverage={"type": "portfolio", "value": 3}, brandNew={"x": 1})
    assert parse_account({**body, "newRootField": 1}, ADDRESS, "BTC").positions[0].margin_mode == (
        "cross"
    )


@pytest.mark.parametrize("missing", ["entryPx", "positionValue", "cumFunding", "leverage", "szi"])
def test_missing_required_position_fields_fail_the_whole_account(missing: str) -> None:
    with pytest.raises(ResponseFormatError):
        parse_account(_with_position(**{missing: None}), ADDRESS, "BTC")


@pytest.mark.parametrize("body", [None, [], {}, {"time": 1}, {"time": 1, "marginSummary": {}}])
def test_malformed_account_bodies(body: object) -> None:
    with pytest.raises(ResponseFormatError):
        parse_account(body, ADDRESS, "BTC")


# ---------------------------------------------------------------- 成交明细
def test_recorded_fills() -> None:
    rows = parse_fills(load_info("userFillsByTime"), ADDRESS)
    assert len(rows) == 50
    assert [r.ts_ms for r in rows] == sorted(r.ts_ms for r in rows)
    assert {r.symbol for r in rows} >= {"BTC", "xyz:NVDA"}
    first = rows[0]
    assert (first.side, first.dir, first.crossed) == ("sell", "Close Long", False)
    assert first.fee_usd == pytest.approx(-0.003289)  # 挂单返佣为负
    assert first.start_position_base == pytest.approx(0.26491)
    assert (first.liq_user, first.liq_method) == (None, None)
    assert "Long > Short" in {r.dir for r in rows}


def _fill(**overrides: Any) -> dict[str, Any]:
    return {**load_info("userFillsByTime")[0], **overrides}


def test_liquidation_is_attributed_to_the_liquidated_user() -> None:
    row = load_info("userFillsByTime_liquidation_synthetic")[0]
    fill = parse_fill(row, VICTIM)
    assert fill.dir == "Close Long"  # 被强平方的方向字段只是普通平仓
    assert fill.liq_user == row["liquidation"]["liquidatedUser"]
    assert fill.liq_method == "market"


def test_liquidation_without_a_user_cannot_be_attributed() -> None:
    fill = parse_fill(_fill(liquidation={"markPx": "1", "method": "market"}), ADDRESS)
    assert (fill.liq_user, fill.liq_method) == (None, "market")


@pytest.mark.parametrize(
    ("token", "fee"), [("USDC", 1.5), (" USDC", 1.5), ("USDT0", 1.5), ("HYPE", None), (None, None)]
)
def test_fees_paid_in_other_tokens_are_not_converted(token: str | None, fee: float | None) -> None:
    assert parse_fill(_fill(fee="1.5", feeToken=token), ADDRESS).fee_usd == fee


@pytest.mark.parametrize(
    "overrides", [{"side": "X"}, {"tid": None}, {"startPosition": "x"}, {"crossed": None}]
)
def test_one_bad_fill_fails_the_page(overrides: dict[str, Any]) -> None:
    with pytest.raises(ResponseFormatError):
        parse_fills([_fill(), _fill(**overrides)], ADDRESS)


# ---------------------------------------------------------------- 标的上下文
def test_recorded_ctx() -> None:
    ctx = parse_meta_ctx(load_info("metaAndAssetCtxs"), "BTC", NOW_MS)
    assert (ctx.symbol, ctx.ts_ms, ctx.mark_price) == ("BTC", NOW_MS, 47350.0)
    assert (ctx.oracle_price, ctx.mid_price) == (47355.0, 47353.5)
    assert ctx.oi_base == pytest.approx(47141.4737)
    assert ctx.funding_rate_pct == pytest.approx(0.00125)
    assert ctx.day_volume_usd == pytest.approx(4088329825.2711525)


@pytest.mark.parametrize(("symbol", "code"), [("NOPE", "unknown_symbol"), ("MATIC", "delisted")])
def test_unavailable_symbols(symbol: str, code: str) -> None:
    with pytest.raises(ExchangeApiError) as failed:
        parse_meta_ctx(load_info("metaAndAssetCtxs"), symbol, NOW_MS)
    assert failed.value.code == code


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body[:1],
        lambda body: [body[0], body[1][:-1]],
        lambda body: [body[0], [{**body[1][0], "markPx": None}, *body[1][1:]]],
        lambda body: {"meta": body},
    ],
)
def test_malformed_ctx_bodies(mutate: Callable[[Any], Any]) -> None:
    with pytest.raises(ResponseFormatError):
        parse_meta_ctx(mutate(load_info("metaAndAssetCtxs")), "BTC", NOW_MS)
