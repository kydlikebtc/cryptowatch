"""HL 类规则：聪明钱动向、大户强平、清算磁力、清算密集位临近。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.sentinel import ChainSnapshot, default_registry
from contract import SmartEvent
from sentinelkit import Candidate, EngineCfg, RuleCfg

from .factories import (
    MIN,
    NOW,
    PRICE,
    H,
    hl_block,
    liq_event,
    magnet,
    smart_event,
    snap,
    wall,
)

PREV = NOW - MIN


def _with(rule: RuleCfg, **params: float) -> RuleCfg:
    return rule.model_copy(update={"params": {**rule.params, **params}})


def _run(
    rule_id: str, now: ChainSnapshot, prev: ChainSnapshot | None, rule: RuleCfg
) -> list[Candidate]:
    return default_registry().get(rule_id).evaluate(now, prev, rule)


# ---------------------------------------------------------------- hl_smart_move
def _smart(
    cfg: EngineCfg, now: list[SmartEvent], before: list[SmartEvent] | None = None
) -> list[Candidate]:
    return _run(
        "hl_smart_move",
        snap(hl=hl_block(smart=now)),
        snap(PREV, hl=hl_block(smart=before or [], now_ms=PREV)),
        cfg.rule("hl_smart_move"),
    )


def test_confirmed_open_by_a_tagged_address(cfg: EngineCfg) -> None:
    event = smart_event()
    [cand] = _smart(cfg, [event])
    assert (cand.dir, cand.severity, cand.price) == (1, "warn", PRICE)
    assert cand.dedup_key == f"hl_smart_move:{event.id}"
    assert cand.title == "HL 常盈利地址开仓（多头）"
    text = " ".join(cand.lines)
    assert event.addr_short in text
    assert "51.50 BTC（$5.0M）" in text
    assert "20 倍" in text
    assert "强平价 92,400" in text
    assert "实验规则" in text


@pytest.mark.parametrize(
    ("overrides", "direction", "title"),
    [
        ({"action": "open", "side": "short"}, -1, "HL 常盈利地址开仓（空头）"),
        ({"action": "flip", "side": "long"}, 1, "HL 常盈利地址反手（转为多头）"),
        ({"action": "flip", "side": "short"}, -1, "HL 常盈利地址反手（转为空头）"),
        ({"action": "close", "side": "long"}, -1, "HL 常盈利地址平仓（多头）"),
        ({"action": "close", "side": "short"}, 1, "HL 常盈利地址平仓（空头）"),
        ({"tag": "weak"}, 1, "HL 常亏损地址开仓（多头）"),
        ({"tag": "weak", "is_whale": True}, 1, "HL 常亏损鲸鱼地址开仓（多头）"),
        ({"tag": "neutral", "is_whale": True}, 1, "HL 鲸鱼地址开仓（多头）"),
        ({"tag": None, "is_whale": True, "d7": None}, 1, "HL 鲸鱼地址开仓（多头）"),
    ],
)
def test_direction_and_title_follow_the_action(
    cfg: EngineCfg, overrides: dict[str, Any], direction: int, title: str
) -> None:
    [cand] = _smart(cfg, [smart_event(**overrides)])
    assert (cand.dir, cand.title) == (direction, title)


@pytest.mark.parametrize(
    "overrides",
    [
        {"action": "add"},
        {"action": "reduce"},
        {"confirmed": False},
        {"delta_usd_m": 0.999},
        {"tag": "mm"},
        {"tag": "neutral"},
    ],
)
def test_moves_that_do_not_qualify_are_ignored(cfg: EngineCfg, overrides: dict[str, Any]) -> None:
    assert _smart(cfg, [smart_event(**overrides)]) == []


def test_threshold_is_inclusive_and_comes_from_the_rule_file(cfg: EngineCfg) -> None:
    assert len(_smart(cfg, [smart_event(delta_usd_m=1.0)])) == 1
    rule = _with(cfg.rule("hl_smart_move"), min_usd=2_300_000)
    now = snap(hl=hl_block(smart=[smart_event(1, delta_usd_m=2.3), smart_event(2, delta_usd_m=2)]))
    [cand] = _run("hl_smart_move", now, snap(PREV), rule)
    assert cand.dedup_key.endswith(smart_event(1).id)


def test_reported_once_when_the_confirmation_arrives(cfg: EngineCfg) -> None:
    pending, done = smart_event(confirmed=False, ts_ms=NOW - 5 * MIN), smart_event()
    done = done.model_copy(update={"ts_ms": NOW - 5 * MIN})
    assert len(_smart(cfg, [done], [pending])) == 1  # 上一轮未确认，这一轮确认
    assert _smart(cfg, [done], [done]) == []


def test_an_old_move_that_reappears_is_not_news(cfg: EngineCfg) -> None:
    """鲸标记在门槛附近抖动、或刚完成画像时，块里会突然冒出几小时前的旧动作。"""
    old = smart_event(ts_ms=NOW - 5 * H, is_whale=True)
    assert _smart(cfg, [old]) == []
    late = smart_event(ts_ms=PREV - 30_000)  # 上一轮计算时还没收到的成交照报
    assert len(_smart(cfg, [late])) == 1


def test_an_earlier_move_does_not_claim_the_polled_position(cfg: EngineCfg) -> None:
    """同一地址连着几个动作时只有最近一个查到了实际仓位；更早的仓位是推算的，不能写成「确认后持有」。"""
    earlier = smart_event(
        side="short", pos_btc=24.5, pos_usd_m=1.21, leverage=None, entry_px=None, liq_px=None
    )
    [cand] = _smart(cfg, [earlier])
    assert cand.lines[1] == (
        "按成交推算，这笔之后约持有空头 24.50 BTC（$1.2M）；其后又有新动作，均价与强平价未查"
    )
    kv = dict(cand.kv)
    assert kv["这笔之后名义额（推算）"] == "$1.2M"
    assert "当前名义额" not in kv
    assert (kv["杠杆"], kv["强平价"]) == ("未查", "未查")


def test_a_polled_position_keeps_the_original_wording(cfg: EngineCfg) -> None:
    [cand] = _smart(cfg, [smart_event(liq_px=None)])
    assert cand.lines[1].startswith("确认后持有多头 51.50 BTC（$5.0M），20 倍杠杆")
    kv = dict(cand.kv)
    assert (kv["当前名义额"], kv["杠杆"], kv["强平价"]) == ("$5.0M", "20 倍", "—")


def test_closed_position_and_missing_details(cfg: EngineCfg) -> None:
    closed = smart_event(
        action="close", pos_btc=0.0, pos_usd_m=0.0, leverage=None, entry_px=None, liq_px=None,
        d7=None,
    )  # fmt: skip
    [cand] = _smart(cfg, [closed])
    # 平仓之后可能又开了新仓，分不出来，所以只说这一笔
    assert cand.lines[1] == "这笔之后已没有 BTC 仓位"
    assert dict(cand.kv)["这笔之后名义额"] == "$0.0M"
    assert "暂缺" in cand.lines[2]
    [cand] = _smart(cfg, [smart_event(liq_px=None)])
    assert "接口没有给出强平价" in cand.lines[1]
    no_rounds = {"pnl_usd": 0.0, "rounds_n": 0, "win_rate_pct": None}
    [cand] = _smart(cfg, [smart_event(d7=no_rounds)])
    assert "没有已平仓的回合" in cand.lines[2]


# ---------------------------------------------------------------- hl_smart_adjust
def _adjust(
    cfg: EngineCfg, now: list[SmartEvent], before: list[SmartEvent] | None = None
) -> list[Candidate]:
    return _run(
        "hl_smart_adjust",
        snap(hl=hl_block(smart=now)),
        snap(PREV, hl=hl_block(smart=before or [], now_ms=PREV)),
        cfg.rule("hl_smart_adjust"),
    )


@pytest.mark.parametrize(
    ("action", "side", "direction", "title"),
    [
        ("add", "long", 1, "HL 常盈利地址加仓（多头）"),
        ("add", "short", -1, "HL 常盈利地址加仓（空头）"),
        ("reduce", "long", -1, "HL 常盈利地址减仓（多头）"),
        ("reduce", "short", 1, "HL 常盈利地址减仓（空头）"),
    ],
)
def test_adjustment_direction_follows_the_trade(
    cfg: EngineCfg, action: str, side: str, direction: int, title: str
) -> None:
    event = smart_event(action=action, side=side)
    [cand] = _adjust(cfg, [event])
    assert (cand.dir, cand.title, cand.severity) == (direction, title, "info")
    assert cand.dedup_key == f"hl_smart_adjust:{event.id}"
    assert "确认后持有" in cand.lines[1]


@pytest.mark.parametrize(
    "overrides",
    [
        {"action": "open"}, {"action": "close"}, {"action": "flip"},
        {"delta_usd_m": 2.999}, {"confirmed": False}, {"tag": "mm"}, {"tag": None},
        {"ts_ms": NOW - 5 * H},
    ],
)  # fmt: skip
def test_adjustments_that_do_not_qualify(cfg: EngineCfg, overrides: dict[str, Any]) -> None:
    assert _adjust(cfg, [smart_event(**{"action": "add", **overrides})]) == []


def test_adjustment_threshold_is_inclusive_and_reported_once(cfg: EngineCfg) -> None:
    event = smart_event(action="add", delta_usd_m=3.0)
    assert len(_adjust(cfg, [event])) == 1
    assert _adjust(cfg, [event], [event]) == []
    pending = event.model_copy(update={"confirmed": False})
    assert len(_adjust(cfg, [event], [pending])) == 1


def test_only_the_largest_adjustment_per_direction_in_one_round(cfg: EngineCfg) -> None:
    """加多 4 与 9、减空 5 都是多方，只留 9；减多 6 是空方，单独一条。"""
    rows = [
        smart_event(1, action="add", delta_usd_m=4.0),
        smart_event(2, action="add", delta_usd_m=9.0),
        smart_event(3, action="reduce", side="short", delta_usd_m=5.0),
        smart_event(4, action="reduce", delta_usd_m=6.0),
    ]
    up, down = _adjust(cfg, rows)
    assert (up.dir, up.dedup_key) == (1, f"hl_smart_adjust:{rows[1].id}")
    assert up.lines[-1] == "同一轮同方向另有 2 笔达到门槛，见动向列表"
    assert (down.dir, down.dedup_key) == (-1, f"hl_smart_adjust:{rows[3].id}")
    assert not any("另有" in line for line in down.lines)
    assert [c.dedup_key for c in _adjust(cfg, rows[::-1])] == [up.dedup_key, down.dedup_key]


# ---------------------------------------------------------------- hl_whale_liq
def _liq(cfg: EngineCfg, *events: Any, before: tuple[Any, ...] = ()) -> list[Candidate]:
    now = snap(hl=hl_block(liqs=events))
    prev = snap(PREV, hl=hl_block(liqs=before, now_ms=PREV))
    return _run("hl_whale_liq", now, prev, cfg.rule("hl_whale_liq"))


def test_whale_liquidation(cfg: EngineCfg) -> None:
    event = liq_event()
    [cand] = _liq(cfg, event)
    assert (cand.dir, cand.severity, cand.price) == (-1, "warn", PRICE)
    assert cand.dedup_key == f"hl_whale_liq:{event.id}"
    assert cand.title == "HL 大户多头被强平 $3.1M"
    assert "96,800" in cand.lines[0]
    assert "-$640K" in cand.lines[1]
    assert "64%" in cand.lines[1]


@pytest.mark.parametrize(
    ("usd_m", "severity"), [(1.0, "warn"), (9.99, "warn"), (10.0, "alert"), (55.0, "alert")]
)
def test_severity_rises_with_size(cfg: EngineCfg, usd_m: float, severity: str) -> None:
    [cand] = _liq(cfg, liq_event(ntl_usd_m=usd_m, side="short"))
    assert (cand.severity, cand.dir) == (severity, 1)


def test_small_or_already_seen_liquidations_are_ignored(cfg: EngineCfg) -> None:
    assert _liq(cfg, liq_event(ntl_usd_m=0.99)) == []
    seen, fresh = liq_event(1), liq_event(2)
    [cand] = _liq(cfg, seen, fresh, before=(seen,))
    assert cand.dedup_key.endswith(fresh.id)


def test_steps_of_one_liquidation_are_reported_apart_but_tied_together(cfg: EngineCfg) -> None:
    """同一地址一小时内的几步各出一条，每条都写明一共几次、合计多少。"""
    small = liq_event(1, ts_ms=NOW - 3 * MIN, ntl_usd_m=0.62)
    first = liq_event(1, ts_ms=NOW - 2 * MIN, ntl_usd_m=1.3)
    second = liq_event(1, ts_ms=NOW - MIN, ntl_usd_m=2.5)
    cands = _liq(cfg, first, second, before=(small,))
    assert len(cands) == 2
    assert {c.lines[-1] for c in cands} == {
        "大仓位常分几步强平：这个地址前后 1 小时内已确认 2 次，合计 $3.8M"
    }
    cands = _liq(cfg, small, first, second, before=(small,))
    assert len(cands) == 2  # 不到门槛的一步不单独出，但计入合计
    assert {c.lines[-1] for c in cands} == {
        "大仓位常分几步强平：这个地址前后 1 小时内已确认 3 次，合计 $4.4M"
    }


@pytest.mark.parametrize(
    "other",
    [
        liq_event(2, ts_ms=NOW - 2 * MIN),  # 别的地址
        liq_event(1, ts_ms=NOW - MIN - H - 1),  # 一小时以前
        liq_event(1, ts_ms=NOW - 2 * MIN, side="short"),  # 反方向，不是同一次
    ],
)
def test_unrelated_liquidations_are_not_called_steps(cfg: EngineCfg, other: Any) -> None:
    event = liq_event(1, ts_ms=NOW - MIN)
    [cand] = _liq(cfg, event, other, before=(other,))
    assert len(cand.lines) == 2


def test_a_step_exactly_an_hour_apart_still_counts(cfg: EngineCfg) -> None:
    event, other = liq_event(1, ts_ms=NOW - MIN), liq_event(1, ts_ms=NOW - MIN - H)
    [cand] = _liq(cfg, event, other, before=(other,))
    assert "已确认 2 次，合计 $6.2M" in cand.lines[-1]


def test_the_time_shown_is_when_it_was_found(cfg: EngineCfg) -> None:
    [cand] = _liq(cfg, liq_event())
    kv = dict(cand.kv)
    assert "发现时刻" in kv
    assert "发生时刻" not in kv


def test_liquidation_without_loss_details(cfg: EngineCfg) -> None:
    bare_event = liq_event(
        method=None, closed_pnl_usd=None, prev_account_value_usd=None, damage_pct=None
    )
    [cand] = _liq(cfg, bare_event)
    assert "暂缺" in cand.lines[1]
    [cand] = _liq(cfg, liq_event(damage_pct=None))
    assert "-$640K" in cand.lines[1]


# ---------------------------------------------------------------- hl_liq_magnet
def _magnet_round(now_ms: int, label: str | None, rounds: int) -> ChainSnapshot:
    mag = None if label is None else magnet(label)
    return snap(now_ms, hl=hl_block(mag=mag, now_ms=now_ms), magnet_label_rounds=rounds)


@pytest.mark.parametrize(
    ("label", "direction", "title"),
    [
        ("up", 1, "HL 清算磁力偏向上方"),
        ("down", -1, "HL 清算磁力偏向下方"),
        ("balanced", 0, "HL 清算磁力上下平衡"),
    ],
)
def test_magnet_label_held_for_enough_rounds(
    cfg: EngineCfg, label: str, direction: int, title: str
) -> None:
    now, prev = _magnet_round(NOW, label, 3), _magnet_round(PREV, label, 2)
    [cand] = _run("hl_liq_magnet", now, prev, cfg.rule("hl_liq_magnet"))
    assert (cand.dir, cand.title, cand.severity) == (direction, title, "info")
    assert cand.dedup_key == f"hl_liq_magnet:{label}"
    assert "$140.0M" in cand.lines[0]
    assert "$60.0M" in cand.lines[0]
    assert "连续 3 轮" in cand.lines[1]


@pytest.mark.parametrize(
    ("now", "prev"),
    [
        (("up", 2), ("up", 1)),  # 还没站稳
        (("up", 4), ("up", 3)),  # 已经报过
        (("up", 1), ("balanced", 90)),  # 刚变
        ((None, 0), ("up", 90)),  # 磁力没了不是标签变化
    ],
)
def test_magnet_stays_quiet(
    cfg: EngineCfg, now: tuple[str | None, int], prev: tuple[str | None, int]
) -> None:
    found = _run(
        "hl_liq_magnet",
        _magnet_round(NOW, *now),
        _magnet_round(PREV, *prev),
        cfg.rule("hl_liq_magnet"),
    )
    assert found == []


def test_magnet_with_one_round_configured_reports_direct_reversals(cfg: EngineCfg) -> None:
    rule = _with(cfg.rule("hl_liq_magnet"), rounds=1)
    [cand] = _run(
        "hl_liq_magnet", _magnet_round(NOW, "down", 1), _magnet_round(PREV, "up", 50), rule
    )
    assert cand.dedup_key == "hl_liq_magnet:down"


def test_magnet_without_heaviest_bins(cfg: EngineCfg) -> None:
    mag = magnet(up_px=None, dn_px=None)
    now = replace(_magnet_round(NOW, "up", 3), hl=hl_block(mag=mag))
    [cand] = _run("hl_liq_magnet", now, _magnet_round(PREV, "up", 2), cfg.rule("hl_liq_magnet"))
    assert "上方 —" in cand.lines[1]


# ---------------------------------------------------------------- hl_liq_wall_near
def _walls(
    cfg: EngineCfg, *bins: Any, price: float | None = PRICE, **params: float
) -> list[Candidate]:
    rule = _with(cfg.rule("hl_liq_wall_near"), **params)
    return _run("hl_liq_wall_near", snap(hl=hl_block(price=price, bins=bins)), None, rule)


def test_wall_above_is_near(cfg: EngineCfg) -> None:
    [cand] = _walls(cfg, wall(97_500, short_m=45.2), wall(99_000, short_m=80))
    assert (cand.dir, cand.severity, cand.price) == (1, "warn", PRICE)
    assert cand.dedup_key == "hl_liq_wall_near:short:97500"
    assert cand.title == "HL 清算密集位临近：上方 97,500"
    assert "97,500 – 97,750" in cand.lines[0]
    assert "$45.2M" in cand.lines[0]
    assert "第 2 大" in cand.lines[0]
    assert "0.41%" in cand.lines[1]


def test_wall_below_is_measured_from_its_upper_edge(cfg: EngineCfg) -> None:
    [cand] = _walls(cfg, wall(96_500, long_m=30))  # 上沿 96,750，距离 0.36%
    assert (cand.dir, cand.dedup_key) == (-1, "hl_liq_wall_near:long:96500")
    assert "0.36%" in cand.lines[1]


def test_price_inside_the_wall(cfg: EngineCfg) -> None:
    found = _walls(cfg, wall(97_000, long_m=25, short_m=22))
    assert [c.dedup_key for c in found] == [
        "hl_liq_wall_near:long:97000",
        "hl_liq_wall_near:short:97000",
    ]
    assert all("现价已到该档" in c.lines[1] for c in found)


@pytest.mark.parametrize(
    "bins",
    [
        (wall(97_750, short_m=90),),  # 0.67%，不够近
        (wall(97_500, short_m=19.9),),  # 不够大
        (wall(96_000, short_m=90),),  # 落在错误一侧的空头档
        (wall(98_000, long_m=90),),  # 落在错误一侧的多头档
    ],
)
def test_walls_that_do_not_count(cfg: EngineCfg, bins: tuple[Any, ...]) -> None:
    assert _walls(cfg, *bins) == []


def test_distance_limit_is_exclusive(cfg: EngineCfg) -> None:
    at_limit = wall(100_500, short_m=50)
    assert _walls(cfg, at_limit, price=100_000.0) == []
    assert len(_walls(cfg, at_limit, price=100_001.0)) == 1


def test_only_the_largest_walls_of_each_side_count(cfg: EngineCfg) -> None:
    far = [wall(98_000 + 250 * i, short_m=50 + i) for i in range(3)]
    near = wall(97_250, short_m=40)
    assert _walls(cfg, near, *far) == []
    assert len(_walls(cfg, near, *far, top_n=4)) == 1
    assert len(_walls(cfg, near, *far[:2])) == 1


def test_walls_need_a_price(cfg: EngineCfg) -> None:
    assert _walls(cfg, wall(97_250, short_m=40), price=None) == []
