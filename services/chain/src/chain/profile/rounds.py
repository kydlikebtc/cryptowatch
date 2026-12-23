"""回合切分与画像统计（规格 5.6）：纯函数。

仓位一律以成交明细自带的 `start_position_base` 为准，不自己累加：明细可能从中间开始（窗口起点之前
就有仓位、接口只保留最近 10,000 条），也可能中间缺一段（两次增量之间成交超过保留条数）。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import groupby
from typing import Final

from chain.domain import HlAddress, HlFill, HlProfile, HlTag, PositionSide
from chain.rules import ProfileRules

__all__ = [
    "Round",
    "build_profile",
    "classify",
    "is_perp_fill",
    "is_whale",
    "select_targets",
    "split_rounds",
]

_DAY_MS: Final = 86_400_000
_HOUR_MS: Final = 3_600_000
_UNIT_DIGITS: Final = 9
"""仓位换成 1e-9 的整数单位再比较：接口的数量精度不超过 8 位小数，整数加减没有浮点误差。"""
_NON_PERP_PREFIXES: Final = ("@", "#", "+")


@dataclass(frozen=True, slots=True)
class Round:
    """一个已平回合：同一标的的仓位从 0 到回到 0 或反手。

    Attributes:
        open_ms: 回合开始；窗口起点之前就有的仓位看不到开头，为 None（照样计入）。
        net_pnl_usd: Σ 已实现盈亏 − Σ 手续费（手续费缺失的按 0，并在画像里不单独标注）。
        liquidated: 回合里出现过自己被强平的成交。
    """

    symbol: str
    side: PositionSide
    open_ms: int | None
    close_ms: int
    net_pnl_usd: float
    fills_n: int
    liquidated: bool


@dataclass(frozen=True, slots=True)
class _Move:
    """一笔成交和它前后的仓位（整数单位，带符号）。"""

    fill: HlFill
    before: int
    after: int


@dataclass(frozen=True, slots=True)
class _Leg:
    """走到一半的回合。`close_ms` 为 None 表示还没平，或者中间断档、看不到是怎么平的。"""

    symbol: str
    side: PositionSide
    open_ms: int | None
    close_ms: int | None = None
    net_pnl_usd: float = 0.0
    fills_n: int = 0
    liq_ms: int | None = None


def is_perp_fill(fill: HlFill) -> bool:
    """是不是永续成交；现货为 False，不参与画像。

    按官方文档的 `coin` 写法：现货是 `PURR/USDC` 或 `@{序号}`，结果类代币是 `#{编码}`（代币名
    `+{编码}`）；永续是裸的标的名，第三方部署的永续是 `{dex}:{标的}`，同样算永续。
    """
    return "/" not in fill.symbol and not fill.symbol.startswith(_NON_PERP_PREFIXES)


def split_rounds(fills: Sequence[HlFill]) -> tuple[Round, ...]:
    """把一个地址的成交明细按标的切成已平回合，按 `(close_ms, symbol)` 升序。

    反手的那一笔同时结束旧回合、开始新回合：它的已实现盈亏归旧回合，手续费按平掉与新开的数量分摊。
    现货成交先剔除；还没平掉的回合不输出。同一毫秒内按仓位首尾相接排（`tid` 是哈希，不代表先后），
    接不上的再按 `tid` 排序。

    明细中间缺了一段时：缺口之后仓位为 0 或方向相反，说明旧回合在缺口里平掉了，盈亏不完整，丢弃；
    仍是同方向的当作同一个回合继续。

    Args:
        fills: 同一地址，顺序不限。
    """
    closed = [
        Round(
            symbol=leg.symbol,
            side=leg.side,
            open_ms=leg.open_ms,
            close_ms=leg.close_ms,
            net_pnl_usd=leg.net_pnl_usd,
            fills_n=leg.fills_n,
            liquidated=leg.liq_ms is not None,
        )
        for leg in _walk(fills)
        if leg.close_ms is not None
    ]
    return tuple(sorted(closed, key=lambda r: (r.close_ms, r.symbol)))


def build_profile(
    address: str,
    fills: Sequence[HlFill],
    *,
    window_days: int,
    as_of_ms: int,
    cursor_ms: int,
    rules: ProfileRules,
) -> HlProfile:
    """一个窗口的统计：`[as_of_ms − window_days 天, as_of_ms)` 内的永续成交与在其中平掉的回合。

    `window_days` 等于 `rules.window_days` 时调用 `classify` 打标签，否则 `tag` 为 None。
    挂单占比按成交额计。净盈亏是已平回合的合计；被强平次数按回合数：一次强平拆成多笔成交只算
    一次，仓位还没平完的也算。`fills` 可以多给：`as_of_ms` 及以后的一律不看，窗口之前的只用来找
    回合的开头。
    """
    start_ms = as_of_ms - window_days * _DAY_MS
    known = [f for f in fills if f.ts_ms < as_of_ms and is_perp_fill(f)]
    legs = _walk(known)
    closed = [leg for leg in legs if leg.close_ms is not None and leg.close_ms >= start_ms]
    recent = [f for f in known if f.ts_ms >= start_ms]
    volume = sum(f.price * f.size_base for f in recent)
    maker = sum(f.price * f.size_base for f in recent if not f.crossed)
    profile = HlProfile(
        address=address,
        window_days=window_days,
        as_of_ms=as_of_ms,
        rounds_n=len(closed),
        win_rate_pct=_pct(sum(leg.net_pnl_usd > 0 for leg in closed), len(closed)),
        net_pnl_usd=sum(leg.net_pnl_usd for leg in closed),
        vlm_usd=volume,
        liq_n=sum(leg.liq_ms is not None and leg.liq_ms >= start_ms for leg in legs),
        maker_pct=_pct(maker, volume),
        fills_n=len(recent),
        tag=None,
        rule_version=rules.rule_version,
        cursor_ms=cursor_ms,
    )
    if window_days != rules.window_days:
        return profile
    return replace(profile, tag=classify(profile, rules))


def classify(profile: HlProfile, rules: ProfileRules) -> HlTag:
    """按 mm → smart → weak → neutral 的顺序判定，命中即止（规格 5.6 的门槛，实验规则）。"""
    if _is_market_maker(profile, rules):
        return "mm"
    if _is_smart(profile, rules):
        return "smart"
    if _is_weak(profile, rules):
        return "weak"
    return "neutral"


def is_whale(btc_ntl_usd: float | None, rules: ProfileRules) -> bool:
    """配置标的的名义额 ≥ `whale.min_usd`；未知为 False。"""
    return btc_ntl_usd is not None and btc_ntl_usd >= rules.whale.min_usd


def select_targets(
    addresses: Sequence[HlAddress], profiles: Sequence[HlProfile], now_ms: int, rules: ProfileRules
) -> tuple[str, ...]:
    """这一轮该做画像增量的地址，按优先级排列，至多 `select.max_addresses` 个。

    候选 = 热层 ∪ 排行榜近月盈利 / 亏损两端各 `leaderboard_top_n` / `leaderboard_bottom_n` 个；
    从未画像的在前（按名义额降序），其后是距上次超过 `refresh_h` 小时的（最旧的在前）；
    刚更新过的不列。规则版本变了的视同到期。
    """
    done = {p.address: p for p in profiles if p.window_days == rules.window_days}
    candidates = _candidates(addresses, rules)
    fresh_after = now_ms - rules.select.refresh_h * _HOUR_MS
    never = [row for row in candidates if row.address not in done]
    stale = [
        done[row.address]
        for row in candidates
        if row.address in done and _is_due(done[row.address], fresh_after, rules)
    ]
    ordered = [
        *(r.address for r in sorted(never, key=lambda r: (-(r.btc_ntl_usd or 0.0), r.address))),
        *(p.address for p in sorted(stale, key=lambda p: (p.as_of_ms, p.address))),
    ]
    return tuple(ordered[: rules.select.max_addresses])


# ---------------------------------------------------------------- 标签与名单


def _is_market_maker(profile: HlProfile, rules: ProfileRules) -> bool:
    limits = rules.mm
    quoting = profile.maker_pct is not None and profile.maker_pct >= limits.min_maker_pct
    return profile.fills_n >= limits.min_fills or (
        quoting and profile.rounds_n >= limits.min_rounds
    )


def _is_smart(profile: HlProfile, rules: ProfileRules) -> bool:
    limits, win_rate = rules.smart, profile.win_rate_pct
    return (
        profile.rounds_n >= limits.min_rounds
        and win_rate is not None
        and win_rate >= limits.min_win_rate_pct
        and profile.net_pnl_usd >= limits.min_net_pnl_usd
        and profile.liq_n <= limits.max_liq_n
    )


def _is_weak(profile: HlProfile, rules: ProfileRules) -> bool:
    limits, win_rate = rules.weak, profile.win_rate_pct
    losing = (
        profile.rounds_n >= limits.min_rounds
        and win_rate is not None
        and win_rate <= limits.max_win_rate_pct
        and profile.net_pnl_usd <= limits.max_net_pnl_usd
    )
    return losing or profile.liq_n >= limits.min_liq_n


def _is_due(profile: HlProfile, fresh_after: float, rules: ProfileRules) -> bool:
    return profile.as_of_ms < fresh_after or profile.rule_version != rules.rule_version


def _candidates(addresses: Sequence[HlAddress], rules: ProfileRules) -> tuple[HlAddress, ...]:
    ranked = sorted(
        ((row.month_pnl_usd, row.address, row) for row in addresses if row.month_pnl_usd),
        key=lambda item: item[:2],
    )
    losers = [row for pnl, _, row in ranked if pnl < 0][: rules.select.leaderboard_bottom_n]
    winners = [row for pnl, _, row in reversed(ranked) if pnl > 0][: rules.select.leaderboard_top_n]
    hot = [row for row in addresses if row.tier == "hot"]
    return tuple({row.address: row for row in (*hot, *winners, *losers)}.values())


# ---------------------------------------------------------------- 切分


def _pct(part: float, whole: float) -> float | None:
    return 100.0 * part / whole if whole > 0 else None


def _units(value: float) -> int:
    """`repr` 还原出接口给的十进制写法，再换成整数单位。"""
    return int(Decimal(repr(value)).scaleb(_UNIT_DIGITS).to_integral_value())


def _move(fill: HlFill) -> _Move:
    before, size = _units(fill.start_position_base), _units(fill.size_base)
    return _Move(fill, before, before + (size if fill.side == "buy" else -size))


def _walk(fills: Iterable[HlFill]) -> tuple[_Leg, ...]:
    """所有回合，含还没平的与因断档看不到结局的。"""
    moves = [_move(fill) for fill in fills if is_perp_fill(fill)]
    ordered = sorted(
        (move for move in moves if move.before != move.after),
        key=lambda m: (m.fill.symbol, m.fill.ts_ms, m.fill.tid),
    )
    legs: list[_Leg] = []
    for _, group in groupby(ordered, key=lambda m: m.fill.symbol):
        current: _Leg | None = None
        for move in _in_position_order(group):
            current, finished = _step(current, move)
            legs.extend(finished)
        if current is not None:
            legs.append(current)
    return tuple(legs)


def _in_position_order(moves: Iterable[_Move]) -> list[_Move]:
    """一个标的的成交，时间升序；同一毫秒内的按仓位首尾相接。"""
    out: list[_Move] = []
    for _, group in groupby(moves, key=lambda m: m.fill.ts_ms):
        waiting = list(group)
        while waiting:
            chosen = _next_move(waiting, out[-1].after if out else None)
            waiting = [move for move in waiting if move is not chosen]
            out.append(chosen)
    return out


def _next_move(waiting: Sequence[_Move], position: int | None) -> _Move:
    """接着当前仓位的那一笔；有好几笔都接得上时，先走后面还有得接的。

    没有接得上的（第一笔，或前面缺了一段）就找链头：从这个仓位出发的比回到它的多。
    首尾成环、看不出链头时从 0 仓位开始。
    """
    if len(waiting) == 1:
        return waiting[0]
    starts = Counter(move.before for move in waiting)
    ends = Counter(move.after for move in waiting)
    options = (
        [move for move in waiting if move.before == position]
        or [move for move in waiting if starts[move.before] > ends[move.before]]
        or [move for move in waiting if move.before == 0]
        or waiting
    )
    return next((move for move in options if starts[move.after]), options[0])


def _step(current: _Leg | None, move: _Move) -> tuple[_Leg | None, tuple[_Leg, ...]]:
    """走一笔成交；返回（进行中的回合，刚结束的回合）。"""
    fill = move.fill
    fee = fill.fee_usd or 0.0
    lost: tuple[_Leg, ...] = ()
    if current is not None and (move.before == 0 or _side(move.before) != current.side):
        lost, current = (current,), None
    if move.before == 0:
        opened = _Leg(fill.symbol, _side(move.after), fill.ts_ms)
        return _add(opened, fill, fill.closed_pnl_usd - fee), lost
    leg = current or _Leg(fill.symbol, _side(move.before), None)
    if move.after == 0:
        closed = _add(leg, fill, fill.closed_pnl_usd - fee)
        return None, (*lost, replace(closed, close_ms=fill.ts_ms))
    if _side(move.after) == leg.side:
        return _add(leg, fill, fill.closed_pnl_usd - fee), lost
    closing_fee = fee * abs(move.before) / abs(move.after - move.before)
    closed = _add(leg, fill, fill.closed_pnl_usd - closing_fee)
    opened = _Leg(fill.symbol, _side(move.after), fill.ts_ms, None, closing_fee - fee, 1)
    return opened, (*lost, replace(closed, close_ms=fill.ts_ms))


def _side(position: int) -> PositionSide:
    return "long" if position > 0 else "short"


def _add(leg: _Leg, fill: HlFill, net_pnl_usd: float) -> _Leg:
    return replace(
        leg,
        net_pnl_usd=leg.net_pnl_usd + net_pnl_usd,
        fills_n=leg.fills_n + 1,
        liq_ms=fill.ts_ms if fill.liq_user == fill.address else leg.liq_ms,
    )
