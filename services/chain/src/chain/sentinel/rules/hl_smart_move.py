"""规则 `hl_smart_move`：带标签或鲸标记的地址开仓 / 反手 / 平仓（规格第 10 节，动作判定见 5.6）。"""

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

__all__ = ["hl_smart_move"]

_log = get_logger(__name__)

RULE_ID = "hl_smart_move"
_USD_PER_M: Final = 1_000_000.0
_ACTIONS: Final[Mapping[MoveAction, str]] = MappingProxyType(
    {"open": "开仓", "flip": "反手", "close": "平仓"}
)
"""值得报的动作；加仓与减仓只进动向列表。"""
_TAGS: Final[Mapping[HlTag, str]] = MappingProxyType({"smart": "常盈利", "weak": "常亏损"})
"""算「带标签」的两种画像；做市类与中性只有同时是鲸才报。"""


def _qualifies(event: SmartEvent, min_usd_m: float) -> bool:
    watched = event.is_whale or event.tag in _TAGS
    return (
        watched and event.confirmed and event.action in _ACTIONS and event.delta_usd_m >= min_usd_m
    )


def _dir(event: SmartEvent) -> Dir3:
    """开多 / 反手做多 / 平空为 1，相反为 -1。"""
    held = side_dir(event.side)
    if event.action != "close":
        return held
    return -1 if held == 1 else 1


def _who(event: SmartEvent) -> str:
    tag = "" if event.tag is None else _TAGS.get(event.tag, "")
    return f"{tag}{'鲸鱼' if event.is_whale else ''}地址"


def _position_line(event: SmartEvent, symbol: str) -> str:
    if event.action == "close":
        return f"轮询确认后已没有 {symbol} 仓位"
    leverage = "" if event.leverage is None else f"，{event.leverage:g} 倍杠杆"
    liq = "接口没有给出强平价" if event.liq_px is None else f"强平价 {fmt_price(event.liq_px)}"
    return (
        f"确认后持有{SIDE_LABELS[event.side]} {fmt_size(event.pos_btc, symbol)}"
        f"（{fmt_m(event.pos_usd_m)}）{leverage}，均价 {fmt_price(event.entry_px)}，{liq}"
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


def _candidate(event: SmartEvent, block: HlPositionsBlock, rule_cfg: RuleCfg) -> Candidate:
    side, action = SIDE_LABELS[event.side], _ACTIONS[event.action]
    who, change = _who(event), fmt_size(event.delta_btc, block.symbol)
    detail = f"转为{side}" if event.action == "flip" else side
    return Candidate(
        rule_id=RULE_ID,
        dir=_dir(event),
        severity=rule_cfg.severity,
        title=f"HL {who}{action}（{detail}）",
        lines=(
            f"{event.addr_short} 变动 {change}（{fmt_m(event.delta_usd_m)}），"
            f"成交均价 {fmt_price(event.price)}",
            _position_line(event, block.symbol),
            _record_line(event),
        ),
        kv=(
            ("地址", event.addr_short),
            ("身份", f"{who.removesuffix('地址')} · 实验规则"),
            ("动作", action),
            ("方向", side),
            ("变动名义额", fmt_m(event.delta_usd_m)),
            ("当前名义额", fmt_m(event.pos_usd_m)),
            ("杠杆", MISSING if event.leverage is None else f"{event.leverage:g} 倍"),
            ("强平价", fmt_price(event.liq_px)),
            ("成交时刻", fmt_utc(event.ts_ms)),
            ("口径", MEASURED),
        ),
        dedup_key=f"{RULE_ID}:{event.id}",
        price=block.price,
    )


def _is_news(
    event: SmartEvent, before: SmartEvent | None, oldest_ms: int, min_usd_m: float
) -> bool:
    """这个够格的动作是不是本轮才够格的。`before` 是它在上一轮块里的样子，没有为 None。"""
    if before is not None:
        return not _qualifies(before, min_usd_m)
    if event.ts_ms >= oldest_ms:
        return True
    _log.info(
        "hl_smart_move_stale_skipped", event_id=event.id, event_ms=event.ts_ms, oldest_ms=oldest_ms
    )
    return False


def hl_smart_move(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """常盈利 / 常亏损地址或鲸鱼开仓、反手、平仓，变动名义额 ≥ `min_usd` 且已被轮询确认。

    只报**本轮才够格**的：上一轮块里还没有它，或那时未确认 / 金额不够。上一轮没有、而成交时刻又早于
    「上一轮再往前一轮」的不报：鲸标记在门槛附近抖动、或地址刚完成画像时，几小时前的旧动作会突然
    出现在块里，那不是新消息。没有上一轮、或上一轮没有 HL 数据时不出。

    dir：开多、反手做多、平空为 1，相反为 -1。dedup_key：`hl_smart_move:{事件 id}`，确认前后不变。
    """
    if snapshot.hl is None or prev_snapshot is None or prev_snapshot.hl is None:
        return []
    min_usd_m = rule_cfg.param("min_usd") / _USD_PER_M
    before = {event.id: event for event in prev_snapshot.hl.smart_events}
    oldest_ms = 2 * prev_snapshot.now_ms - snapshot.now_ms
    return [
        _candidate(event, snapshot.hl, rule_cfg)
        for event in snapshot.hl.smart_events
        if _qualifies(event, min_usd_m)
        and _is_news(event, before.get(event.id), oldest_ms, min_usd_m)
    ]
