"""持仓类规则：新套单、套单状态变化、CVD 背离出现与改判。"""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

import pytest

from market.domain_p2 import Divergence, DivergenceVerdict, Trap, TrapSide, TrapStatus
from market.sentinel.rules.positioning import (
    cvd_divergence,
    divergence_confirmed,
    new_trap,
    trap_state,
)
from market.sentinel.types import DATA_KINDS, Candidate, DataKind, EngineCfg, Snapshot

from .factories import MIN, T0, H, divergence, snapshot, trap

ZONE = "96,800 – 97,300"


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


def _before(
    *,
    traps: tuple[Trap, ...] = (),
    divergences: tuple[Divergence, ...] = (),
    available: frozenset[DataKind] = DATA_KINDS,
) -> Snapshot:
    """上一轮（一分钟前）的快照。"""
    return snapshot(T0 - MIN, available=available, traps=traps, divergences=divergences)


# ---------------------------------------------------------------- new_trap
def test_new_long_trap(cfg: EngineCfg) -> None:
    fresh = trap("long")
    (cand,) = new_trap(snapshot(traps=(fresh,)), _before(), cfg.rule("new_trap"))
    assert cand.rule_id == "new_trap"
    assert cand.dedup_key == f"new_trap:{fresh.key}"
    assert (cand.dir, cand.severity) == (1, "info")
    assert "币安" in cand.title
    assert "多单" in cand.title
    text = _text(cand)
    for part in (ZONE, "+1,850 BTC", "1,200 BTC", "1.54 倍", "+420 BTC"):
        assert part in text, part  # 成本区、OI 增量、分位阈值、增量 ÷ 阈值、主动净量


def test_a_trap_judged_from_partial_flow_states_its_coverage(cfg: EngineCfg) -> None:
    fresh = replace(trap("long", venue="bybit"), flow_coverage=238 / 240)
    (cand,) = new_trap(snapshot(traps=(fresh,)), _before(), cfg.rule("new_trap"))
    assert dict(cand.kv)["买卖量覆盖率"] == "99.2%"
    (plain,) = new_trap(snapshot(traps=(trap("long"),)), _before(), cfg.rule("new_trap"))
    assert "买卖量覆盖率" not in dict(plain.kv)  # 齐全的不写，文案与以前一样


def test_new_short_trap_points_down(cfg: EngineCfg) -> None:
    fresh = trap("short", venue="bybit")
    (cand,) = new_trap(snapshot(traps=(fresh,)), _before(), cfg.rule("new_trap"))
    assert cand.dir == -1
    assert "Bybit" in cand.title
    assert "空单" in cand.title
    assert "-420 BTC" in _text(cand)


def test_only_unseen_trap_keys_are_reported(cfg: EngineCfg) -> None:
    known, fresh = trap("long", entry_ms=T0 - 12 * H), trap("short", entry_ms=T0 - 4 * H)
    rule = cfg.rule("new_trap")
    assert new_trap(snapshot(traps=(known,)), _before(traps=(known,)), rule) == []
    (cand,) = new_trap(snapshot(traps=(known, fresh)), _before(traps=(known,)), rule)
    assert cand.dedup_key == f"new_trap:{fresh.key}"


def test_trap_first_seen_past_the_cost_zone_is_still_announced(cfg: EngineCfg) -> None:
    late = trap("long", status="trapped")
    (cand,) = new_trap(snapshot(traps=(late,)), _before(), cfg.rule("new_trap"))
    assert cand.dedup_key == f"new_trap:{late.key}"
    assert "被套" in _text(cand)


def test_archived_trap_is_not_announced(cfg: EngineCfg) -> None:
    old = trap("long", status="archived")
    assert new_trap(snapshot(traps=(old,)), _before(), cfg.rule("new_trap")) == []


@pytest.mark.parametrize("rule_id", ["new_trap", "trap_state"])
def test_trap_rules_need_a_trustworthy_previous_round(cfg: EngineCfg, rule_id: str) -> None:
    rule = {"new_trap": new_trap, "trap_state": trap_state}[rule_id]
    now = snapshot(traps=(trap("long", status="trapped"),))
    blind = _before(available=DATA_KINDS - {"traps"})
    assert rule(now, None, cfg.rule(rule_id)) == []  # 重启后的存量不算新事件
    assert rule(now, blind, cfg.rule(rule_id)) == []  # 上一轮没有套单数据，无从比较


# ---------------------------------------------------------------- trap_state
@pytest.mark.parametrize(
    ("side", "status", "direction", "word"),
    [
        ("long", "tentative", -1, "疑似被套"),
        ("long", "trapped", -1, "被套"),
        ("long", "in_profit", 1, "浮盈"),
        ("short", "tentative", 1, "疑似被套"),
        ("short", "trapped", 1, "被套"),
        ("short", "in_profit", -1, "浮盈"),
    ],
)
def test_trap_leaving_its_cost_zone(
    cfg: EngineCfg, side: TrapSide, status: TrapStatus, direction: int, word: str
) -> None:
    before, after = trap(side), trap(side, status=status)
    (cand,) = trap_state(snapshot(traps=(after,)), _before(traps=(before,)), cfg.rule("trap_state"))
    assert cand.rule_id == "trap_state"
    assert cand.dedup_key == f"trap_state:{after.key}:{status}"
    assert (cand.dir, cand.severity) == (direction, "warn")
    assert word in cand.title
    assert ("多单" if side == "long" else "空单") in cand.title
    text = _text(cand)
    assert ZONE in text
    assert "成本区内" in text  # 上一个状态


def test_tentative_then_trapped_is_a_second_event(cfg: EngineCfg) -> None:
    before, after = trap("long", status="tentative"), trap("long", status="trapped")
    (cand,) = trap_state(snapshot(traps=(after,)), _before(traps=(before,)), cfg.rule("trap_state"))
    assert cand.dedup_key == f"trap_state:{after.key}:trapped"
    assert "疑似被套" in _text(cand)


def test_tentative_reads_as_unconfirmed(cfg: EngineCfg) -> None:
    after = trap("long", status="tentative")
    (cand,) = trap_state(
        snapshot(traps=(after,)), _before(traps=(trap("long"),)), cfg.rule("trap_state")
    )
    assert "待定" in _text(cand)


@pytest.mark.parametrize("status", ["open", "tentative", "trapped", "in_profit", "archived"])
def test_unchanged_trap_status_is_quiet(cfg: EngineCfg, status: TrapStatus) -> None:
    same = trap("long", status=status)
    got = trap_state(snapshot(traps=(same,)), _before(traps=(same,)), cfg.rule("trap_state"))
    assert got == []


@pytest.mark.parametrize(
    ("was", "now"), [("trapped", "archived"), ("open", "archived"), ("tentative", "open")]
)
def test_archiving_or_returning_to_the_zone_is_not_an_event(
    cfg: EngineCfg, was: TrapStatus, now: TrapStatus
) -> None:
    got = trap_state(
        snapshot(traps=(trap("long", status=now),)),
        _before(traps=(trap("long", status=was),)),
        cfg.rule("trap_state"),
    )
    assert got == []


def test_trap_first_seen_past_the_zone_counts_as_a_change_from_open(cfg: EngineCfg) -> None:
    late = trap("short", status="in_profit")
    now, prev = snapshot(traps=(late,)), _before()
    (state,) = trap_state(now, prev, cfg.rule("trap_state"))
    assert state.dedup_key == f"trap_state:{late.key}:in_profit"
    assert len(new_trap(now, prev, cfg.rule("new_trap"))) == 1


def test_spot_follow_through_is_shown_once_known(cfg: EngineCfg) -> None:
    rule, prev = cfg.rule("trap_state"), _before(traps=(trap("long"),))
    graded = trap("long", status="trapped", strength="strong", strength_ratio=1.8)
    (cand,) = trap_state(snapshot(traps=(graded,)), prev, rule)
    assert "1.80" in _text(cand)
    (plain,) = trap_state(snapshot(traps=(trap("long", status="trapped"),)), prev, rule)
    assert "1.80" not in _text(plain)
    assert len(plain.lines) < len(cand.lines)


def test_several_traps_keep_their_order(cfg: EngineCfg) -> None:
    first = trap("long", entry_ms=T0 - 12 * H, status="trapped")
    second = trap("short", venue="bybit", entry_ms=T0 - 8 * H, status="in_profit")
    prev = _before(traps=(replace(first, status="open"), replace(second, status="open")))
    got = trap_state(snapshot(traps=(first, second)), prev, cfg.rule("trap_state"))
    assert [c.dedup_key for c in got] == [
        f"trap_state:{first.key}:trapped",
        f"trap_state:{second.key}:in_profit",
    ]


# ---------------------------------------------------------------- cvd_divergence
def test_new_bearish_divergence(cfg: EngineCfg) -> None:
    div = divergence("bearish")
    (cand,) = cvd_divergence(snapshot(divergences=(div,)), _before(), cfg.rule("cvd_divergence"))
    assert cand.rule_id == "cvd_divergence"
    assert cand.dedup_key == f"cvd_divergence:{div.key}"
    assert (cand.dir, cand.severity) == (-1, "warn")
    assert "看跌背离" in cand.title
    text = _text(cand)
    for part in ("98,100", "97,600", "+90.00 BTC", "+150 BTC", "1.30 倍"):
        assert part in text, part  # 新旧极值价、两处 CVD、量能


def test_new_bullish_divergence_points_up(cfg: EngineCfg) -> None:
    div = divergence("bullish")
    (cand,) = cvd_divergence(snapshot(divergences=(div,)), _before(), cfg.rule("cvd_divergence"))
    assert cand.dir == 1
    assert "看涨背离" in cand.title


def test_thin_divergence_is_flagged_as_likely_false(cfg: EngineCfg) -> None:
    rule = cfg.rule("cvd_divergence")
    thin = divergence(verdict="tentative", vol_rel=0.6)
    (cand,) = cvd_divergence(snapshot(divergences=(thin,)), _before(), rule)
    text = _text(cand)
    assert "缩量" in text
    assert "先按假信号对待" in text
    assert "0.60 倍" in text
    (normal,) = cvd_divergence(snapshot(divergences=(divergence(),)), _before(), rule)
    assert "先按假信号对待" not in _text(normal)


def test_divergence_without_volume_baseline(cfg: EngineCfg) -> None:
    div = divergence(vol_rel=None)
    (cand,) = cvd_divergence(snapshot(divergences=(div,)), _before(), cfg.rule("cvd_divergence"))
    assert "积累中" in _text(cand)


def test_known_divergence_is_not_announced_again(cfg: EngineCfg) -> None:
    known, fresh = divergence(second_ms=T0 - 9 * H), divergence("bullish", second_ms=T0 - H)
    rule = cfg.rule("cvd_divergence")
    assert cvd_divergence(snapshot(divergences=(known,)), _before(divergences=(known,)), rule) == []
    (cand,) = cvd_divergence(
        snapshot(divergences=(known, fresh)), _before(divergences=(known,)), rule
    )
    assert cand.dedup_key == f"cvd_divergence:{fresh.key}"


def test_divergence_first_seen_already_judged(cfg: EngineCfg) -> None:
    rule = cfg.rule("cvd_divergence")
    done = divergence(verdict="confirmed")
    assert len(cvd_divergence(snapshot(divergences=(done,)), _before(), rule)) == 1
    gone = divergence(verdict="expired")
    assert cvd_divergence(snapshot(divergences=(gone,)), _before(), rule) == []


@pytest.mark.parametrize("rule_id", ["cvd_divergence", "divergence_confirmed"])
def test_divergence_rules_need_a_trustworthy_previous_round(cfg: EngineCfg, rule_id: str) -> None:
    rule = {"cvd_divergence": cvd_divergence, "divergence_confirmed": divergence_confirmed}[rule_id]
    now = snapshot(divergences=(divergence(verdict="confirmed"),))
    blind = _before(available=DATA_KINDS - {"structure"})
    assert rule(now, None, cfg.rule(rule_id)) == []
    assert rule(now, blind, cfg.rule(rule_id)) == []


# ---------------------------------------------------------------- divergence_confirmed
@pytest.mark.parametrize("was", ["tentative", "pending"])
@pytest.mark.parametrize(("kind", "direction"), [("bearish", -1), ("bullish", 1)])
def test_divergence_confirmed(
    cfg: EngineCfg, was: DivergenceVerdict, kind: Literal["bearish", "bullish"], direction: int
) -> None:
    before = divergence(kind, verdict=was)
    after = replace(before, verdict="confirmed", verdict_ms=before.detected_ms + 3 * H)
    (cand,) = divergence_confirmed(
        snapshot(T0 + 3 * H, divergences=(after,)),
        snapshot(T0 + 3 * H - MIN, divergences=(before,)),
        cfg.rule("divergence_confirmed"),
    )
    assert cand.rule_id == "divergence_confirmed"
    assert cand.dedup_key == f"divergence_confirmed:{after.key}:confirmed"
    assert (cand.dir, cand.severity) == (direction, "warn")
    assert "已确认" in cand.title
    text = _text(cand)
    assert "3 小时" in text
    assert "98,100" in text


def test_divergence_expiry_is_informational_and_neutral(cfg: EngineCfg) -> None:
    before = divergence(verdict="pending")
    after = replace(before, verdict="expired", verdict_ms=before.expires_ms)
    (cand,) = divergence_confirmed(
        snapshot(T0 + 6 * H, divergences=(after,)),
        snapshot(T0 + 6 * H - MIN, divergences=(before,)),
        cfg.rule("divergence_confirmed"),
    )
    assert cand.dedup_key == f"divergence_confirmed:{after.key}:expired"
    assert (cand.dir, cand.severity) == (0, "info")
    assert "已失效" in cand.title


@pytest.mark.parametrize("verdict", ["tentative", "pending", "confirmed", "expired"])
def test_unchanged_verdict_is_quiet(cfg: EngineCfg, verdict: DivergenceVerdict) -> None:
    same = divergence(verdict=verdict)
    got = divergence_confirmed(
        snapshot(divergences=(same,)),
        _before(divergences=(same,)),
        cfg.rule("divergence_confirmed"),
    )
    assert got == []


def test_tentative_to_pending_is_not_a_judgement(cfg: EngineCfg) -> None:
    got = divergence_confirmed(
        snapshot(divergences=(divergence(verdict="pending"),)),
        _before(divergences=(divergence(verdict="tentative"),)),
        cfg.rule("divergence_confirmed"),
    )
    assert got == []


def test_divergence_first_seen_confirmed_or_expired(cfg: EngineCfg) -> None:
    rule = cfg.rule("divergence_confirmed")
    done = divergence(verdict="confirmed")
    (cand,) = divergence_confirmed(snapshot(divergences=(done,)), _before(), rule)
    assert cand.dedup_key == f"divergence_confirmed:{done.key}:confirmed"
    gone = divergence(verdict="expired")  # 从没报过出现，也就不必报失效
    assert divergence_confirmed(snapshot(divergences=(gone,)), _before(), rule) == []


def test_new_trap_without_a_threshold_skips_the_multiple(cfg: EngineCfg) -> None:
    odd = replace(trap("long"), oi_p90_base=0.0)
    (cand,) = new_trap(snapshot(traps=(odd,)), _before(), cfg.rule("new_trap"))
    assert "+1,850 BTC" in cand.lines[0]
    assert "倍" not in cand.lines[0]


def test_trap_state_without_a_price_omits_it(cfg: EngineCfg) -> None:
    after = trap("long", status="trapped")
    now = snapshot(price=None, traps=(after,))
    (cand,) = trap_state(now, _before(traps=(trap("long"),)), cfg.rule("trap_state"))
    assert cand.price is None
    assert "现价" not in _text(cand)
    assert ZONE in _text(cand)
