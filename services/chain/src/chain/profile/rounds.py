"""回合、画像统计、标签与画像名单（规格 5.6）：纯函数。逐笔切回合在 `chain.profile.walk`。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from chain.domain import FillHistory, HlAddress, HlFill, HlProfile, HlTag, PositionSide
from chain.profile.folding import unfold
from chain.profile.walk import is_perp_fill, walk
from chain.rules import ProfileRules

__all__ = [
    "FOLLOWED_TAGS",
    "Round",
    "build_profile",
    "build_profile_from",
    "classify",
    "is_perp_fill",
    "is_whale",
    "select_targets",
    "split_rounds",
]

_DAY_MS: Final = 86_400_000
_HOUR_MS: Final = 3_600_000
FOLLOWED_TAGS: Final[frozenset[HlTag]] = frozenset({"smart", "weak"})
"""动向事件按这两种标签报，所以空仓时画像也要接着刷新。"""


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
        for leg in walk(fills).finished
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
    return build_profile_from(
        address, FillHistory(fills=tuple(fills)), window_days=window_days, as_of_ms=as_of_ms,
        cursor_ms=cursor_ms, rules=rules,
    )  # fmt: skip


def build_profile_from(
    address: str,
    history: FillHistory,
    *,
    window_days: int,
    as_of_ms: int,
    cursor_ms: int,
    rules: ProfileRules,
) -> HlProfile:
    """同 `build_profile`，较早的部分从按小时的汇总读（做市地址，P6 规格 4.4）。

    没有汇总时与 `build_profile` 逐位相同；有汇总时窗口起点要是整点，见 `chain.profile.folding`。
    """
    start_ms = as_of_ms - window_days * _DAY_MS
    folded = unfold(history.hours, start_ms)
    known = [f for f in history.fills if f.ts_ms < as_of_ms and is_perp_fill(f)]
    walked = walk(known, folded.carried)
    closed = [leg for leg in walked.closed if leg.close_ms is not None and leg.close_ms >= start_ms]
    recent = [f for f in known if f.ts_ms >= start_ms]
    volume = folded.vlm_usd + sum(f.price * f.size_base for f in recent)
    maker = folded.maker_usd + sum(f.price * f.size_base for f in recent if not f.crossed)
    rounds_n = folded.rounds_n + len(closed)
    profile = HlProfile(
        address=address,
        window_days=window_days,
        as_of_ms=as_of_ms,
        rounds_n=rounds_n,
        win_rate_pct=_pct(folded.wins_n + sum(leg.net_pnl_usd > 0 for leg in closed), rounds_n),
        net_pnl_usd=folded.net_pnl_usd + sum(leg.net_pnl_usd for leg in closed),
        vlm_usd=volume,
        liq_n=folded.liq_n
        + sum(
            leg.liq_ms is not None and leg.liq_ms >= start_ms
            for leg in (*walked.finished, *walked.going.values())
        ),
        maker_pct=_pct(maker, volume),
        fills_n=folded.fills_n + len(recent),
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

    候选 = 热层 ∪ 排行榜近月盈利 / 亏损两端各 `leaderboard_top_n` / `leaderboard_bottom_n` 个 ∪ 带
    `smart` / `weak` 标签的（空仓也算：再开仓时动向事件要用这个标签；久不交易的刷新后自己会掉）；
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
    followed = [row for row in addresses if row.tag in FOLLOWED_TAGS]
    return tuple({row.address: row for row in (*hot, *winners, *losers, *followed)}.values())


def _pct(part: float, whole: float) -> float | None:
    return 100.0 * part / whole if whole > 0 else None
