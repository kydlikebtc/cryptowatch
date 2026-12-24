"""阶段表现：阶段 × 周期 × 窗口；样本不足不给数字，同一个币扎堆不算独立证据。"""

from __future__ import annotations

import pytest

from contract import Exchange, SqueezeRules, StageCode, StageEdge
from quant.stats.wilson import wilson_interval
from squeeze.perf import stage_perf
from squeeze.storage import NO_BENCHMARK, Benchmark, OutcomeValues, StoredSignal

NOW = 1_800_000_000_000
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


def _sig(
    sym: str,
    age_h: float,
    ret: float | None,
    *,
    stage: StageCode = "STEALTH",
    exchange: Exchange = "binance",
    windows: tuple[int, ...] = (4,),
    bench: Benchmark = NO_BENCHMARK,
) -> StoredSignal:
    filled = () if ret is None else windows
    return StoredSignal(
        id=0,
        exchange=exchange,
        sym=sym,
        inst_id=f"{sym}USDT",
        stage_code=stage,
        score=60,
        price=1.0,
        triggered_ms=NOW - int(age_h * HOUR_MS),
        outcomes=tuple((w, OutcomeValues(ret or 0.0, 5.0, -3.0, NOW, bench)) for w in filled),
    )


def test_rows_cover_each_stage_with_signals_per_period(rules: SqueezeRules) -> None:
    signals = [
        _sig("A", 1, None),
        _sig("B", 24 * 7, None),  # 恰好 7 天：算在内
        _sig("C", 24 * 7 + 0.1, None),
        _sig("D", 2, None, stage="PUMPING"),
    ]
    rows = stage_perf(signals, rules, now_ms=NOW)
    assert [(r.period_d, r.stage_code, r.n) for r in rows] == [
        (7, "PUMPING", 1),
        (7, "STEALTH", 2),
        (90, "PUMPING", 1),
        (90, "STEALTH", 3),
    ]
    assert {r.rule_version for r in rows} == {"v0.3"}
    assert all([w.window_h for w in r.by_window] == [4, 24, 48, 72] for r in rows)


def test_nothing_to_report(rules: SqueezeRules) -> None:
    assert stage_perf([], rules, now_ms=NOW) == ()
    legacy = rules.model_copy(
        update={"signals": rules.signals.model_copy(update={"perf_periods_d": ()})}
    )
    assert stage_perf([_sig("A", 1, 2.0)], legacy, now_ms=NOW) == ()


def test_small_samples_only_show_their_size(rules: SqueezeRules) -> None:
    signals = [_sig(f"S{i}", 10, 1.0) for i in range(29)] + [_sig("P", 1, None)]
    w4, w24 = stage_perf(signals, rules, now_ms=NOW)[0].by_window[:2]
    assert (w4.filled, w4.sample_tag, w4.win_rate_pct, w4.n_eff) == (29, "insufficient", None, None)
    assert (w24.filled, w24.sample_tag, w24.avg_ret_pct) == (0, "insufficient", None)


def test_figures_for_a_large_enough_sample(rules: SqueezeRules) -> None:
    """30 个币各一条：互不重叠，有效样本数就是样本数；等于 0 的收益不算赢。"""
    rets = [3.0] * 12 + [0.0] * 3 + [-1.0] * 15
    signals = [_sig(f"S{i}", 10, ret) for i, ret in enumerate(rets)]
    row = stage_perf(signals, rules, now_ms=NOW)[0]
    w = row.by_window[0]
    interval = wilson_interval(12, 30)
    assert interval is not None
    assert (row.n, w.filled, w.n_eff, w.sample_tag) == (30, 30, 30, "low_confidence")
    assert w.win_rate_pct == 40.0
    assert (w.ci_low_pct, w.ci_high_pct) == (
        round(interval[0] * 100, 4),
        round(interval[1] * 100, 4),
    )
    assert (w.avg_ret_pct, w.med_ret_pct, w.avg_abs_ret_pct) == (0.7, -0.5, 1.7)
    assert (w.avg_mfe_pct, w.avg_mae_pct) == (5.0, -3.0)
    assert (w.edge_pct, w.cluster_share_pct) == (None, 0.0)


def test_same_coin_within_the_window_is_not_independent(rules: SqueezeRules) -> None:
    """按币种去重叠，两所合并计：同一个币在两所同时触发只算一次证据。"""
    signals = [
        *(_sig(f"S{i}", 10, 1.0) for i in range(28)),
        _sig("S0", 9, 1.0, exchange="okx"),  # 与 S0 相隔 1 小时：4h 窗口重叠
        _sig("S1", 6, 1.0),  # 与 S1 相隔恰好 4 小时：不重叠
    ]
    w = stage_perf(signals, rules, now_ms=NOW)[0].by_window[0]
    assert (w.filled, w.n_eff) == (30, 29)
    assert w.cluster_share_pct == pytest.approx(100 / 30, abs=1e-4)
    interval = wilson_interval(29, 29)
    assert interval is not None
    assert (w.win_rate_pct, w.ci_low_pct) == (100.0, round(interval[0] * 100, 4))


def test_input_order_does_not_matter(rules: SqueezeRules) -> None:
    signals = [_sig(f"S{i % 7}", i, float(i % 5) - 2.0) for i in range(40)]
    expected = stage_perf(signals, rules, now_ms=NOW)
    assert stage_perf(list(reversed(signals)), rules, now_ms=NOW) == expected


# ---------------------------------------------------------------- 相对同期基准


def _benched(count: int, ret: float, bench: Benchmark, *, prefix: str = "S") -> list[StoredSignal]:
    return [_sig(f"{prefix}{i}", 10, ret, bench=bench) for i in range(count)]


def test_edges_are_the_average_gap_to_each_benchmark(rules: SqueezeRules) -> None:
    """大盘涨 3%、同所涨 5% 时，涨 4% 的信号比 BTC 多 1、比同所少 1。"""
    signals = [
        *_benched(20, 4.0, Benchmark(3.0, 5.0, 100)),
        *_benched(10, 1.0, Benchmark(-3.0, 0.0, 100), prefix="T"),
    ]
    row = stage_perf(signals, rules, now_ms=NOW)[0]
    assert row.edges[0] == StageEdge(window_h=4, n=30, vs_btc_pct=2.0, vs_peers_pct=-0.3333)
    assert [e.window_h for e in row.edges] == [w.window_h for w in row.by_window]
    assert (row.edges[1].n, row.edges[1].vs_btc_pct) == (0, None)


def test_edges_only_use_samples_with_both_benchmarks(rules: SqueezeRules) -> None:
    """缺一种就不进差值，免得两个差值来自不同的样本；缺的绝不当成 0。"""
    both = _benched(30, 2.0, Benchmark(1.0, 1.5, 100))
    lame = [
        *_benched(5, 50.0, Benchmark(btc_ret_pct=1.0), prefix="B"),
        *_benched(5, 50.0, Benchmark(peers_ret_pct=1.0, peers_n=100), prefix="P"),
        *_benched(5, 50.0, NO_BENCHMARK, prefix="N"),
    ]
    row = stage_perf([*both, *lame], rules, now_ms=NOW)[0]
    assert (row.by_window[0].filled, row.edges[0].n) == (45, 30)
    assert (row.edges[0].vs_btc_pct, row.edges[0].vs_peers_pct) == (1.0, 0.5)


def test_edges_need_thirty_samples(rules: SqueezeRules) -> None:
    signals = [
        *_benched(29, 2.0, Benchmark(1.0, 1.0, 100)),
        *_benched(1, 2.0, NO_BENCHMARK, prefix="N"),
    ]
    row = stage_perf(signals, rules, now_ms=NOW)[0]
    assert row.by_window[0].win_rate_pct == 100.0  # 胜率照给
    assert row.edges[0] == StageEdge(window_h=4, n=29, vs_btc_pct=None, vs_peers_pct=None)
