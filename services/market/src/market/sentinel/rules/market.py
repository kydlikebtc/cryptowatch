"""行情类规则的注册（P2 规格 4.3）。注册信息在地基阶段定稿；每条规则的实现各占一个模块。"""

from __future__ import annotations

from market.sentinel.registry import RuleSpec
from market.sentinel.rules.liq_burst import liq_burst
from market.sentinel.rules.price_spike import price_spike

__all__ = ["RULES", "liq_burst", "price_spike"]

RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        "price_spike",
        "market",
        frozenset({"bars"}),
        frozenset(
            {
                "window_min",
                "atr_mult",
                "base_short_days",
                "base_long_days",
                "min_base_days",
                "vol_hot",
                "vol_thin",
            }
        ),
        price_spike,
    ),
    RuleSpec(
        "liq_burst",
        "market",
        frozenset({"liq"}),
        frozenset(
            {
                "window_min",
                "mult",
                "base_days",
                "min_base_days",
                "base_long_days",
                "min_base_long_days",
                "min_usd",
                "lead_share",
            }
        ),
        liq_burst,
    ),
)
