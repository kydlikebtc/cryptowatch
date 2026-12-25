"""结构类规则之二：波段阶段切换、拐点确认。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from contract import PhaseCode, PivotContext, PivotPoint, WaveInfo, WaveSegment
from market.sentinel.rules.structure import pivot_confirmed, wave_phase
from market.sentinel.types import Candidate, EngineCfg, Snapshot

from .factories import (
    T0,
    H,
    box,
    breakout,
    broken,
    pivot,
    pivots_block,
    range_block,
    segment,
    snapshot,
    wave,
)

ENDED = T0 - 4 * H


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


def _wave_snap(info: WaveInfo, ts: int = T0) -> Snapshot:
    four = box() if info.breakout is None else broken(info.breakout)
    return snapshot(ts, range_block=range_block(four, wave_info=info))


def _history(last: PhaseCode, direction: int = 0) -> tuple[WaveSegment, ...]:
    return (
        segment("target", T0 - 90 * H, T0 - 60 * H, 1),
        segment(last, T0 - 30 * H, ENDED, direction, change_pct=0.35),
    )


# ---------------------------------------------------------------- wave_phase
def test_forming_to_mature(cfg: EngineCfg) -> None:
    prev = _wave_snap(wave("forming"))
    now = _wave_snap(wave("mature", history=_history("forming")), ts=T0 + 60_000)
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.rule_id == "wave_phase"
    assert cand.dedup_key == f"wave_phase:mature:{ENDED}"
    assert (cand.dir, cand.severity) == (0, "info")
    assert "箱体成熟" in cand.title
    text = _text(cand)
    assert "箱体形成中" in text  # 上一阶段
    assert "26 小时" in text  # 上一阶段持续时长
    for number in ("96,000", "98,000", "98,500", "95,500"):
        assert number in text, number


def test_entering_breakout_carries_the_breakout_direction(cfg: EngineCfg) -> None:
    brk = breakout(-1, age_h=0.5, ext_w=0.31)
    prev = _wave_snap(wave("mature"))
    now = _wave_snap(wave("breakout", direction=-1, brk=brk, history=_history("mature")))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key == f"wave_phase:breakout:{ENDED}"
    assert cand.dir == -1
    text = _text(cand)
    assert "向下" in text
    assert "0.31" in text


def test_failed_phase_points_against_the_breakout(cfg: EngineCfg) -> None:
    brk = breakout(1, failed=True)
    prev = _wave_snap(wave("breakout", direction=1, brk=breakout(1)))
    now = _wave_snap(wave("failed", direction=1, brk=brk, history=_history("breakout", 1)))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key == f"wave_phase:failed:{ENDED}"
    assert cand.dir == -1
    assert "破位失败" in cand.title


def test_entering_the_idle_phase(cfg: EngineCfg) -> None:
    prev = _wave_snap(wave("target", direction=1, brk=breakout(1, tp1_hit=True)))
    idle = wave(None, history=_history("target", 1))
    now = snapshot(T0, range_block=range_block(broken(None), wave_info=idle))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key == f"wave_phase:idle:{ENDED}"
    assert cand.dir == 0
    assert "等待新箱体" in cand.title


def test_leaving_the_idle_phase(cfg: EngineCfg) -> None:
    history = _history("target", 1)
    prev = snapshot(
        T0, range_block=range_block(broken(None), wave_info=wave(None, history=history))
    )
    now = _wave_snap(wave("forming", history=history))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key == f"wave_phase:forming:{ENDED}"
    assert "箱体形成中" in cand.title
    assert "等待新箱体" in _text(cand)


def test_without_history_the_key_uses_the_4h_bucket(cfg: EngineCfg) -> None:
    prev = _wave_snap(wave(None, with_range=False), ts=T0 + 4 * H + 30 * 60_000)
    now = _wave_snap(wave("forming"), ts=T0 + 4 * H + 90 * 60_000)
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key == f"wave_phase:forming:{T0 + 4 * H}"


def test_same_key_every_round_while_the_phase_lasts(cfg: EngineCfg) -> None:
    """阶段不变不出候选；切换那一轮的键只取决于「进入时刻」，与轮次时刻无关。"""
    rule = cfg.rule("wave_phase")
    mature = wave("mature", history=_history("forming"))
    assert wave_phase(_wave_snap(mature, T0 + 60_000), _wave_snap(mature), rule) == []
    early = wave_phase(_wave_snap(mature, T0), _wave_snap(wave("forming")), rule)
    late = wave_phase(_wave_snap(mature, T0 + 3 * H), _wave_snap(wave("forming")), rule)
    assert [c.dedup_key for c in early] == [c.dedup_key for c in late]


def test_wave_needs_both_snapshots(cfg: EngineCfg) -> None:
    rule = cfg.rule("wave_phase")
    now = _wave_snap(wave("mature"))
    assert wave_phase(now, None, rule) == []
    assert wave_phase(now, snapshot(range_block=None), rule) == []
    assert wave_phase(snapshot(range_block=None), now, rule) == []


def test_wave_text_describes_without_instructing(cfg: EngineCfg) -> None:
    brk = breakout(1, age_h=9.0, ext_w=0.6)
    prev = _wave_snap(wave("breakout", direction=1, brk=breakout(1, age_h=7.9)))
    tip = "顺势持有并上移保护"  # 结构规则里的阶段提示带操作口吻，哨兵文案不转述它
    now = _wave_snap(
        wave("expansion", direction=1, brk=brk, tip=tip, history=_history("breakout", 1))
    )
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    text = _text(cand)
    assert tip not in text
    for word in ("买入", "卖出", "做多", "做空", "持有", "兑现", "跟进", "止损", "加仓"):
        assert word not in text, word


# ---------------------------------------------------------------- pivot_confirmed
OLD = pivot("low", 94_200.0, T0 - 200 * H, swing_pct=None, swing_atr=None)
NEW_HIGH = pivot("high", 98_880.0, T0 - 20 * H, T0 - 4 * H, swing_pct=4.97, swing_atr=5.85)


def _pivot_snap(ts: int = T0, **levels: Sequence[PivotPoint]) -> Snapshot:
    return snapshot(ts, range_block=range_block(), pivots=pivots_block(**levels))


def test_new_small_high_pivot(cfg: EngineCfg) -> None:
    prev, now = _pivot_snap(small=[OLD]), _pivot_snap(T0 + 60_000, small=[OLD, NEW_HIGH])
    (cand,) = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    assert cand.rule_id == "pivot_confirmed"
    assert cand.dedup_key == f"pivot_confirmed:small:high:{T0 - 20 * H}"
    assert (cand.dir, cand.severity) == (-1, "warn")
    assert "小级别" in cand.title
    assert "高点" in cand.title
    text = _text(cand)
    for part in ("98,880", "4H", "2.0", "+4.97%", "5.85"):
        assert part in text, part


def test_the_age_is_told_by_the_bar_that_holds_the_extreme(cfg: EngineCfg) -> None:
    """`extreme_ms` 是所在 K 线的开盘时刻：只能说那根 K 线何时开始，不能说成极值何时出现。"""
    top = pivot("high", 99_900.0, T0 - 400 * H, T0 - 300 * H, swing_pct=None, swing_atr=None)
    low = pivot("low", 93_100.0, T0 - 216 * H, T0)
    prev = _pivot_snap(small=[OLD], mid=[top])
    now = _pivot_snap(small=[OLD, NEW_HIGH], mid=[top, low])
    small, mid = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    assert "极值所在的 4H K 线始于 20 小时前，确认于 4 小时前" in small.lines
    assert "极值所在的日线 K 线始于 9.0 天前，确认于 0 小时前" in mid.lines
    assert "极值出现在" not in _text(small) + _text(mid)


def test_new_low_pivot_points_up(cfg: EngineCfg) -> None:
    low = pivot("low", 93_100.0, T0 - 3 * H, T0 - H, swing_pct=-5.8, swing_atr=6.2)
    prev, now = _pivot_snap(mid=[NEW_HIGH]), _pivot_snap(mid=[NEW_HIGH, low])
    (cand,) = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    assert cand.dedup_key == f"pivot_confirmed:mid:low:{T0 - 3 * H}"
    assert (cand.dir, cand.severity) == (1, "warn")
    assert "低点" in cand.title
    assert "日线" in _text(cand)


def test_large_level_is_one_notch_more_severe(cfg: EngineCfg) -> None:
    prev, now = _pivot_snap(large=[OLD]), _pivot_snap(large=[OLD, NEW_HIGH])
    (cand,) = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    assert cand.dedup_key.startswith("pivot_confirmed:large:high:")
    assert cand.severity == "alert"
    assert "周线" in _text(cand)


def test_first_pivot_of_a_level_has_no_swing_line(cfg: EngineCfg) -> None:
    prev, now = _pivot_snap(), _pivot_snap(small=[OLD])
    (cand,) = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    assert cand.dedup_key == f"pivot_confirmed:small:low:{T0 - 200 * H}"
    assert "%" not in _text(cand)


def test_several_levels_confirming_together_follow_level_order(cfg: EngineCfg) -> None:
    prev = _pivot_snap(small=[OLD], mid=[OLD], large=[OLD])
    now = _pivot_snap(small=[OLD, NEW_HIGH], mid=[OLD], large=[OLD, NEW_HIGH])
    keys = [c.dedup_key for c in pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))]
    assert [k.split(":")[1] for k in keys] == ["small", "large"]


@pytest.mark.parametrize("has_prev", [True, False])
def test_unchanged_or_unknown_pivots_stay_quiet(cfg: EngineCfg, has_prev: bool) -> None:
    rule = cfg.rule("pivot_confirmed")
    now = _pivot_snap(small=[OLD, NEW_HIGH])
    prev = _pivot_snap(small=[OLD, NEW_HIGH]) if has_prev else None
    assert pivot_confirmed(now, prev, rule) == []


def test_pivots_block_missing_on_either_side(cfg: EngineCfg) -> None:
    rule = cfg.rule("pivot_confirmed")
    full = _pivot_snap(small=[OLD, NEW_HIGH])
    assert pivot_confirmed(full, snapshot(pivots=None), rule) == []
    assert pivot_confirmed(snapshot(pivots=None), full, rule) == []
    assert pivot_confirmed(_pivot_snap(), _pivot_snap(), rule) == []


# ---------------------------------------------------------------- pivot_confirmed 的盘面
FULL_CONTEXT = PivotContext(
    vol_x=1.82, perp_net_btc=-1_850.4, spot_net_btc=320.5, oi_chg_pct=-2.31,
    liq_long_usd_m=12.34, liq_short_usd_m=0.0, funding_pctile=82.4,
)  # fmt: skip
CONTEXT_KEYS = (
    "确认那根成交量", "永续主动净买入", "现货主动净买入", "持仓量变动", "多头被强平", "空头被强平",
    "费率近 30 日分位",
)  # fmt: skip


def _confirmed_with(cfg: EngineCfg, context: PivotContext | None) -> Candidate:
    point = NEW_HIGH.model_copy(update={"context": context})
    prev, now = _pivot_snap(small=[OLD]), _pivot_snap(T0 + 60_000, small=[OLD, point])
    (cand,) = pivot_confirmed(now, prev, cfg.rule("pivot_confirmed"))
    return cand


def _only(**values: float) -> PivotContext:
    return PivotContext.model_validate({**dict.fromkeys(PivotContext.model_fields), **values})


def test_the_context_at_confirmation_is_spelled_out(cfg: EngineCfg) -> None:
    bare, cand = _confirmed_with(cfg, None), _confirmed_with(cfg, FULL_CONTEXT)
    assert cand.lines[: len(bare.lines)] == bare.lines
    assert cand.lines[len(bare.lines) :] == (
        "确认那根的成交量是此前 30 根均量的 1.82 倍；"
        "极值以来主动净买入 永续 -1,850 BTC、现货 +320 BTC（负数为净卖出）",
        "极值以来持仓量 -2.31%，强平多头 $12.3M、空头 $0.0M；资金费率在近 30 日的 82% 分位",
    )
    assert cand.kv[: len(bare.kv)] == bare.kv
    assert dict(cand.kv[len(bare.kv) :]) == dict(
        zip(
            CONTEXT_KEYS,
            ("1.82 倍", "-1,850 BTC", "+320 BTC", "-2.31%", "$12.3M", "$0.0M", "82%"),
            strict=True,
        )
    )
    for field in ("dir", "severity", "title", "dedup_key"):  # 只多了说明，触发与去重都不变
        assert getattr(cand, field) == getattr(bare, field)


def test_a_pivot_without_context_reads_as_before(cfg: EngineCfg) -> None:
    cand = _confirmed_with(cfg, None)
    assert len(cand.lines) == 3
    assert not set(CONTEXT_KEYS) & set(dict(cand.kv))


@pytest.mark.parametrize(
    ("context", "line", "keys"),
    [
        (_only(vol_x=0.5), "确认那根的成交量是此前 30 根均量的 0.50 倍", CONTEXT_KEYS[:1]),
        (_only(spot_net_btc=0.0), "极值以来主动净买入 现货 +0.00 BTC", CONTEXT_KEYS[2:3]),
        (_only(perp_net_btc=-3.0), "极值以来主动净买入 永续 -3.00 BTC（负数为净卖出）",
         CONTEXT_KEYS[1:2]),
        (_only(oi_chg_pct=1.0), "极值以来持仓量 +1.00%", CONTEXT_KEYS[3:4]),
        (_only(liq_long_usd_m=0.0, liq_short_usd_m=3.0), "极值以来强平多头 $0.0M、空头 $3.0M",
         CONTEXT_KEYS[4:6]),
        (_only(funding_pctile=0.0), "资金费率在近 30 日的 0% 分位", CONTEXT_KEYS[6:]),
    ],
)  # fmt: skip
def test_only_what_is_known_is_mentioned(
    cfg: EngineCfg, context: PivotContext, line: str, keys: tuple[str, ...]
) -> None:
    """缺哪项就不提哪项；数值是 0 不等于缺数据。"""
    cand = _confirmed_with(cfg, context)
    assert cand.lines[3:] == (line,)
    assert tuple(k for k, _ in cand.kv if k in CONTEXT_KEYS) == keys


def test_phase_change_without_a_box_or_duration_baseline(cfg: EngineCfg) -> None:
    prev = _wave_snap(wave("target", direction=1, brk=breakout(1, tp2_hit=True, tp1_hit=True)))
    idle = wave(None, with_range=False)
    bare = idle.model_copy(
        update={"phase_duration": idle.phase_duration.model_copy(update={"median_h": None})}
    )
    now = snapshot(T0 + 60_000, range_block=range_block(broken(None), wave_info=bare))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dedup_key.startswith("wave_phase:idle:")
    assert len(cand.lines) == 1  # 没有箱体、没有破位：只剩「上一阶段」一行
    assert "本阶段历史中位时长" not in dict(cand.kv)


# ---------------------------------------------------------------- 评审 U-3 / U-6：口径一致
def test_failed_phase_labels_the_breakout_direction_explicitly(cfg: EngineCfg) -> None:
    """事件方向是破位的反方向（偏多），明细里那一行必须写明它说的是「破位方向」。"""
    down = breakout(-1, failed=True)
    prev = _wave_snap(wave("breakout", direction=-1, brk=breakout(-1)))
    now = _wave_snap(wave("failed", direction=-1, brk=down, history=_history("breakout", -1)))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    assert cand.dir == 1
    kv = dict(cand.kv)
    assert kv["破位方向"] == "向下"
    assert "方向" not in kv  # 不再有一行含糊的「方向 向下」挂在一条偏多的事件下面


def test_phases_without_a_breakout_keep_the_plain_direction_row(cfg: EngineCfg) -> None:
    prev = _wave_snap(wave("forming"))
    now = _wave_snap(wave("mature", history=_history("forming")))
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    kv = dict(cand.kv)
    assert "破位方向" not in kv
    assert "方向" in kv


def test_idle_phase_does_not_present_the_old_box_as_current(cfg: EngineCfg) -> None:
    """进入「等待新箱体」：旧箱体早已被破位，不能再写成「依据的箱体」和它的确认位。"""
    prev = _wave_snap(wave("target", direction=1, brk=breakout(1, tp1_hit=True)))
    idle = wave(None, history=_history("target", 1))  # 服务端此时仍带着前一个箱体
    now = snapshot(T0, range_block=range_block(broken(None), wave_info=idle))
    assert now.range_block is not None
    assert now.range_block.wave.range is not None
    (cand,) = wave_phase(now, prev, cfg.rule("wave_phase"))
    text = " ".join(cand.lines)
    assert "确认位" not in text
    assert "依据的 4H 箱体" not in text
    assert "前一个 4H 箱体" in text
    assert "已结束" in text
    assert "96,000" in text
    assert "98,000" in text
