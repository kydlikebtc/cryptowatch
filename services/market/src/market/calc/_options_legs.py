"""把期权链快照整理成按交割日分组、单位统一的「腿」（期权计算器内部用）。

单位在这里一次换算清楚，后面的计算不再碰原始字段：
- `oi_base` = 张数 × 合约乘数，标的币数量（Deribit 期权的 OI 本身就以币计，乘数为 1）；
- `iv` 是小数（给 Black-76 用），`iv_pct` 是百分数（给输出用）；两者同有同无。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from market.domain import OptionChain, OptionQuote

__all__ = ["HOUR_MS", "ExpiryLegs", "Leg", "group_legs"]

HOUR_MS: Final = 3_600_000
_YEAR_MS: Final = 365 * 24 * HOUR_MS
_PCT: Final = 100.0


@dataclass(frozen=True, slots=True)
class Leg:
    """一个合约。`iv` / `iv_pct` 为 None 表示不参与希腊值计算（仍计入 OI）。"""

    strike: float
    call: bool
    oi_base: float
    forward: float
    iv: float | None
    iv_pct: float | None


@dataclass(frozen=True, slots=True)
class ExpiryLegs:
    """一个未到期交割日的全部合约，按 (strike, call) 升序。"""

    expiry_ms: int
    expiry: str
    rem_h: float
    t_years: float
    legs: tuple[Leg, ...]

    @property
    def oi_base(self) -> float:
        return math.fsum(leg.oi_base for leg in self.legs)


def _to_leg(quote: OptionQuote, spot: float, min_iv_pct: float) -> Leg | None:
    if not (math.isfinite(quote.strike) and quote.strike > 0):
        return None
    oi = quote.oi_contracts * quote.contract_size
    forward = quote.underlying_price
    usable_iv = (
        quote.mark_iv is not None and math.isfinite(quote.mark_iv) and quote.mark_iv >= min_iv_pct
    )
    return Leg(
        strike=quote.strike,
        call=quote.kind == "call",
        oi_base=oi if math.isfinite(oi) and oi > 0 else 0.0,
        forward=forward if forward is not None and forward > 0 else spot,
        iv=quote.mark_iv / _PCT if usable_iv and quote.mark_iv is not None else None,
        iv_pct=quote.mark_iv if usable_iv else None,
    )


def _iso_date(expiry_ms: int) -> str:
    return datetime.fromtimestamp(expiry_ms / 1000, tz=UTC).date().isoformat()


def group_legs(chain: OptionChain, now_ms: int, min_iv_pct: float) -> tuple[ExpiryLegs, ...]:
    """按交割时刻升序分组；`expiry_ms ≤ now_ms`（已到期）的合约丢弃。

    同一 UTC 日期出现多个交割时刻时只保留最早的那个（契约要求每个交割日一行）。
    """
    by_expiry: dict[int, list[Leg]] = {}
    for quote in chain.quotes:
        if quote.expiry_ms <= now_ms:
            continue
        leg = _to_leg(quote, chain.index_price, min_iv_pct)
        if leg is not None:
            by_expiry.setdefault(quote.expiry_ms, []).append(leg)
    out: dict[str, ExpiryLegs] = {}
    for expiry_ms in sorted(by_expiry):
        date = _iso_date(expiry_ms)
        if date in out:
            continue
        legs = tuple(sorted(by_expiry[expiry_ms], key=lambda g: (g.strike, g.call)))
        remaining = expiry_ms - now_ms
        out[date] = ExpiryLegs(expiry_ms, date, remaining / HOUR_MS, remaining / _YEAR_MS, legs)
    return tuple(out.values())
