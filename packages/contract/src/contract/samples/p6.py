"""P6 的另一种状态：1H 新箱体已经成立、上一次破位仍在跟踪（`prior_breakout`）。

主夹具的 1H 停在「刚破位、还没有新箱体」，既有页面与测试都按它写，所以这一种另存 `p6/` 子目录。
数字取自同一段样例行情（`chain_path`）：14 小时前那次急跌跌破 97,560–98,330 的箱体，收盘那根自己就
越过了 TP1；之后价格在 96,725–97,500 之间横住，成了新箱体。
"""

from __future__ import annotations

from typing import Any, Final

from contract.envelope import BLOCK_SPECS, BlockEnvelope, build_envelope
from contract.range import Breakout, PrevRange, RangeBlock, RangeInfo, TrackedBreakout
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS
from contract.samples.structure_sample import (
    ago_ms,
    build_range_block,
    duration_stats,
    prev_range,
    vol_tag,
)

P6_VARIANTS: Final = ("range",)
"""另有 P6 样例的既有块（夹具在 `p6/` 子目录）。"""

# 被跌破的箱体：(起点偏移 h, 终点偏移 h, high, low, 破位方向)
_PRIOR_BOX: Final = (27.0, 14.0, 98_330.0, 97_560.0, -1)
# 跌破：(量能倍数, 破位那根的最低价, 破位以来的最低价)
_PRIOR_BREAK: Final = (2.86, 96_587.2, 96_558.5)
# 新箱体：(起点偏移 h, high, low, 成立时 ATR14, poc, vah, val)
_NEW_BOX: Final = (13.0, 97_500.0, 96_725.0, 205.0, 97_050.0, 97_440.0, 96_900.0)
_DURATION_VERDICT: Final = "明显短于历史中位数，箱体尚新"


def _prior_breakout(box: PrevRange) -> TrackedBreakout:
    vol_rel, bar_low, lowest = _PRIOR_BREAK
    age_h = _PRIOR_BOX[1]
    tp1 = box.low - sd.TP1_W * box.width_usd
    tp2 = box.low - sd.TP2_W * box.width_usd
    return TrackedBreakout(
        range=box,
        breakout=Breakout(
            dir=box.exit_dir,
            brk_px=box.low - sd.CONFIRM_W * box.width_usd,
            brk_ms=box.end_ms,
            tp1=tp1,
            tp2=tp2,
            vol_rel=vol_rel,
            vol_tag=vol_tag(vol_rel),
            age_h=age_h,
            in_golden_window=sd.GOLDEN_H[0] <= age_h <= sd.GOLDEN_H[1],
            ext_w=round((box.low - lowest) / box.width_usd, 4),
            tp1_hit=lowest <= tp1,
            tp2_hit=lowest <= tp2,
            failed=False,
            tp1_on_break_bar=bar_low <= tp1,
        ),
    )


def _range_1h() -> RangeInfo:
    start_h, high, low, atr, poc, vah, val = _NEW_BOX
    width = high - low
    box = prev_range(_PRIOR_BOX)
    return RangeInfo(
        in_range=True,
        start_ms=ago_ms(start_h),
        age_h=start_h,
        wait_h=None,
        width_usd=width,
        width_atr=round(width / atr, 4),
        high=high,
        low=low,
        mid=(high + low) / 2,
        poc=poc,
        vah=vah,
        val=val,
        pos_range_pct=round((td.PRICE - low) / width * 100, 2),
        dev_state="inside",
        prev_range=box,
        duration_stats=duration_stats(sd.DURATIONS_1H, start_h, _DURATION_VERDICT),
        breakout=None,
        prior_breakout=_prior_breakout(box),
    )


def build_range_p6_block() -> RangeBlock:
    """样例 range 块 payload：4H 与波段同主夹具，1H 换成「新箱体 + 上次破位仍在跟踪」。"""
    base = build_range_block()
    return RangeBlock(
        range_4h=base.range_4h, range_1h=_range_1h(), wave=base.wave, rule_version=base.rule_version
    )


def build_range_p6_envelope() -> BlockEnvelope[RangeBlock]:
    """样例 range 信封（新箱体 + 上次破位仍在跟踪）。"""
    return build_envelope(
        "range",
        build_range_p6_block(),
        generated_ms=GENERATED_MS,
        cadence_s=BLOCK_SPECS["range"].default_cadence_s,
    )


def build_p6_variants() -> tuple[BlockEnvelope[Any], ...]:
    """既有块的 P6 样例信封，顺序同 `P6_VARIANTS`。"""
    return (build_range_p6_envelope(),)
