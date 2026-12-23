"""阶段统计：近 N 日、24h 胜率 = ret_24h > 0 的占比。"""

from contract import SqueezeRules, StageCode
from squeeze.stats import stage_stats
from squeeze.storage import OutcomeValues, StoredSignal

NOW = 1_800_000_000_000


def _sig(
    idx: int, stage: StageCode, ret_24h: float | None, *, mfe: float = 5.0, mae: float = -5.0
) -> StoredSignal:
    outcomes = () if ret_24h is None else ((24, OutcomeValues(ret_24h, mfe, mae, NOW)),)
    return StoredSignal(
        id=idx,
        exchange="binance",
        sym=f"S{idx}",
        inst_id=f"S{idx}USDT",
        stage_code=stage,
        score=60,
        price=1.0,
        triggered_ms=NOW,
        outcomes=(*outcomes, (4, OutcomeValues(99.0, 99.0, 99.0, NOW))),
    )


def test_stats_per_stage_in_rule_order(rules: SqueezeRules) -> None:
    signals = [
        _sig(1, "STEALTH", 10.0, mfe=12.0, mae=-1.0),
        _sig(2, "STEALTH", -4.0, mfe=2.0, mae=-6.0),
        _sig(3, "STEALTH", 0.0, mfe=1.0, mae=-2.0),  # 0 不算赢
        _sig(4, "STEALTH", None),
        _sig(5, "PUMPING", None),
        _sig(6, "IGNITE", 3.0),
    ]
    stats = stage_stats(signals, rules)
    assert [s.stage_code for s in stats] == ["PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH"]
    by = {s.stage_code: s for s in stats}

    stealth = by["STEALTH"]
    assert (stealth.count, stealth.sample_24h) == (4, 3)
    assert stealth.win_rate_24h_pct == 33.3
    assert (stealth.avg_ret_24h_pct, stealth.avg_mfe_24h_pct, stealth.avg_mae_24h_pct) == (
        2.0,
        5.0,
        -3.0,
    )

    pumping = by["PUMPING"]
    assert (pumping.count, pumping.sample_24h) == (1, 0)
    assert (pumping.win_rate_24h_pct, pumping.avg_ret_24h_pct) == (None, None)
    assert (pumping.avg_mfe_24h_pct, pumping.avg_mae_24h_pct) == (None, None)

    assert (by["IGNITE"].win_rate_24h_pct, by["IGNITE"].sample_24h) == (100.0, 1)
    assert (by["WASHOUT"].count, by["WATCH"].count) == (0, 0)


def test_stats_empty(rules: SqueezeRules) -> None:
    stats = stage_stats([], rules)
    assert len(stats) == 5
    assert all(s.count == 0 and s.win_rate_24h_pct is None for s in stats)
