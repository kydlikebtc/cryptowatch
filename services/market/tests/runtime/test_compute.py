"""计算编排：顺序与依赖、单个计算器失败隔离、时间预算、期权链缺失 / 过旧。"""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from contract import DerivativesBlock, LadderBlock, samples
from market.domain import (
    Bar1m,
    DvolPoint,
    MarketKind,
    OiSnap,
    OptionChain,
    PriceSnap,
    SourceHealth,
)
from market.rules import MarketRules
from market.runtime.barcache import BarCache
from market.runtime.compute import BLOCK_ORDER, ComputeRequest, compute_blocks
from market.runtime.inputs import Reader
from market.runtime.tuning import MINUTE_MS, floor_minute
from market.storage.repo import MarketRepo

from .conftest import NOW_MS, CalcSpy

HEALTH = (SourceHealth("bybit.rest", ok=False, error="oi: 超时"),)
REQUEST = ComputeRequest(
    live_price=None,
    health=HEALTH,
    with_options=True,
    with_macro=True,
    options_stale_ms=900_000,
    last_options=None,
    macro_error=None,
    over_budget=lambda: False,
)


def reader(repo: MarketRepo, rules: MarketRules) -> Reader:
    return Reader(repo, rules, "BTC", NOW_MS, fresh_ms=180_000, htf_atr_factor=10,
                  book_prev_gap_ms=150_000, pair_skew_ms=15_000, bars=BarCache(repo))  # fmt: skip


def seed_chain(repo: MarketRepo, ts_ms: int = NOW_MS - 1000) -> None:
    repo.save_option_chain(OptionChain("deribit", "BTC", ts_ms, 97_000.0, ()))
    repo.insert_dvol(DvolPoint("BTC", ts_ms, 48.0))
    repo.insert_prices([PriceSnap("binance", "BTC", NOW_MS - 1000, last_price=97_005.0)])


def test_all_six_blocks_in_dependency_order(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy
) -> None:
    seed_chain(repo)
    result = compute_blocks(reader(repo, rules), REQUEST)

    assert tuple(result.blocks) == BLOCK_ORDER
    assert result.failed == ()
    assert dict(result.skipped) == {}
    assert calcs.order.index("options") < calcs.order.index("market") < calcs.order.index("ladder")
    assert calcs.seen["market"].options == samples.build_options_block()
    assert calcs.seen["market"].health == HEALTH
    assert calcs.seen["market"].price == 97_005.0
    price, structure, options, derivatives = calcs.seen["ladder"]
    assert price == 97_005.0
    assert structure == result.blocks["structure"]
    assert options == result.blocks["options"] == result.options
    assert derivatives == result.blocks["derivatives"]
    assert result.blocks["derivatives"].rule_version == rules.rule_version  # type: ignore[attr-defined]
    chain, dvol = calcs.seen["options"]
    assert chain.index_price == 97_000.0
    assert dvol.value == 48.0


def test_real_calculators_fill_the_p5_fields(repo: MarketRepo, rules: MarketRules) -> None:
    """不换替身，走真实计算器：同窗口净流、合计行点名、梯度图规则版本都出现在块里。"""
    end_ms = floor_minute(NOW_MS)
    sides: tuple[tuple[MarketKind, float], ...] = (("spot", 1.0), ("perp", 2.0))
    repo.upsert_bars_1m(
        [
            Bar1m("binance", market, "BTC", end_ms - i * MINUTE_MS, 97_000.0, 97_010.0, 96_990.0,
                  97_000.0, 3.0, buy, 3.0 - buy)
            for market, buy in sides
            for i in range(1, 61)
        ]
    )  # fmt: skip
    repo.insert_oi([OiSnap("bybit", "BTC", NOW_MS - 1000, 100.0, 9_700_000.0)])
    repo.insert_prices([PriceSnap("binance", "BTC", NOW_MS - 1000, last_price=97_005.0)])
    result = compute_blocks(reader(repo, rules), replace(REQUEST, with_options=False))
    assert result.failed == ()

    derivatives = result.blocks["derivatives"]
    assert isinstance(derivatives, DerivativesBlock)
    assert derivatives.rule_version == rules.rule_version
    hour, *longer = derivatives.flow_windows
    assert (hour.hours, hour.end_ms) == (1, end_ms)
    assert (hour.spot_net_btc, hour.spot_vol_btc) == (-60.0, 180.0)
    assert (hour.perp_net_btc, hour.perp_vol_btc) == (60.0, 180.0)
    assert all(row.end_ms is None and row.spot_net_btc is None for row in longer)
    total = derivatives.oi[0]
    assert total.oi_btc == 100.0
    assert total.missing_venues == ("binance_usdm", "okx", "binance_coinm", "hyperliquid")

    ladder = result.blocks["ladder"]
    assert isinstance(ladder, LadderBlock)
    assert ladder.rule_version == rules.rule_version  # 没接 P2：没有结构条目


def test_one_broken_calculator_only_loses_its_own_block(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy, caplog: pytest.LogCaptureFixture
) -> None:
    seed_chain(repo)
    calcs.broken = {"structure", "oi_rows"}
    with caplog.at_level(logging.ERROR):
        result = compute_blocks(reader(repo, rules), REQUEST)

    assert tuple(result.blocks) == ("options", "market", "ladder", "macro")
    assert set(result.failed) == {"derivatives", "structure"}
    assert calcs.seen["ladder"][1] is None
    assert calcs.seen["ladder"][3] is None
    failed = [r for r in caplog.records if r.getMessage() == "block_failed"]
    assert {r.ctx["block"] for r in failed} == {"derivatives", "structure"}  # type: ignore[attr-defined]


def test_blocks_past_the_time_budget_are_skipped(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy
) -> None:
    seed_chain(repo)
    budget = iter([False, False, True, True, True, True])
    result = compute_blocks(reader(repo, rules), replace(REQUEST, over_budget=lambda: next(budget)))
    assert tuple(result.blocks) == ("options", "derivatives")
    assert set(result.skipped) == {"structure", "market", "ladder", "macro"}
    assert result.failed == ()


def test_options_block_needs_a_fresh_chain(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy
) -> None:
    stale_options = samples.build_options_block()
    request = replace(REQUEST, last_options=stale_options)

    missing = compute_blocks(reader(repo, rules), request)
    assert "options" not in missing.blocks
    assert missing.options is None
    assert missing.skipped["options"] == "还没有期权链快照"
    assert calcs.seen["market"].options is None  # 不拿上一份冒充

    seed_chain(repo, ts_ms=NOW_MS - 3_600_000)
    stale = compute_blocks(reader(repo, rules), request)
    assert stale.skipped["options"] == "期权链快照过旧"
    assert stale.options is None


def test_cycles_between_option_runs_reuse_the_last_options_block(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy
) -> None:
    last = samples.build_options_block()
    request = replace(REQUEST, with_options=False, with_macro=False, last_options=last)
    result = compute_blocks(reader(repo, rules), request)

    assert tuple(result.blocks) == ("derivatives", "structure", "market", "ladder")
    assert result.options is last
    assert calcs.seen["market"].options is last
    assert calcs.seen["market"].price is None
    assert "options" not in calcs.order
    assert "macro" not in calcs.order


def test_macro_error_reaches_the_macro_calculator(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy
) -> None:
    compute_blocks(reader(repo, rules), replace(REQUEST, macro_error="stablecoin_caps: 超时"))
    assert calcs.seen["macro"].stablecoin_error == "stablecoin_caps: 超时"


def test_unreadable_price_does_not_abort_the_round(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object) -> object:
        raise RuntimeError("读库失败")

    monkeypatch.setattr(repo, "price_snaps", boom)
    result = compute_blocks(reader(repo, rules), replace(REQUEST, with_options=False))
    assert "ladder" in result.blocks
    assert calcs.seen["ladder"][0] is None
    assert "derivatives" in result.failed  # 它自己取数也要读价格快照


@pytest.mark.parametrize(("age_ms", "has_dvol"), [(900_000, True), (900_001, False)])
def test_stale_dvol_is_dropped_even_when_the_chain_is_fresh(
    repo: MarketRepo, rules: MarketRules, calcs: CalcSpy, age_ms: int, has_dvol: bool
) -> None:
    """M-3 / U-2：DVOL 端点失败而期权链正常时，库里的旧 DVOL 不许当作当前值。"""
    repo.save_option_chain(OptionChain("deribit", "BTC", NOW_MS - 500, 97_000.0, ()))
    repo.insert_dvol(DvolPoint("BTC", NOW_MS - age_ms, 61.0))
    result = compute_blocks(reader(repo, rules), REQUEST)
    assert "options" in result.blocks
    _chain, dvol = calcs.seen["options"]
    assert (dvol is not None) is has_dvol
