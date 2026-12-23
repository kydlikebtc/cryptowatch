"""期权计算器（规格 3.4）：Black-76 希腊值、GEX、Max Pain、期权墙、预期波动、偏度。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from common.logging import get_logger
from contract import ExpiryRow, GexPoint, OptionLevel, OptionLevelKind, OptionsBlock
from market.calc import _black76
from market.calc._options_expiry import expiry_row
from market.calc._options_gex import gamma_flip, gex_profile
from market.calc._options_legs import ExpiryLegs, group_legs
from market.calc._options_skew import skew_at_target
from market.domain import DvolPoint, OptionChain
from market.rules.model import OptionsRules

__all__ = ["black76_delta", "black76_gamma", "build_options_block"]

_log = get_logger(__name__)

_RATIO_DP: Final = 4
_EXPIRY_LEVELS: Final[tuple[tuple[OptionLevelKind, str, str], ...]] = (
    ("call_wall", "call_wall", "看涨墙"),
    ("put_wall", "put_wall", "看跌墙"),
    ("max_pain", "max_pain", "痛点"),
    ("exp_move_up", "expected_move_up", "预期波动上沿"),
    ("exp_move_dn", "expected_move_dn", "预期波动下沿"),
)


def black76_gamma(forward: float, strike: float, t_years: float, iv: float) -> float:
    """Black-76 Gamma（对远期价的二阶导，贴现因子取 1）。

    Args:
        forward: 标的远期 / 期货价 F，美元。
        strike: 行权价 K。
        t_years: 距到期的年数（365 天制）。
        iv: 年化隐含波动率，**小数**（0.55 表示 55%）。

    Returns:
        `φ(d1) ÷ (F × iv × sqrt(T))`；`t_years ≤ 0` 或 `iv ≤ 0` 时为 0.0。
    """
    return _black76.gamma(forward, strike, t_years, iv)


def black76_delta(forward: float, strike: float, t_years: float, iv: float, *, call: bool) -> float:
    """Black-76 Delta（贴现因子取 1）：看涨 `N(d1)`，看跌 `N(d1) − 1`。

    参数口径同 `black76_gamma`；`t_years ≤ 0` 或 `iv ≤ 0` 时按内在价值给 0 / ±1。
    """
    return _black76.delta(forward, strike, t_years, iv, call=call)


def _pc_ratio(groups: Sequence[ExpiryLegs]) -> float | None:
    legs = [leg for group in groups for leg in group.legs]
    call_oi = math.fsum(leg.oi_base for leg in legs if leg.call)
    put_oi = math.fsum(leg.oi_base for leg in legs if not leg.call)
    return round(put_oi / call_oi, _RATIO_DP) if call_oi > 0 else None


def _expiry_levels(rows: Sequence[ExpiryRow], window_h: float) -> list[OptionLevel]:
    out: list[OptionLevel] = []
    for row in rows:
        if row.rem_h > window_h:
            continue
        tag = row.expiry[5:]
        for kind, field, name in _EXPIRY_LEVELS:
            price: float | None = getattr(row, field)
            if price is not None:
                out.append(
                    OptionLevel(kind=kind, price=price, label=f"{name} {tag}", expiry=row.expiry)
                )
    return out


def _chain_levels(profile: Sequence[GexPoint], flip: float | None) -> list[OptionLevel]:
    out: list[OptionLevel] = []
    if flip is not None:
        out.append(OptionLevel(kind="gamma_flip", price=flip, label="Gamma 翻转", expiry=None))
    if not profile:
        return out
    pos = max(profile, key=lambda g: (g.gex_m, -g.strike))
    neg = min(profile, key=lambda g: (g.gex_m, g.strike))
    if pos.gex_m > 0:
        out.append(
            OptionLevel(kind="pos_gamma_peak", price=pos.strike, label="正 Gamma 峰", expiry=None)
        )
    if neg.gex_m < 0:
        out.append(
            OptionLevel(kind="neg_gamma_peak", price=neg.strike, label="负 Gamma 峰", expiry=None)
        )
    return out


def build_options_block(
    chain: OptionChain, dvol: DvolPoint | None, now_ms: int, rules: OptionsRules, rule_version: str
) -> OptionsBlock:
    """由一份期权链快照组装 options 块。S = `chain.index_price`。

    - 合约的 F 取 `underlying_price`（缺则用 S），IV 取 `mark_iv ÷ 100`；`mark_iv` 缺失或低于
      `min_iv_pct` 的合约不参与希腊值，但仍计入 OI。
    - GEX(strike) = Σ Γ × oi_base × S² × (`gex_move_pct` ÷ 100) ×（看涨 +1 / 看跌 −1），百万美元。
    - `gamma_flip`：S 在 `±flip_grid_range_pct`% 内按 `flip_grid_step_usd` 取网格，逐点重算全链
      净 GEX，取离当前 S 最近的符号翻转点并线性插值；网格内无翻转为 null。
    - 每个交割日：`max_pain` = 使买方总内在价值 Σ oi×max(0, ±(K_settle − K)) 最小的行权价；
      `call_wall` / `put_wall` = 看涨 / 看跌 OI 最大的行权价（并列取离 S 近的）；
      `atm_iv` = 行权价最接近 F 的看涨与看跌 `mark_iv` 的均值；
      预期波动 = S × atm_iv/100 × sqrt(T)，上下沿为 S ± 它。
    - `skew_25d_7d`：每个交割日用 Delta 在行权价上线性插值出 25Δ put / call 的 IV 之差，
      再在剩余时间上对最接近 `skew_target_days` 的两个交割日线性插值（只有一侧就取那一个）。
    - `pc_ratio_oi` = Put OI ÷ Call OI（币数量）；`dvol` 取 `dvol.value`。
    - `levels`：`rem_h ≤ levels_window_h` 的交割日各出 call_wall / put_wall / max_pain /
      exp_move_up / exp_move_dn，另加全链的 gamma_flip、pos_gamma_peak、neg_gamma_peak；按价格降序。
    - `dealer_assumption` 取 `rules.dealer_assumption`；`expiries` 按日期升序，已到期的不出。
    """
    spot = chain.index_price
    groups = group_legs(chain, now_ms, rules.min_iv_pct)
    total_oi = math.fsum(group.oi_base for group in groups)
    rows = tuple(expiry_row(group, spot, total_oi) for group in groups)
    profile, gex_total = gex_profile(groups, spot, rules.gex_move_pct)
    flip = gamma_flip(
        groups, spot, rules.flip_grid_range_pct, rules.flip_grid_step_usd, rules.gex_move_pct
    )
    skew = skew_at_target(groups, rules.skew_delta, rules.skew_target_days)
    levels = _chain_levels(profile, flip) + _expiry_levels(rows, rules.levels_window_h)
    _log.info(
        "options_built",
        symbol=chain.symbol,
        chain_ts_ms=chain.ts_ms,
        index_price=spot,
        quotes=len(chain.quotes),
        expiries=len(rows),
        greeks_legs=sum(1 for g in groups for leg in g.legs if leg.iv is not None),
        total_oi_base=round(total_oi, 2),
        gex_total_m=gex_total,
        gamma_flip=flip,
        skew=skew,
        levels=len(levels),
    )
    return OptionsBlock(
        underlying=chain.symbol,
        dvol=None if dvol is None else dvol.value,
        skew_25d_7d=skew,
        pc_ratio_oi=_pc_ratio(groups),
        gex_total_m=gex_total,
        gamma_flip=flip,
        dealer_assumption=rules.dealer_assumption,
        rule_version=rule_version,
        expiries=rows,
        gex_profile=profile,
        levels=tuple(sorted(levels, key=lambda lv: (-lv.price, lv.kind, lv.expiry or ""))),
    )
