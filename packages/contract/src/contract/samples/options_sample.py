"""样例 options 块：由种子数据派生占比、剩余时间、预期波动与关键价位。"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Final

from contract.options import ExpiryRow, GexPoint, OptionLevel, OptionsBlock
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS

_HOUR_MS: Final = 3_600_000
_HOURS_PER_YEAR: Final = 8760.0
_EXPIRY_HOUR_UTC: Final = 8
_PCT: Final = 100.0


def date_ms(iso_date: str, *, hour: int = 0) -> int:
    """ISO 日期（UTC）当天 `hour` 点的 Unix 毫秒。"""
    moment = datetime.fromisoformat(iso_date).replace(hour=hour, tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def _rem_h(expiry: str) -> float:
    return (date_ms(expiry, hour=_EXPIRY_HOUR_UTC) - GENERATED_MS) / _HOUR_MS


def _expiry_row(seed: tuple[str, float, float, float, float, float], total_oi: float) -> ExpiryRow:
    expiry, oi_btc, max_pain, call_wall, put_wall, atm_iv = seed
    rem_h = _rem_h(expiry)
    move = td.OPTIONS_UNDERLYING * atm_iv / _PCT * math.sqrt(rem_h / _HOURS_PER_YEAR)
    return ExpiryRow(
        expiry=expiry,
        rem_h=round(rem_h, 2),
        oi_btc=oi_btc,
        oi_share=round(oi_btc / total_oi, 4),
        max_pain=max_pain,
        call_wall=call_wall,
        put_wall=put_wall,
        expected_move_up=round(td.OPTIONS_UNDERLYING + move, 1),
        expected_move_dn=round(td.OPTIONS_UNDERLYING - move, 1),
        atm_iv=atm_iv,
    )


def _expiry_levels(row: ExpiryRow) -> tuple[OptionLevel, ...]:
    tag = row.expiry[5:]
    pairs = (
        ("call_wall", row.call_wall, f"看涨墙 {tag}"),
        ("put_wall", row.put_wall, f"看跌墙 {tag}"),
        ("max_pain", row.max_pain, f"痛点 {tag}"),
        ("exp_move_up", row.expected_move_up, f"预期波动上沿 {tag}"),
        ("exp_move_dn", row.expected_move_dn, f"预期波动下沿 {tag}"),
    )
    return tuple(
        OptionLevel.model_validate(
            {"kind": kind, "price": price, "label": label, "expiry": row.expiry}
        )
        for kind, price, label in pairs
        if price is not None
    )


def _chain_levels(profile: tuple[GexPoint, ...]) -> tuple[OptionLevel, ...]:
    pos = max(profile, key=lambda g: g.gex_m)
    neg = min(profile, key=lambda g: g.gex_m)
    return (
        OptionLevel(kind="gamma_flip", price=td.GAMMA_FLIP, label="Gamma 翻转", expiry=None),
        OptionLevel(kind="pos_gamma_peak", price=pos.strike, label="正 Gamma 峰", expiry=None),
        OptionLevel(kind="neg_gamma_peak", price=neg.strike, label="负 Gamma 峰", expiry=None),
    )


def build_options_block() -> OptionsBlock:
    """样例 options 块 payload：5 个交割日、15 个行权价的 GEX、近两个交割日与全链的关键价位。"""
    total_oi = sum(seed[1] for seed in td.EXPIRIES)
    expiries = tuple(_expiry_row(seed, total_oi) for seed in td.EXPIRIES)
    profile = tuple(GexPoint(strike=strike, gex_m=gex) for strike, gex in td.GEX_PROFILE)
    near = tuple(row for row in expiries if row.rem_h <= td.MAXPAIN_WINDOW_H)
    levels = _chain_levels(profile) + tuple(lv for row in near for lv in _expiry_levels(row))
    return OptionsBlock(
        underlying=td.SYMBOL,
        dvol=td.DVOL,
        skew_25d_7d=td.SKEW_25D_7D,
        pc_ratio_oi=td.PC_RATIO_OI,
        gex_total_m=round(sum(g.gex_m for g in profile), 1),
        gamma_flip=td.GAMMA_FLIP,
        dealer_assumption=td.DEALER_ASSUMPTION,
        rule_version=td.RULE_VERSION,
        expiries=expiries,
        gex_profile=profile,
        levels=tuple(sorted(levels, key=lambda lv: (-lv.price, lv.kind, lv.expiry or ""))),
    )
