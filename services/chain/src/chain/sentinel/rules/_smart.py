"""两条聪明钱规则共用的取数与写法：谁够格、是不是本轮的新消息、方向与文案。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import (
    MEASURED,
    MISSING,
    SIDE_LABELS,
    fmt_m,
    fmt_pnl,
    fmt_price,
    fmt_share,
    fmt_size,
    fmt_utc,
    side_dir,
)
from common.logging import get_logger
from contract import Dir3, HlPositionsBlock, HlTag, MoveAction, SmartEvent
from sentinelkit import Candidate, RuleCfg

__all__ = ["event_dir", "news", "to_candidate"]

_log = get_logger(__name__)

_USD_PER_M: Final = 1_000_000.0
_UNCHECKED: Final = "未查"
_ACTIONS: Final[Mapping[MoveAction, str]] = MappingProxyType(
    {"open": "开仓", "flip": "反手", "close": "平仓", "add": "加仓", "reduce": "减仓"}
)
_EXITS: Final[frozenset[MoveAction]] = frozenset({"close", "reduce"})
"""朝持仓相反方向成交的动作：平多、减多是卖，平空、减空是买。"""
_TAGS: Final[Mapping[HlTag, str]] = MappingProxyType({"smart": "常盈利", "weak": "常亏损"})
"""算「带标签」的两种画像；做市类与中性只有同时是鲸才报。"""


def _qualifies(event: SmartEvent, actions: frozenset[MoveAction], min_usd_m: float) -> bool:
    watched = event.is_whale or event.tag in _TAGS
    return (
        watched and event.confirmed and event.action in actions and event.delta_usd_m >= min_usd_m
    )


def event_dir(event: SmartEvent) -> Dir3:
    """开多 / 加多 / 反手做多 / 平空 / 减空为 1，相反为 -1。"""
    held = side_dir(event.side)
    if event.action not in _EXITS:
        return held
    return -1 if held == 1 else 1


def _who(event: SmartEvent) -> str:
    tag = "" if event.tag is None else _TAGS.get(event.tag, "")
    return f"{tag}{'鲸鱼' if event.is_whale else ''}地址"


def _is_estimated(event: SmartEvent) -> bool:
    """「动作后的仓位」是按成交推算的，没有单独查到过。

    一个地址连着几个动作时，一次轮询只能对上最近的那个；更早的只证实成交属实，仓位仍是推算值，均价、
    杠杆、强平价都没有。查到过的非空仓位一定有均价，所以用它区分。
    """
    return event.action != "close" and event.entry_px is None


def _position_line(event: SmartEvent, symbol: str) -> str:
    """动作之后的仓位。更早的动作不拿后来查到的仓位去填：那不是这笔之后的样子。"""
    if event.action == "close":
        return f"这笔之后已没有 {symbol} 仓位"
    if _is_estimated(event):
        return (
            f"按成交推算，这笔之后约持有{SIDE_LABELS[event.side]} "
            f"{fmt_size(event.pos_btc, symbol)}（{fmt_m(event.pos_usd_m)}）；"
            "其后又有新动作，均价与强平价未查"
        )
    leverage = "" if event.leverage is None else f"，{event.leverage:g} 倍杠杆"
    liq = "接口没有给出强平价" if event.liq_px is None else f"强平价 {fmt_price(event.liq_px)}"
    return (
        f"确认后持有{SIDE_LABELS[event.side]} {fmt_size(event.pos_btc, symbol)}"
        f"（{fmt_m(event.pos_usd_m)}）{leverage}，均价 {fmt_price(event.entry_px)}，{liq}"
    )


def _position_kv(event: SmartEvent) -> tuple[tuple[str, str], ...]:
    """仓位的三行明细；推算的那种写明是推算、另外两项没查过，与「接口不给」分开。"""
    size = fmt_m(event.pos_usd_m)
    if _is_estimated(event):
        return (("这笔之后名义额（推算）", size), ("杠杆", _UNCHECKED), ("强平价", _UNCHECKED))
    return (
        ("这笔之后名义额" if event.action == "close" else "当前名义额", size),
        ("杠杆", MISSING if event.leverage is None else f"{event.leverage:g} 倍"),
        ("强平价", fmt_price(event.liq_px)),
    )


def _record_line(event: SmartEvent) -> str:
    note = "标签与鲸标记是实验规则"
    if event.d7 is None:
        return f"近 7 天盈亏统计暂缺；{note}"
    if event.d7.win_rate_pct is None:
        return f"近 7 天没有已平仓的回合；{note}"
    return (
        f"近 7 天 {event.d7.rounds_n} 个回合，胜率 {fmt_share(event.d7.win_rate_pct)}，"
        f"已实现 {fmt_pnl(event.d7.pnl_usd)}；{note}"
    )


def to_candidate(
    rule_id: str, event: SmartEvent, block: HlPositionsBlock, rule_cfg: RuleCfg, others: int = 0
) -> Candidate:
    """`others`：同一轮同方向还有几笔够格的，只在这一条里带一句。"""
    side, action = SIDE_LABELS[event.side], _ACTIONS[event.action]
    who, change = _who(event), fmt_size(event.delta_btc, block.symbol)
    detail = f"转为{side}" if event.action == "flip" else side
    return Candidate(
        rule_id=rule_id,
        dir=event_dir(event),
        severity=rule_cfg.severity,
        title=f"HL {who}{action}（{detail}）",
        lines=(
            f"{event.addr_short} 变动 {change}（{fmt_m(event.delta_usd_m)}），"
            f"成交均价 {fmt_price(event.price)}",
            _position_line(event, block.symbol),
            _record_line(event),
            *((f"同一轮同方向另有 {others} 笔达到门槛，见动向列表",) if others else ()),
        ),
        kv=(
            ("地址", event.addr_short),
            ("身份", f"{who.removesuffix('地址')} · 实验规则"),
            ("动作", action),
            ("方向", side),
            ("变动名义额", fmt_m(event.delta_usd_m)),
            *_position_kv(event),
            ("成交时刻", fmt_utc(event.ts_ms)),
            ("口径", MEASURED),
        ),
        dedup_key=f"{rule_id}:{event.id}",
        price=block.price,
    )


def _is_news(event: SmartEvent, before: SmartEvent | None, oldest_ms: int, qualified: bool) -> bool:
    """这个够格的动作是不是本轮才够格的。

    Args:
        before: 它在上一轮块里的样子，没有为 None。
        qualified: 那时是否已经够格。
    """
    if before is not None:
        return not qualified
    if event.ts_ms >= oldest_ms:
        return True
    _log.info(
        "hl_smart_move_stale_skipped", event_id=event.id, action=event.action,
        event_ms=event.ts_ms, oldest_ms=oldest_ms,
    )  # fmt: skip
    return False


def news(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg,
    actions: frozenset[MoveAction],
) -> list[SmartEvent]:  # fmt: skip
    """本轮才够格的动作：上一轮块里还没有它，或那时未确认 / 金额不够。

    上一轮没有、而成交时刻又早于「上一轮再往前一轮」的不报：鲸标记在门槛附近抖动、或地址刚完成画像时，
    几小时前的旧动作会突然出现在块里，那不是新消息。没有上一轮、或上一轮没有 HL 数据时不出。
    上一轮就有、隔了很久才确认的照样出，由 `chain.sentinel.late` 标成迟到。
    """
    if snapshot.hl is None or prev_snapshot is None or prev_snapshot.hl is None:
        return []
    min_usd_m = rule_cfg.param("min_usd") / _USD_PER_M
    before = {event.id: event for event in prev_snapshot.hl.smart_events}
    oldest_ms = 2 * prev_snapshot.now_ms - snapshot.now_ms

    def is_news(event: SmartEvent) -> bool:
        seen = before.get(event.id)
        qualified = seen is not None and _qualifies(seen, actions, min_usd_m)
        return _is_news(event, seen, oldest_ms, qualified)

    return [
        event
        for event in snapshot.hl.smart_events
        if _qualifies(event, actions, min_usd_m) and is_news(event)
    ]
