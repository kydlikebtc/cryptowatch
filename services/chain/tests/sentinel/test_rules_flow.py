"""清算估算带被扫、大额主动成交、数据健康。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from chain.domain import BigTradeCell
from chain.sentinel import BigTradeWindow, ChainSnapshot, default_registry
from contract import LiqEstBlock
from sentinelkit import Candidate, EngineCfg, RuleCfg

from .factories import (
    HOUR_CLOSE,
    MIN,
    NOW,
    PRICE,
    H,
    band,
    cell,
    hl_block,
    liq_est_block,
    small_trades,
    snap,
    swept,
    taker_window,
)

PREV = NOW - MIN


def _run(
    rule_id: str, now: ChainSnapshot, prev: ChainSnapshot | None, rule: RuleCfg
) -> list[Candidate]:
    return default_registry().get(rule_id).evaluate(now, prev, rule)


# ---------------------------------------------------------------- liq_est_sweep
def _sweep(cfg: EngineCfg, now: LiqEstBlock, prev: LiqEstBlock | None) -> list[Candidate]:
    rule = cfg.rule("liq_est_sweep").model_copy(update={"severity": "warn"})
    return _run("liq_est_sweep", snap(liq_est=now), snap(PREV, liq_est=prev), rule)


BEFORE = liq_est_block(major=[band(96_200)])


def test_uncalibrated_sweep_is_info_and_marked_as_a_model(cfg: EngineCfg) -> None:
    [cand] = _sweep(cfg, liq_est_block(swept_rows=[swept(96_250)]), BEFORE)
    assert (cand.dir, cand.price) == (-1, PRICE)
    assert cand.severity == "info"  # 规则文件里写成 warn 也固定为 info
    assert cand.title == "模型：多头清算估算带被扫"
    assert cand.dedup_key == f"liq_est_sweep:major:long:{NOW - 2 * MIN}"
    assert "96,250" in cand.lines[0]
    assert "≥ $3.4M" in cand.lines[1]
    assert "尚未校准" in cand.lines[2]
    assert dict(cand.kv)["模型预计额"] == "未校准"
    assert "$" not in str(cand).replace("≥ $3.4M", "")  # 唯一的金额是实际强平额


@pytest.mark.parametrize("status", ["uncalibrated", "stale"])
def test_no_dollar_amount_unless_calibrated(cfg: EngineCfg, status: str) -> None:
    now = liq_est_block(swept_rows=[swept(96_250, actual_usd_m=None)], status=status)
    [cand] = _sweep(cfg, now, BEFORE)
    assert "$" not in str(cand)
    assert "暂缺" in cand.lines[1]
    assert cand.severity == "info"


def test_model_amount_is_gated_by_the_calibration_status(cfg: EngineCfg) -> None:
    """契约已禁止未校准时带模型金额；就算有人绕过校验塞进来，文案也不许写出来。"""
    leaked = swept(96_250, model_usd_m=77.7, actual_usd_m=None)
    now = liq_est_block().model_copy(update={"swept": (leaked,)})
    [cand] = _sweep(cfg, now, BEFORE)
    assert "77.7" not in str(cand)
    assert "$" not in str(cand)


def test_calibrated_sweep_compares_model_and_actual(cfg: EngineCfg) -> None:
    row = swept(96_250, side="short", model_usd_m=5.2, actual_lower_bound=False)
    now = liq_est_block(swept_rows=[row], status="calibrated")
    [cand] = _sweep(cfg, now, liq_est_block(major=[band(96_200, "short")]))
    assert (cand.dir, cand.severity) == (1, "warn")
    assert "模型" in cand.title
    assert "$5.2M" in cand.lines[2]
    assert "≥" not in cand.lines[1]


@pytest.mark.parametrize(
    "before",
    [
        liq_est_block(major=[band(96_200, strength="med")]),  # 不是 high
        liq_est_block(major=[band(95_000)]),  # 另一条带
        liq_est_block(major=[band(96_200, "short")]),  # 另一侧
        liq_est_block(short=[band(96_200)]),  # 另一档参数
        liq_est_block(major=[band(96_100)]),  # 上沿是开区间
    ],
)
def test_only_bands_known_to_be_strong_count(cfg: EngineCfg, before: LiqEstBlock) -> None:
    assert _sweep(cfg, liq_est_block(swept_rows=[swept(96_250)]), before) == []


def test_known_sweeps_are_not_repeated(cfg: EngineCfg) -> None:
    row = swept(96_250)
    now = liq_est_block(major=[band(96_200)], swept_rows=[row])
    assert _sweep(cfg, now, now) == []
    # 实际强平额后来补全、其余不变：不算新的扫除
    later = liq_est_block(swept_rows=[row.model_copy(update={"actual_usd_m": 9.9})])
    assert _sweep(cfg, later, now) == []


def test_a_sweep_that_goes_on_keeps_the_same_key(cfg: EngineCfg) -> None:
    """连续几个桶合并成一条时，最重价位会移动，但首个桶的时刻不变。"""
    first = liq_est_block(major=[band(96_000)], swept_rows=[swept(96_250)])
    [cand] = _sweep(cfg, liq_est_block(swept_rows=[swept(96_050)]), first)
    assert cand.dedup_key == f"liq_est_sweep:major:long:{NOW - 2 * MIN}"


def test_bands_swept_together_become_one_event(cfg: EngineCfg) -> None:
    before = liq_est_block(major=[band(96_200, rel=80), band(95_500, rel=95)], short=[band(96_200)])
    rows = [swept(96_250, rel=80), swept(95_550, rel=95), swept(96_250, profile="short")]
    found = _sweep(cfg, liq_est_block(swept_rows=rows), before)
    assert [c.dedup_key.split(":")[1] for c in found] == ["major", "short"]
    assert "95,550" in found[0].lines[0]
    assert "另有 1 条" in found[0].lines[0]


# ---------------------------------------------------------------- big_taker_trade
START, END = HOUR_CLOSE - 15 * MIN, HOUR_CLOSE


def _big(cfg: EngineCfg, *cells: BigTradeCell, **params: float) -> list[Candidate]:
    rule = cfg.rule("big_taker_trade")
    rule = rule.model_copy(update={"params": {**rule.params, **params}})
    return _run("big_taker_trade", snap(big_trades_window=taker_window(*cells)), None, rule)


def test_window_total_needs_no_previous_round(cfg: EngineCfg) -> None:
    """单看哪一笔都不到 500 万，合计到了就出一条。"""
    [cand] = _big(
        cfg,
        cell("okx", buy=15.0, open_ms=START),
        cell("binance", buy=30.0, price_bin=97_100.0),
        cell("bybit", buy=11.0, open_ms=END - MIN),
    )
    assert (cand.dir, cand.severity, cand.price) == (1, "info", PRICE)
    assert cand.title == "近 15 分钟大额主动买入合计 $5.4M"
    assert cand.dedup_key == f"big_taker_trade:buy:{START}"
    assert cand.lines == (
        "最高档母单主动买入合计 56.00 BTC（约 $5.4M），共 3 笔，来自币安、Bybit、OKX",
        "最集中的价位：97,100 一带，30.00 BTC",
        "同窗口没有同档的主动卖出",
        "拆单与冰山单识别不出来，做市对冲单会被计入",
    )
    assert dict(cand.kv)["窗口"] == "12-23 07:45 – 08:00 UTC"


def test_one_event_per_direction_with_the_opposite_total(cfg: EngineCfg) -> None:
    buy, sell = _big(cfg, cell(buy=60.0, n=2), cell("bybit", sell=80.0, n=3))
    assert (buy.dir, sell.dir) == (1, -1)
    assert [c.dedup_key for c in (buy, sell)] == [
        f"big_taker_trade:{side}:{START}" for side in ("buy", "sell")
    ]
    assert buy.lines[2] == "同窗口主动卖出合计 80.00 BTC（约 $7.8M），3 笔"
    assert sell.lines[2] == "同窗口主动买入合计 60.00 BTC（约 $5.8M），2 笔"
    assert dict(sell.kv)["场所"] == "Bybit"


def test_weaker_side_below_the_threshold_is_only_mentioned(cfg: EngineCfg) -> None:
    [cand] = _big(cfg, cell(buy=60.0), cell(sell=20.0))
    assert cand.dir == 1
    assert dict(cand.kv)["反方向合计"] == "$1.9M"


@pytest.mark.parametrize(("price_bin", "fires"), [(100_000.0, True), (99_950.0, False)])
def test_threshold_is_inclusive(cfg: EngineCfg, price_bin: float, fires: bool) -> None:
    assert bool(_big(cfg, cell(sell=50.0, price_bin=price_bin))) is fires


def test_most_traded_price_is_summed_over_venues_and_minutes(cfg: EngineCfg) -> None:
    """单个单元最大的不一定是最集中的价位：同一价位要跨场所、跨分钟合计。"""
    [cand] = _big(
        cfg,
        cell("binance", buy=30.0, price_bin=97_500.0),
        cell("okx", buy=20.0, price_bin=97_000.0, open_ms=START),
        cell("okx", buy=20.0, price_bin=97_000.0, open_ms=END - MIN),
    )
    assert cand.lines[1] == "最集中的价位：97,000 一带，40.00 BTC"


def test_trade_count_is_a_range_when_a_cell_mixes_both_sides(cfg: EngineCfg) -> None:
    """单元只记总笔数：买卖都有时，单看一边只知道在 1 与 n − 1 之间，不编一个准数。"""
    [cand] = _big(cfg, cell(buy=60.0, sell=10.0, n=5), cell(buy=5.0, n=2))
    assert dict(cand.kv)["笔数"] == "3–6 笔"
    assert "共 3–6 笔" in cand.lines[0]
    [cand] = _big(cfg, cell(buy=60.0, sell=10.0, n=2))
    assert dict(cand.kv)["笔数"] == "1 笔"


def test_lower_tiers_do_not_count_unless_configured(cfg: EngineCfg) -> None:
    small = cell(sell=60.0, tier=2, n=12)
    assert _big(cfg, small) == []
    [cand] = _big(cfg, small, min_tier=2)
    assert "第 2 档及以上" in cand.lines[0]
    assert _big(cfg) == []


def _gappy(cfg: EngineCfg, *minutes: int) -> Candidate:
    """窗口里只有这几分钟有成交记录。"""
    small = [small_trades(START + m * MIN, START + (m + 1) * MIN)[0] for m in minutes]
    big = cell(sell=60.0, open_ms=START + minutes[0] * MIN)
    window = BigTradeWindow(START, END, (*small, big))
    [cand] = _run(
        "big_taker_trade", snap(big_trades_window=window), None, cfg.rule("big_taker_trade")
    )
    return cand


@pytest.mark.parametrize(
    ("minutes", "received"),
    [
        (range(11), 11),  # 后 4 分钟断了
        (range(3, 15), 12),  # 重连之后才开始收
        ((0, 1, 2, 3, 9, 10, 11, 12, 13, 14), 10),  # 中间断过
        ((0, 4, 5, 6, 7, 8, 12, 13, 14), 9),  # 断过两次
    ],
)
def test_a_window_with_an_outage_says_how_much_was_received(
    cfg: EngineCfg, minutes: Sequence[int], received: int
) -> None:
    lines = _gappy(cfg, *minutes).lines
    assert lines[-2] == f"这 15 分钟里只收到约 {received} 分钟的成交，合计只会偏小"
    assert lines[-1] == "拆单与冰山单识别不出来，做市对冲单会被计入"


def test_a_quiet_minute_or_two_is_not_an_outage(cfg: EngineCfg) -> None:
    """冷清时会有一两分钟三所都没有大单：不写，免得天天误报。"""
    quiet = _gappy(cfg, 0, 1, 2, 5, 6, 8, 9, 10, 11, 12)
    assert not any("只收到约" in line for line in quiet.lines)


def test_price_falls_back_when_blocks_are_missing(cfg: EngineCfg) -> None:
    rule = cfg.rule("big_taker_trade")
    window = taker_window(cell(buy=60.0))
    no_hl = snap(big_trades_window=window, hl=None)
    assert _run("big_taker_trade", no_hl, None, rule)[0].price == PRICE
    nothing = snap(big_trades_window=window, hl=None, cex=None)
    assert _run("big_taker_trade", nothing, None, rule)[0].price == 97_050.0


# ---------------------------------------------------------------- chain_data_health
def _health(cfg: EngineCfg, now: dict[str, Any], prev: dict[str, Any]) -> list[Candidate]:
    return _run("chain_data_health", snap(**now), snap(PREV, **prev), cfg.rule("chain_data_health"))


CROSSINGS: dict[str, tuple[dict[str, Any], dict[str, Any], str, str]] = {
    "coverage": (
        {"coverage_low_since_ms": NOW - 10 * MIN, "hl": hl_block(pct=52.3)},
        {"coverage_low_since_ms": NOW - 10 * MIN},
        "HL 持仓覆盖率低于 60%",
        "52.3%",
    ),
    "hl_429": ({"hl_429_10m": 2}, {"hl_429_10m": 0}, "HL 接口触发限流", "2 次"),
    "leaderboard": (
        {"leaderboard_last_ok_ms": NOW - 3 * H},
        {"leaderboard_last_ok_ms": NOW - 3 * H},
        "HL 排行榜长时间取不到",
        "3 小时",
    ),
    "market_db": (
        {"marketdb_bad_since_ms": NOW - 6 * MIN + 30_000},
        {"marketdb_bad_since_ms": NOW - 6 * MIN + 30_000},
        "只读市场库异常",
        "5 分钟",
    ),
}


@pytest.mark.parametrize("key", CROSSINGS)
def test_health_reports_the_moment_a_limit_is_crossed(cfg: EngineCfg, key: str) -> None:
    now, prev, title, detail = CROSSINGS[key]
    [cand] = _health(cfg, now, prev)
    assert (cand.dir, cand.severity, cand.price) == (0, "info", None)
    assert cand.dedup_key == f"chain_data_health:{key}"
    assert cand.title == title
    assert detail in cand.lines[0]


@pytest.mark.parametrize("key", CROSSINGS)
def test_health_does_not_repeat_while_the_problem_lasts(cfg: EngineCfg, key: str) -> None:
    now = CROSSINGS[key][0]
    rule = cfg.rule("chain_data_health")
    later = snap(NOW + MIN, **now)
    assert _run("chain_data_health", later, snap(**now), rule) == []


@pytest.mark.parametrize(
    "now",
    [
        {"coverage_low_since_ms": NOW - 10 * MIN + 1},
        {"leaderboard_last_ok_ms": NOW - 3 * H + 1},
        {"leaderboard_last_ok_ms": None},  # HL 停用：没有在等它
        {"marketdb_bad_since_ms": NOW - 5 * MIN},  # 规格是「超过」5 分钟
        {},
    ],
)
def test_health_stays_quiet_below_the_limits(cfg: EngineCfg, now: dict[str, Any]) -> None:
    assert _health(cfg, now, {}) == []


def test_several_problems_at_once(cfg: EngineCfg) -> None:
    now = {"hl_429_10m": 1, "marketdb_bad_since_ms": NOW - 6 * MIN, "hl": None,
           "coverage_low_since_ms": NOW - 11 * MIN}  # fmt: skip
    found = _health(cfg, now, {})
    assert [c.dedup_key.split(":")[1] for c in found] == ["coverage", "hl_429", "market_db"]
    assert "—" in found[0].lines[0]  # 没有 HL 块时覆盖率显示为缺
