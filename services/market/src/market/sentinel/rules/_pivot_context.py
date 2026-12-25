"""拐点确认那一刻的盘面怎么写进事件：有哪项写哪项，一项都没有就什么都不加。"""

from __future__ import annotations

from typing import Final

from contract import PivotContext
from market.sentinel.rules._shared import fmt_qty
from market.sentinel.texts import fmt_mult, fmt_pct, fmt_usd_m

__all__ = ["context_kv", "context_lines"]

_MILLION: Final = 1_000_000.0
_SEP: Final = "；"


def _flow_text(context: PivotContext, symbol: str) -> str | None:
    legs = (("永续", context.perp_net_btc), ("现货", context.spot_net_btc))
    known = [(name, net) for name, net in legs if net is not None]
    if not known:
        return None
    text = "、".join(f"{name} {fmt_qty(net, symbol)}" for name, net in known)
    note = "（负数为净卖出）" if any(net < 0 for _, net in known) else ""
    return f"极值以来主动净买入 {text}{note}"


def _position_text(context: PivotContext) -> str | None:
    parts = []
    if context.oi_chg_pct is not None:
        parts.append(f"持仓量 {fmt_pct(context.oi_chg_pct)}")
    if context.liq_long_usd_m is not None and context.liq_short_usd_m is not None:
        longs = fmt_usd_m(context.liq_long_usd_m * _MILLION)
        shorts = fmt_usd_m(context.liq_short_usd_m * _MILLION)
        parts.append(f"强平多头 {longs}、空头 {shorts}")
    return f"极值以来{'，'.join(parts)}" if parts else None


def context_lines(context: PivotContext | None, symbol: str) -> tuple[str, ...]:
    """至多两行：先量能与主动买卖，后持仓、强平与费率。"""
    if context is None:
        return ()
    volume = (
        None
        if context.vol_x is None
        else f"确认那根的成交量是此前 30 根均量的 {fmt_mult(context.vol_x)}"
    )
    funding = (
        None
        if context.funding_pctile is None
        else f"资金费率在近 30 日的 {context.funding_pctile:.0f}% 分位"
    )
    rows = ((volume, _flow_text(context, symbol)), (_position_text(context), funding))
    joined = (_SEP.join(part for part in row if part is not None) for row in rows)
    return tuple(line for line in joined if line)


def context_kv(context: PivotContext | None, symbol: str) -> tuple[tuple[str, str], ...]:
    """明细里的各项，键的顺序固定。"""
    if context is None:
        return ()
    longs, shorts = context.liq_long_usd_m, context.liq_short_usd_m
    items = (
        ("确认那根成交量", None if context.vol_x is None else fmt_mult(context.vol_x)),
        ("永续主动净买入",
         None if context.perp_net_btc is None else fmt_qty(context.perp_net_btc, symbol)),
        ("现货主动净买入",
         None if context.spot_net_btc is None else fmt_qty(context.spot_net_btc, symbol)),
        ("持仓量变动", None if context.oi_chg_pct is None else fmt_pct(context.oi_chg_pct)),
        ("多头被强平", None if longs is None else fmt_usd_m(longs * _MILLION)),
        ("空头被强平", None if shorts is None else fmt_usd_m(shorts * _MILLION)),
        ("费率近 30 日分位",
         None if context.funding_pctile is None else f"{context.funding_pctile:.0f}%"),
    )  # fmt: skip
    return tuple((name, text) for name, text in items if text is not None)
