"""期权类与系统类规则：痛点 / 持仓变动、数据源异常。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from market.domain_p2 import ExpiryStat
from market.sentinel.rules.options import maxpain_shift
from market.sentinel.rules.system import data_health
from market.sentinel.types import Candidate, EngineCfg, Snapshot

from .factories import MIN, T0, H, expiry_stat, health, options, snapshot, with_rule

NEAR, FAR = "2026-12-25", "2027-03-26"
Row = tuple[str, float, float | None]


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


# ---------------------------------------------------------------- maxpain_shift
def _stat(expiry: str, oi: float, max_pain: float | None, age_min: float = 24 * 60) -> ExpiryStat:
    return expiry_stat(expiry, T0 - round(age_min * MIN), oi, max_pain)


def _chain(rows: Sequence[Row], prev: Sequence[ExpiryStat], ts: int = T0) -> Snapshot:
    return snapshot(ts, options=options(rows), expiry_stats_prev=tuple(prev))


# 上一轮：有期权块，但没有任何「24 小时前」的参考 → 上一轮哪一项都没达线
QUIET = snapshot(T0 - MIN, options=options([(NEAR, 10_000.0, 100_000.0)]))
# 上一轮：没有任何数据源条目 → 上一轮没有哪个源算「已中断」
CALM = snapshot(T0 - MIN)


def test_max_pain_moved_up(cfg: EngineCfg) -> None:
    snap = _chain([(NEAR, 10_000.0, 100_000.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    (cand,) = maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))
    assert cand.rule_id == "maxpain_shift"
    assert cand.dedup_key == f"maxpain_shift:{NEAR}:mp"
    assert (cand.dir, cand.severity) == (1, "info")
    assert NEAR in cand.title
    assert "痛点" in cand.title
    text = _text(cand)
    for part in ("97,000", "100,000", "+3.09%", "24 小时"):
        assert part in text, part


def test_max_pain_moved_down(cfg: EngineCfg) -> None:
    snap = _chain([(NEAR, 10_000.0, 94_000.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    (cand,) = maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))
    assert cand.dir == -1
    assert "-3.09%" in _text(cand)


@pytest.mark.parametrize(
    ("now", "fires"), [(103_000.0, True), (102_900.0, False), (97_000.0, True), (97_100.0, False)]
)
def test_max_pain_threshold_is_inclusive(cfg: EngineCfg, now: float, fires: bool) -> None:
    snap = _chain([(NEAR, 10_000.0, now)], [_stat(NEAR, 10_000.0, 100_000.0)])
    assert bool(maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))) is fires


def test_open_interest_jump_has_no_direction(cfg: EngineCfg) -> None:
    snap = _chain([(NEAR, 11_500.0, 97_000.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    (cand,) = maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))
    assert cand.dedup_key == f"maxpain_shift:{NEAR}:oi"
    assert (cand.dir, cand.severity) == (0, "info")
    assert "持仓" in cand.title
    text = _text(cand)
    for part in ("10,000 BTC", "11,500 BTC", "+15.00%", "24 小时"):
        assert part in text, part


@pytest.mark.parametrize(
    ("now", "fires"), [(11_500.0, True), (11_490.0, False), (8_500.0, True), (8_510.0, False)]
)
def test_open_interest_threshold_is_inclusive(cfg: EngineCfg, now: float, fires: bool) -> None:
    snap = _chain([(NEAR, now, 97_000.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    assert bool(maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))) is fires


def test_both_moves_give_two_candidates_per_expiry_in_chain_order(cfg: EngineCfg) -> None:
    snap = _chain(
        [(NEAR, 12_000.0, 101_000.0), (FAR, 30_000.0, 90_000.0)],
        [_stat(FAR, 20_000.0, 90_000.0), _stat(NEAR, 10_000.0, 97_000.0)],
    )
    got = maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))
    assert [c.dedup_key for c in got] == [
        f"maxpain_shift:{NEAR}:mp",
        f"maxpain_shift:{NEAR}:oi",
        f"maxpain_shift:{FAR}:oi",
    ]


def test_thresholds_come_from_the_rule_file(cfg: EngineCfg) -> None:
    loose = with_rule(cfg, "maxpain_shift", params={"mp_change_pct": 1.0, "oi_change_pct": 5.0})
    snap = _chain([(NEAR, 10_600.0, 98_500.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    assert maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift")) == []
    assert len(maxpain_shift(snap, QUIET, loose.rule("maxpain_shift"))) == 2


def test_nothing_to_compare_against(cfg: EngineCfg) -> None:
    rule, rows = cfg.rule("maxpain_shift"), [(NEAR, 20_000.0, 110_000.0)]
    assert maxpain_shift(_chain(rows, []), QUIET, rule) == []  # 没有 24 小时前的记录
    assert maxpain_shift(_chain(rows, [_stat(FAR, 1.0, 50_000.0)]), QUIET, rule) == []  # 别的交割日
    prev = (_stat(NEAR, 10_000.0, 97_000.0),)
    assert maxpain_shift(snapshot(expiry_stats_prev=prev), QUIET, rule) == []  # 没有期权块


def test_missing_values_are_not_guessed(cfg: EngineCfg) -> None:
    rule = cfg.rule("maxpain_shift")
    no_pain_now = _chain([(NEAR, 10_000.0, None)], [_stat(NEAR, 10_000.0, 97_000.0)])
    no_pain_then = _chain([(NEAR, 10_000.0, 110_000.0)], [_stat(NEAR, 10_000.0, None)])
    no_oi_then = _chain([(NEAR, 500.0, 97_000.0)], [_stat(NEAR, 0.0, 97_000.0)])
    assert maxpain_shift(no_pain_now, QUIET, rule) == []
    assert maxpain_shift(no_pain_then, QUIET, rule) == []
    assert maxpain_shift(no_oi_then, QUIET, rule) == []


@pytest.mark.parametrize(
    ("age_min", "fires"),
    [(24 * 60, True), (24 * 60 + 30, True), (24 * 60 + 31, False), (23 * 60 + 30, True),
     (23 * 60 + 29, False), (5, False)],
)  # fmt: skip
def test_previous_record_must_be_about_a_day_old(
    cfg: EngineCfg, age_min: float, fires: bool
) -> None:
    snap = _chain([(NEAR, 10_000.0, 110_000.0)], [_stat(NEAR, 10_000.0, 97_000.0, age_min)])
    assert bool(maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))) is fires


def test_closest_record_to_the_lookback_wins(cfg: EngineCfg) -> None:
    prev = [
        _stat(NEAR, 10_000.0, 60_000.0, 24 * 60 + 20),
        _stat(NEAR, 10_000.0, 97_000.0, 24 * 60 + 2),
        _stat(NEAR, 10_000.0, 60_000.0, 24 * 60 - 25),
    ]
    snap = _chain([(NEAR, 10_000.0, 100_000.0)], prev)
    (cand,) = maxpain_shift(snap, QUIET, cfg.rule("maxpain_shift"))
    assert "+3.09%" in _text(cand)


def test_maxpain_only_fires_on_the_round_it_crosses_the_line(cfg: EngineCfg) -> None:
    """评审 S-09：条件持续成立期间不重复报，只在「上一轮未达线、这一轮达线」时出。"""
    rule = cfg.rule("maxpain_shift")
    then = [_stat(NEAR, 10_000.0, 97_000.0)]
    below = _chain([(NEAR, 10_500.0, 97_500.0)], then, T0 - MIN)  # 持仓 +5%、痛点 +0.5%
    above = _chain([(NEAR, 12_000.0, 101_000.0)], then)  # 持仓 +20%、痛点 +4.1%
    crossed = maxpain_shift(above, below, rule)
    assert [c.dedup_key for c in crossed] == [
        f"maxpain_shift:{NEAR}:mp",
        f"maxpain_shift:{NEAR}:oi",
    ]
    still = _chain([(NEAR, 12_100.0, 101_000.0)], [_stat(NEAR, 10_000.0, 97_000.0, 24 * 60 - 1)],
                   T0 + MIN)  # fmt: skip
    assert maxpain_shift(still, above, rule) == []  # 同一次变动，条件仍成立：不再报


def test_maxpain_items_cross_independently(cfg: EngineCfg) -> None:
    rule = cfg.rule("maxpain_shift")
    then = [_stat(NEAR, 10_000.0, 97_000.0)]
    oi_only = _chain([(NEAR, 12_000.0, 97_000.0)], then, T0 - MIN)
    both = _chain([(NEAR, 12_000.0, 101_000.0)], then)
    (cand,) = maxpain_shift(both, oi_only, rule)
    assert cand.dedup_key == f"maxpain_shift:{NEAR}:mp"  # 持仓那一项上一轮就已达线


def test_maxpain_needs_a_previous_round_with_options(cfg: EngineCfg) -> None:
    """没有上一轮、或上一轮没有期权块（刚启动）时无从判断「刚越线」，不出。"""
    rule = cfg.rule("maxpain_shift")
    above = _chain([(NEAR, 12_000.0, 101_000.0)], [_stat(NEAR, 10_000.0, 97_000.0)])
    assert maxpain_shift(above, None, rule) == []
    assert maxpain_shift(above, snapshot(T0 - MIN), rule) == []
    assert maxpain_shift(above, above, rule) == []


def test_new_expiry_reports_once_when_its_reference_first_exists(cfg: EngineCfg) -> None:
    rule = cfg.rule("maxpain_shift")
    # 新挂牌的交割日：上一轮还没有它 24 小时前的参考，这一轮第一次有、且持仓已比那时多 20%
    no_ref = _chain([(FAR, 12_000.0, 100_000.0)], [], T0 - MIN)
    first = _chain([(FAR, 12_000.0, 100_000.0)], [_stat(FAR, 10_000.0, 100_000.0)])
    assert [c.dedup_key for c in maxpain_shift(first, no_ref, rule)] == [f"maxpain_shift:{FAR}:oi"]
    again = _chain([(FAR, 12_600.0, 100_000.0)], [_stat(FAR, 10_400.0, 100_000.0)], T0 + MIN)
    assert maxpain_shift(again, first, rule) == []  # 之后天天增长也只算同一件事


# ---------------------------------------------------------------- data_health
def _down(source: str, minutes: float, ts: int = T0) -> Snapshot:
    return snapshot(ts, health=(health(source, False, ts - round(minutes * MIN)),))


def test_source_down_for_a_while(cfg: EngineCfg) -> None:
    (cand,) = data_health(_down("binance.rest", 6), CALM, cfg.rule("data_health"))
    assert cand.rule_id == "data_health"
    assert cand.dedup_key == "data_health:binance.rest"
    assert (cand.dir, cand.severity) == (0, "info")
    assert "binance.rest" in cand.title
    text = _text(cand)
    assert "6 分钟" in text
    assert "timeout" not in text  # 不转述原始错误文本


def test_down_threshold_is_exclusive(cfg: EngineCfg) -> None:
    rule = cfg.rule("data_health")
    at_limit = snapshot(health=(health("okx.rest", False, T0 - 5 * MIN),))
    past_limit = snapshot(health=(health("okx.rest", False, T0 - 5 * MIN - 1),))
    assert data_health(at_limit, CALM, rule) == []
    assert len(data_health(past_limit, CALM, rule)) == 1


def test_down_threshold_comes_from_the_rule_file(cfg: EngineCfg) -> None:
    patient = with_rule(cfg, "data_health", params={"down_min": 10.0})
    assert data_health(_down("binance.rest", 6), CALM, patient.rule("data_health")) == []


def test_healthy_or_never_started_sources_are_quiet(cfg: EngineCfg) -> None:
    snap = snapshot(
        health=(
            health("binance.rest", True, T0 - 20 * MIN),  # ok=true 以它为准
            health("deribit.rest", False, None),  # 从未成功过：还在启动
            health("bybit.rest", False, T0 - 2 * MIN),  # 断了不到 5 分钟
        )
    )
    assert data_health(snap, CALM, cfg.rule("data_health")) == []
    assert data_health(snapshot(), CALM, cfg.rule("data_health")) == []


def test_each_broken_source_gets_its_own_candidate(cfg: EngineCfg) -> None:
    snap = snapshot(
        health=(
            health("binance.rest", False, T0 - 8 * MIN),
            health("okx.rest", True, T0),
            health("deribit.rest", False, T0 - 3 * H),
        )
    )
    first, second = data_health(snap, CALM, cfg.rule("data_health"))
    assert first.dedup_key == "data_health:binance.rest"
    assert second.dedup_key == "data_health:deribit.rest"
    assert "8 分钟" in _text(first)
    assert "3 小时" in _text(second)


def test_data_health_only_fires_when_the_outage_crosses_the_limit(cfg: EngineCfg) -> None:
    """评审 S-10：由正常变异常超过 5 分钟的那一轮报一次，持续异常期间不重复。"""
    rule = cfg.rule("data_health")
    last_ok = T0 - 6 * MIN
    before = snapshot(T0 - 2 * MIN, health=(health("bybit.ws", False, last_ok),))  # 断了 4 分钟
    crossed = snapshot(T0, health=(health("bybit.ws", False, last_ok),))  # 6 分钟
    (cand,) = data_health(crossed, before, rule)
    assert cand.dedup_key == "data_health:bybit.ws"
    later = snapshot(T0 + 90 * MIN, health=(health("bybit.ws", False, last_ok),))
    assert data_health(later, crossed, rule) == []  # 一个多小时后仍然断着：不再报


def test_data_health_reports_again_after_a_recovery(cfg: EngineCfg) -> None:
    rule = cfg.rule("data_health")
    recovered = snapshot(T0 - MIN, health=(health("bybit.ws", True, T0 - MIN),))
    down_again = snapshot(T0 + 9 * MIN, health=(health("bybit.ws", False, T0 + 2 * MIN),))
    assert len(data_health(down_again, recovered, rule)) == 1


def test_data_health_needs_a_previous_round(cfg: EngineCfg) -> None:
    """没有上一轮（进程刚起）时无从判断「刚越线」，不出。"""
    assert data_health(_down("binance.rest", 6), None, cfg.rule("data_health")) == []


def test_time_spent_asleep_is_not_an_outage(cfg: EngineCfg) -> None:
    """自己睡着没去取不算中断：从恢复运行的那一轮起算，判断与文案同一口径。"""
    rule = cfg.rule("data_health")

    def at(minutes: int) -> Snapshot:
        found = (health("okx.rest", False, T0 - 8 * H),)
        return snapshot(T0 + minutes * MIN, health=found, health_since_ms=T0)

    assert data_health(at(0), snapshot(T0 - 8 * H), rule) == []
    assert data_health(at(5), at(4), rule) == []
    (cand,) = data_health(at(6), at(5), rule)
    assert "已 6 分钟没有成功响应" in _text(cand)
    assert ("已中断", "6 分钟") in cand.kv
    assert data_health(at(7), at(6), rule) == []


def test_a_success_after_the_resume_counts_from_the_success(cfg: EngineCfg) -> None:
    found = (health("okx.rest", False, T0 - 2 * MIN),)
    snap = snapshot(T0, health=found, health_since_ms=T0 - H)
    assert data_health(snap, CALM, cfg.rule("data_health")) == []
