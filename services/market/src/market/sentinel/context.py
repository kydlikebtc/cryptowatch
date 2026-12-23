"""上下文行（P2 规格 4.2）：每条事件都带的一句话，说明当前 4H 箱体 / 破位状态。"""

from __future__ import annotations

from typing import Final

from contract import Breakout, RangeInfo
from market.sentinel.texts import DEV_STATE_PHRASES, TF_LABELS, VOL_TAG_LABELS, dir_word
from market.sentinel.types import Snapshot

__all__ = ["context_line"]

_FRAME: Final = TF_LABELS["4h"]
_SEP: Final = "，"


def _in_box(info: RangeInfo) -> str:
    """箱内：位置取 `dev_state`；缺现价或缺箱内成交量分布时只说在箱体内。"""
    head = f"{_FRAME} 箱体内"
    if info.dev_state is None:
        return head
    return f"{head}{_SEP}{DEV_STATE_PHRASES[info.dev_state]}"


def _progress(brk: Breakout) -> str | None:
    """破位后的进展：失败优先，其次是已到的最远目标位。"""
    if brk.failed:
        return "已收回箱内"
    if brk.tp2_hit:
        return "已到 TP2"
    if brk.tp1_hit:
        return "已到 TP1"
    return None


def _after_breakout(brk: Breakout) -> str:
    """破位后流程中：方向、破位后第几个小时、量能分档、进展。"""
    hour_no = int(brk.age_h) + 1
    parts = [f"{_FRAME} {dir_word(brk.dir)}破位后第 {hour_no} 小时"]
    if brk.vol_tag is not None:
        parts.append(VOL_TAG_LABELS[brk.vol_tag])
    progress = _progress(brk)
    if progress is not None:
        parts.append(progress)
    return _SEP.join(parts)


def _waiting(info: RangeInfo) -> str:
    """既无箱体也不在破位后流程：已等待的整小时数；从未有过箱体时不写时长。"""
    head = f"{_FRAME} 暂无箱体"
    if info.wait_h is None:
        return head
    whole = int(info.wait_h)
    waited = f"已等待 {whole} 小时" if whole >= 1 else "已等待不足 1 小时"
    return f"{head}{_SEP}{waited}"


def context_line(snapshot: Snapshot) -> str | None:
    """由本轮快照生成上下文行（纯函数）。

    只看 `snapshot.range_block.range_4h`（及其 `breakout`）；现价相对箱体的位置直接取结构引擎
    在同一轮算出的 `dev_state`，这里不重算：
    - 箱内：「4H 箱体内，现价在价值区上方 / 价值区内 / 价值区下方 / 探出上沿 / 探出下沿」；
      缺现价或缺箱内成交量分布时只写「4H 箱体内」；
    - 破位后流程中：「4H 向上破位后第 6 小时，缩量」（第 N 小时 = 已过整小时数 + 1；量能分档用
      `texts.VOL_TAG_LABELS`，基线不足时省略；失败时加「已收回箱内」，否则加已到的最远目标位）；
    - 既无箱体也不在破位后流程：「4H 暂无箱体，已等待 N 小时」（从未有过箱体时不写时长）。

    Returns:
        一句话（不含换行、不含句末标点）；`range_block` 为 None 时返回 None。
    """
    block = snapshot.range_block
    if block is None:
        return None
    info = block.range_4h
    if info.in_range:
        return _in_box(info)
    if info.breakout is not None:
        return _after_breakout(info.breakout)
    return _waiting(info)
