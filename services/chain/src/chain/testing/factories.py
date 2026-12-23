"""样例构造器：确定性的领域对象。金额、价格量级接近真实，地址全部是散列出来的合成地址。"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any, Final

from pydantic import SecretStr

from chain.config import Settings
from chain.domain import (
    CexVenue,
    DataRes,
    HlAccountState,
    HlAddress,
    HlCtx,
    HlFill,
    HlLeaderRow,
    HlPosition,
    HlPositionCur,
    HlTag,
    HlTier,
    HlTrade,
    LeaderWindow,
    MktBar1m,
    OiPoint,
    RatioKind,
    RatioPoint,
    TakerSide,
    TrackedPosition,
)
from chain.rules import ChainRules, load_chain_rules

__all__ = [
    "BASE_PRICE",
    "NOW_MS",
    "default_rules",
    "make_account",
    "make_address_row",
    "make_bar",
    "make_bars",
    "make_ctx",
    "make_fill",
    "make_leader_row",
    "make_oi_points",
    "make_position",
    "make_position_cur",
    "make_ratio_points",
    "make_settings",
    "make_tracked",
    "make_trade",
    "synthetic_address",
]

BASE_PRICE: Final = 97_000.0
NOW_MS: Final = 1_797_984_000_000
"""默认的「现在」：2026-12-23 00:00:00 UTC，对齐到天，方便推算列边界。"""
_MINUTE_MS: Final = 60_000
_RES_MS: Final[dict[DataRes, int]] = {"5m": 5 * _MINUTE_MS, "1h": 60 * _MINUTE_MS}
_FLOW_VENUES: Final = ("binance", "okx")


def synthetic_address(index: int) -> str:
    """第 index 个合成地址：小写、合法、不对应任何真实账户。"""
    return "0x" + hashlib.sha256(f"chain-test-{index}".encode()).hexdigest()[:40]


def default_rules() -> ChainRules:
    """包内默认的全部规则。"""
    return load_chain_rules(None)


def make_settings(**overrides: Any) -> Settings:
    """测试用配置：只填必填的上报密钥，其余为默认；`overrides` 用字段名。不读环境变量里的取值。"""
    base = Settings.model_validate({"RELAY_INGEST_SECRET": SecretStr("unit-test-secret")})
    return base.model_copy(update=overrides)


def make_ctx(
    mark_price: float = BASE_PRICE, *, oi_base: float = 30_000.0, ts_ms: int = NOW_MS
) -> HlCtx:
    """标的上下文；`oi_base` 是双边之和。"""
    return HlCtx("BTC", ts_ms, mark_price, mark_price - 4, mark_price + 1, oi_base, 0.00125, 3.1e9)


def make_position(
    index: int = 0,
    size_base: float = 10.0,
    entry_price: float = BASE_PRICE,
    *,
    liq_price: float | None = None,
    leverage: float = 10.0,
    ts_ms: int = NOW_MS,
    mark_price: float = BASE_PRICE,
) -> HlPosition:
    """一个仓位；`size_base` 带符号。名义额与浮盈亏按 `mark_price` 算好。"""
    notional = abs(size_base) * mark_price
    return HlPosition(
        address=synthetic_address(index),
        symbol="BTC",
        ts_ms=ts_ms,
        size_base=size_base,
        entry_price=entry_price,
        position_usd=notional,
        unrealized_usd=size_base * (mark_price - entry_price),
        liq_price=liq_price,
        margin_mode="cross",
        leverage=leverage,
        margin_used_usd=notional / leverage,
        funding_since_open_usd=0.0,
    )


def make_account(
    index: int = 0,
    position: HlPosition | None = None,
    *,
    ts_ms: int = NOW_MS,
    account_value_usd: float = 1_000_000.0,
) -> HlAccountState:
    """一个地址的账户状态；`position` 为 None 表示没有仓位。"""
    positions = () if position is None else (position,)
    notional = sum(p.position_usd for p in positions)
    return HlAccountState(
        address=synthetic_address(index),
        ts_ms=ts_ms,
        account_value_usd=account_value_usd,
        total_ntl_usd=notional,
        maint_margin_usd=notional * 0.0125,
        withdrawable_usd=max(0.0, account_value_usd - notional / 10),
        positions=positions,
        n_positions=len(positions),
    )


def make_position_cur(
    index: int = 0,
    position: HlPosition | None = None,
    *,
    ts_ms: int = NOW_MS,
    account_value_usd: float = 1_000_000.0,
) -> HlPositionCur:
    """落库用的最新状态；数值与 `make_account` 一致。"""
    state = make_account(index, position, ts_ms=ts_ms, account_value_usd=account_value_usd)
    return HlPositionCur(
        address=state.address,
        symbol="BTC",
        ts_ms=ts_ms,
        position=position,
        account_value_usd=state.account_value_usd,
        total_ntl_usd=state.total_ntl_usd,
        maint_margin_usd=state.maint_margin_usd,
        withdrawable_usd=state.withdrawable_usd,
        n_positions=state.n_positions,
    )


def make_tracked(
    position: HlPosition,
    *,
    tier: HlTier = "hot",
    tag: HlTag | None = None,
    is_whale: bool = False,
    last_ok_ms: int | None = None,
) -> TrackedPosition:
    """计算器的输入单位；`last_ok_ms` 缺省等于仓位时刻。"""
    ok_ms = position.ts_ms if last_ok_ms is None else last_ok_ms
    return TrackedPosition(position, tier, tag, is_whale, 1_000_000.0, ok_ms)


def make_address_row(index: int = 0, *, tier: HlTier = "hot", **overrides: Any) -> HlAddress:
    """登记表的一行；其余字段用关键字覆盖。"""
    fields: dict[str, Any] = {
        "address": synthetic_address(index),
        "source": "leaderboard",
        "first_seen_ms": NOW_MS - 86_400_000,
        "tier": tier,
        **overrides,
    }
    return HlAddress(**fields)


def make_trade(
    tid: int,
    buyer: int,
    seller: int,
    size_base: float = 1.0,
    price: float = BASE_PRICE,
    *,
    taker_side: TakerSide = "buy",
    ts_ms: int = NOW_MS,
) -> HlTrade:
    """一笔公开成交；买卖双方用合成地址的编号。"""
    return HlTrade(
        "BTC", ts_ms, price, size_base, taker_side, synthetic_address(buyer),
        synthetic_address(seller), tid, f"0x{tid:064x}",
    )  # fmt: skip


def make_fill(
    index: int,
    tid: int,
    side: TakerSide,
    size_base: float,
    start_position_base: float,
    *,
    closed_pnl_usd: float = 0.0,
    ts_ms: int = NOW_MS,
    **overrides: Any,
) -> HlFill:
    """一笔成交明细；其余字段用关键字覆盖（如 `liq_user`、`crossed`）。"""
    fields: dict[str, Any] = {
        "address": synthetic_address(index),
        "symbol": "BTC",
        "ts_ms": ts_ms,
        "price": BASE_PRICE,
        "size_base": size_base,
        "side": side,
        "dir": "Open Long" if side == "buy" else "Open Short",
        "start_position_base": start_position_base,
        "closed_pnl_usd": closed_pnl_usd,
        "fee_usd": size_base * BASE_PRICE * 0.00035,
        "crossed": True,
        "oid": tid,
        "tid": tid,
        "hash": f"0x{tid:064x}",
        **overrides,
    }
    return HlFill(**fields)


def make_leader_row(
    index: int, *, account_value_usd: float = 500_000.0, month_pnl: float = 0.0,
    month_vlm: float = 1e7,
) -> HlLeaderRow:  # fmt: skip
    """排行榜的一行。"""
    month = LeaderWindow(month_pnl, month_pnl / account_value_usd * 100, month_vlm)
    quiet = LeaderWindow(0.0, 0.0, 0.0)
    all_time = LeaderWindow(month_pnl, 0.0, month_vlm)
    address = synthetic_address(index)
    return HlLeaderRow(address, account_value_usd, None, quiet, quiet, month, all_time)


def make_bar(
    open_ms: int, close: float = BASE_PRICE, *, venue: str = "binance", net: float = 1.0,
    vol: float = 10.0,
) -> MktBar1m:  # fmt: skip
    """一根永续 1 分钟条，振幅 $20；只有币安与 OKX 带买卖量（同真实情况的多数时段）。"""
    has_flow = venue in _FLOW_VENUES
    return MktBar1m(
        venue, "perp", "BTC", open_ms, close, close + 10, close - 10, close, vol,
        (vol + net) / 2 if has_flow else None, (vol - net) / 2 if has_flow else None,
    )  # fmt: skip


def make_bars(
    start_ms: int, closes: Sequence[float], *, venue: str = "binance", net: float = 1.0
) -> tuple[MktBar1m, ...]:
    """从 `start_ms` 起连续的 1 分钟条，每个收盘价一根。"""
    return tuple(
        make_bar(start_ms + i * _MINUTE_MS, close, venue=venue, net=net)
        for i, close in enumerate(closes)
    )


def make_oi_points(
    venue: CexVenue, start_ms: int, values: Sequence[float], *, res: DataRes = "5m"
) -> tuple[OiPoint, ...]:
    """从 `start_ms` 起按粒度排开的单边 OI 点。"""
    step = _RES_MS[res]
    return tuple(
        OiPoint(venue, "BTC", start_ms + i * step, value, value * BASE_PRICE, res)
        for i, value in enumerate(values)
    )


def make_ratio_points(
    venue: CexVenue,
    kind: RatioKind,
    start_ms: int,
    shares: Sequence[float],
    *,
    period: DataRes = "5m",
) -> tuple[RatioPoint, ...]:
    """从 `start_ms` 起按粒度排开的多头占比（0–1）。"""
    step = _RES_MS[period]
    return tuple(
        RatioPoint(venue, "BTC", kind, start_ms + i * step, period, share)
        for i, share in enumerate(shares)
    )
