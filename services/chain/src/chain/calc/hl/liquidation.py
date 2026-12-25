"""被追踪大户的强平识别（规格 5.7，两步）。

大仓位是分步强平的：交易所先平 20%，还不够才继续，最后往往一次全平。所以疑似的门槛取 19%：
- 数量按最小下单单位向下取整，实际那一步是 19.9999…%，门槛写 20 会全部漏掉；留 1 个百分点，也让
  两次观测之间顺手加了一点仓的不漏。浮点误差在 1e-12 量级，不需要另设容差。
- 自己减仓 20% 的也会列为疑似，由第二步的成交明细排除，代价只是多查几次。
- 每一步落在哪两次观测之间，就算进哪一条记录：同一轮里的几步合成一条，分在几轮的各记一条，
  数量与金额互不重复。单步不足 `min_ntl_usd` 的仍然看不到。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from chain.calc.hl._units import SIZE_EPS, pct_of, show_price, show_size, usd_m
from chain.calc.hl.types import LiqSuspect
from chain.domain import HlFill, HlLiqEventRow, HlPositionCur
from chain.rules import HlCalcRules
from common.logging import get_logger
from contract import HlLiqEvent, addr_id, addr_short, hl_event_id

__all__ = ["confirm_liquidation", "detect_suspect", "liquidation_fills", "to_liq_event"]

_log = get_logger(__name__)

_PCT: Final = 100.0


def _reduced(prev_size: float, new_size: float) -> float:
    """原方向上少了多少；归零与反手都算全部没了，加仓为 0。"""
    if abs(new_size) <= SIZE_EPS or prev_size * new_size < 0:
        return abs(prev_size)
    return max(abs(prev_size) - abs(new_size), 0.0)


def detect_suspect(
    prev: HlPositionCur | None,
    cur: HlPositionCur,
    *,
    price_lo: float,
    price_hi: float,
    rules: HlCalcRules,
) -> LiqSuspect | None:
    """第一步：两次观测之间是否像被强平。

    条件（全部满足）：仓位减少 ≥ `min_drop_pct`%（归零与反手都算 100%）；上次的强平价非空且落在
    `[price_lo, price_hi]` 上下各外扩 `px_tolerance_pct`% 的范围内；减少量 × 上次强平价不低于
    `min_ntl_usd`。

    Args:
        prev, cur: 同一地址先后两次的状态；`prev` 为 None（第一次见）返回 None。
        price_lo, price_hi: 两次观测期间的标记价区间（没有逐秒序列时用两端的标记价）。

    Returns:
        疑似记录：`ts_ms = cur.ts_ms`，数量与价格是估计值；不像则为 None。
    """
    if prev is None or prev.position is None or prev.position.liq_price is None:
        return None
    cfg = rules.liq_detect
    liq_price = prev.position.liq_price
    reduced = _reduced(prev.size_base, cur.size_base)
    widen = cfg.px_tolerance_pct / _PCT
    if (
        reduced / abs(prev.size_base) * _PCT < cfg.min_drop_pct
        or reduced * liq_price < cfg.min_ntl_usd
        or not price_lo * (1 - widen) <= liq_price <= price_hi * (1 + widen)
    ):
        return None
    _log.info("hl_liq_suspected", address=cur.address, prev_size=prev.size_base,
              new_size=cur.size_base, liq_price=liq_price, price_lo=price_lo, price_hi=price_hi,
              from_ms=prev.ts_ms, to_ms=cur.ts_ms)  # fmt: skip
    row = HlLiqEventRow(
        ts_ms=cur.ts_ms,
        address=cur.address,
        symbol=cur.symbol,
        side=prev.position.side,
        size_base=reduced,
        price=liq_price,
        ntl_usd=reduced * liq_price,
        status="suspected",
        prev_account_value_usd=prev.account_value_usd,
    )
    return LiqSuspect(row=row, from_ms=prev.ts_ms, to_ms=cur.ts_ms)


def liquidation_fills(suspect: LiqSuspect, fills: Sequence[HlFill]) -> tuple[HlFill, ...]:
    """`fills` 里算这次强平的那些，按时刻升序。

    只有 `liq_user` 等于该地址、标的相同、时刻在 `[from_ms, to_ms]` 内的成交才算；方向字段只是普通的
    平仓，**不能**据此判断。
    """
    row = suspect.row
    hits = (
        f
        for f in fills
        if f.liq_user == row.address
        and f.symbol == row.symbol
        and suspect.from_ms <= f.ts_ms <= suspect.to_ms
    )
    return tuple(sorted(hits, key=lambda f: (f.ts_ms, f.tid)))


def confirm_liquidation(suspect: LiqSuspect, fills: Sequence[HlFill]) -> HlLiqEventRow:
    """第二步：用成交明细确认；返回 `confirmed` 或 `rejected` 的记录（主键不变，直接覆盖原行）。

    哪些成交算强平见 `liquidation_fills`。确认后数量为这些成交之和、价格按数量加权、`closed_pnl_usd`
    为各笔之和、`method` 取第一笔的方式。没有这样的成交即为主动平仓，记 `rejected`、保留估计值。
    """
    row, hits = suspect.row, liquidation_fills(suspect, fills)
    size = math.fsum(f.size_base for f in hits)
    if size <= SIZE_EPS:
        _log.info("hl_liq_rejected", address=row.address, ts_ms=row.ts_ms, fills_n=len(fills),
                  estimated_usd=row.ntl_usd)  # fmt: skip
        return replace(row, status="rejected")
    ntl_usd = math.fsum(f.size_base * f.price for f in hits)
    confirmed = replace(
        row,
        size_base=size,
        price=ntl_usd / size,
        ntl_usd=ntl_usd,
        status="confirmed",
        method=hits[0].liq_method,
        closed_pnl_usd=math.fsum(f.closed_pnl_usd for f in hits),
    )
    _log.info("hl_liq_confirmed", address=row.address, ts_ms=row.ts_ms, fills_n=len(hits),
              side=row.side, size=size, ntl_usd=ntl_usd, method=confirmed.method,
              closed_pnl_usd=confirmed.closed_pnl_usd)  # fmt: skip
    return confirmed


def to_liq_event(row: HlLiqEventRow) -> HlLiqEvent:
    """换成契约类型（地址脱敏）。

    `damage_pct = |closed_pnl| ÷ prev_account_value × 100`；缺任一项或账户价值不为正时为 null。
    账户价值为负时契约放不下，同样给 null。

    Raises:
        ValueError: `row.status` 不是 confirmed。
    """
    if row.status != "confirmed":
        raise ValueError(f"只有 confirmed 的强平记录可以对外发布: {row.status}")
    value, pnl = row.prev_account_value_usd, row.closed_pnl_usd
    return HlLiqEvent(
        id=hl_event_id(row.address, row.ts_ms),
        ts_ms=row.ts_ms,
        addr_id=addr_id(row.address),
        addr_short=addr_short(row.address),
        side=row.side,
        size_btc=show_size(row.size_base),
        price=show_price(row.price),
        ntl_usd_m=usd_m(row.ntl_usd),
        method=row.method,
        closed_pnl_usd=pnl,
        prev_account_value_usd=value if value is not None and value >= 0 else None,
        damage_pct=None if pnl is None or value is None else pct_of(abs(pnl), value),
    )
