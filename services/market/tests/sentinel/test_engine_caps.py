"""引擎限量与冷却的口径（评审 S-01 / S-08）。

- 滚动一小时上限按严重度分层：某一级的候选只和「近一小时内同级及更高级」的事件抢名额，
  低级别的事件占不掉高级别的额度；
- 规则冷却按「规则 + 方向」计：同一规则反方向的事件不被上一条的冷却吞掉。
"""

from __future__ import annotations

from market.sentinel.engine import run
from market.sentinel.types import EngineCfg

from .factories import T0, candidate, event, with_limits, with_rule

NOW = T0 + 50 * 60_000
MIN = 60_000


def _hour_of(cfg: EngineCfg, severity: str, count: int | None = None) -> list:  # type: ignore[type-arg]
    n = cfg.engine.max_per_hour if count is None else count
    return [
        event("maxpain_shift", f"old{i}", NOW - 5 * MIN - i, severity=severity)  # type: ignore[arg-type]
        for i in range(n)
    ]


# ---------------------------------------------------------------- 每小时上限分层（S-01）
def test_alert_is_not_crowded_out_by_an_hour_full_of_info(cfg: EngineCfg) -> None:
    full = _hour_of(cfg, "info")
    assert len(full) == cfg.engine.max_per_hour
    cand = candidate("box_breakout", "4h:100:up", severity="alert")
    events = run([cand], full, NOW, cfg)
    assert [e.dedup_key for e in events] == ["box_breakout:4h:100:up"]


def test_warn_is_not_crowded_out_by_info_either(cfg: EngineCfg) -> None:
    cand = candidate("breakout_failed", "4h:100", severity="warn")
    assert len(run([cand], _hour_of(cfg, "info"), NOW, cfg)) == 1


def test_info_is_still_capped_by_everything_in_the_hour(cfg: EngineCfg) -> None:
    cand = candidate("new_trap", "a", severity="info")
    assert run([cand], _hour_of(cfg, "info"), NOW, cfg) == []
    assert run([cand], _hour_of(cfg, "warn"), NOW, cfg) == []
    assert len(run([cand], _hour_of(cfg, "info", cfg.engine.max_per_hour - 1), NOW, cfg)) == 1


def test_each_severity_has_its_own_ceiling(cfg: EngineCfg) -> None:
    alert = candidate("box_breakout", "4h:100:up", severity="alert")
    warn = candidate("breakout_failed", "4h:100", severity="warn")
    # 一小时内已有满额的 alert：alert 与 warn 都没有名额了
    assert run([alert, warn], _hour_of(cfg, "alert"), NOW, cfg) == []
    # 满额的 warn：warn 没有名额，alert 仍然放行
    events = run([alert, warn], _hour_of(cfg, "warn"), NOW, cfg)
    assert [e.severity for e in events] == ["alert"]


def test_events_kept_this_round_count_against_lower_severities(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=8, max_per_hour=3)
    recent = _hour_of(tight, "info", 1)
    cands = [
        candidate("new_trap", "i1", severity="info"),
        candidate("trap_state", "a1", severity="alert"),
        candidate("cvd_divergence", "w1", severity="warn"),
        candidate("new_trap", "i2", severity="info"),
    ]
    events = run(cands, recent, NOW, tight)
    # alert、warn 各占一个名额；info 这一级已有 1（旧）+ 2（本轮更高级）= 3，满了
    assert [e.dedup_key for e in events] == ["trap_state:a1", "cvd_divergence:w1"]


def test_round_cap_still_applies_on_top(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=2, max_per_hour=30)
    cands = [candidate("new_trap", f"k{i}", severity="alert") for i in range(3)]
    assert [e.dedup_key for e in run(cands, [], NOW, tight)] == ["new_trap:k0", "new_trap:k1"]


# ---------------------------------------------------------------- 冷却按方向（S-08）
def test_cooldown_does_not_swallow_the_opposite_direction(cfg: EngineCfg) -> None:
    cooled = with_rule(cfg, "liq_burst", cooldown_s=900, dedup_s=900)
    long_side = event("liq_burst", "long:1", NOW - 6 * MIN, severity="alert", direction=-1)
    short = candidate("liq_burst", "short:2", severity="alert", direction=1)
    events = run([short], [long_side], NOW, cooled)
    assert [e.dedup_key for e in events] == ["liq_burst:short:2"]


def test_cooldown_still_holds_back_the_same_direction(cfg: EngineCfg) -> None:
    cooled = with_rule(cfg, "liq_burst", cooldown_s=900, dedup_s=900)
    long_side = event("liq_burst", "long:1", NOW - 6 * MIN, severity="alert", direction=-1)
    again = candidate("liq_burst", "long:2", severity="alert", direction=-1)
    assert run([again], [long_side], NOW, cooled) == []
    later = run([again], [long_side], NOW + 9 * MIN, cooled)  # 冷却 15 分钟，恰好到点放行
    assert [e.dedup_key for e in later] == ["liq_burst:long:2"]
