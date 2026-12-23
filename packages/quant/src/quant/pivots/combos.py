"""疑似拐点的组合库与每周重估（P4 规格 6.4）。

一周里两个方向各有 120 个组合同时受检，只看单个 p 值必然挑出碰巧好看的，所以三道门槛缺一不可：
样本数、Wilson 下界高出基准率一截、BH-FDR 按当周全部组合（两个方向合计）计；再加连续两周的防抖。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Final

from common.logging import get_logger
from quant.pivots.conditions import CONDITION_IDS, ConditionId, ConditionValue
from quant.pivots.models import ComboRules
from quant.pivots.truth import PivotKind, PivotRow, counted_rows
from quant.series import DAY_MS, TF_MS, bucket_open
from quant.stats.binom import binom_sf
from quant.stats.fdr import bh_reject
from quant.stats.wilson import wilson_interval

__all__ = ["ComboStat", "active_hits", "combo_id", "combos_of", "reestimate"]

_log = get_logger(__name__)

_SEP: Final = "+"
_GATE: Final[ConditionId] = "X1"
_WEEK_MS: Final = TF_MS["1w"]


@dataclass(frozen=True, slots=True)
class ComboStat:
    """某个组合在某一周的重估结果（`p4_pivot_combo_stats` 的一行）。

    Attributes:
        week_ms: 周一 00:00 UTC，也是统计的截止时刻。
        combo_id: 见 `combo_id()`。
        kind: 方向。
        n / hits: 组合全部成立且已决的行数 / 其中命中数（口径见 `truth.counted_rows`）。
        precision / lb: 命中率与 Wilson 95% 下界，0–1；`n = 0` 为 None。
        lift: `precision ÷ 样本行基准率`；缺任一项为 None。
        p: 单侧二项检验 p 值（原假设 = 基准率）；`n = 0` 为 None。
        qualified: 本周是否同时满足 n、下界、FDR 三个条件。
        active: 防抖之后是否激活。
        streak: 连续达标（正）或连续不达标（负）的周数。
        activated_ms: 本次激活的时刻；之后才出现的行算样本外；未激活为 None。
    """

    week_ms: int
    combo_id: str
    kind: PivotKind
    n: int
    hits: int
    precision: float | None
    lb: float | None
    lift: float | None
    p: float | None
    qualified: bool
    active: bool
    streak: int
    activated_ms: int | None


@dataclass(frozen=True, slots=True)
class _Tally:
    """一个组合本周的计数与检验；`p` / `lb` 在 n = 0 或没有基准率时为 None。"""

    n: int
    hits: int
    lb: float | None
    p: float | None


def combo_id(conditions: Sequence[ConditionId]) -> str:
    """组合标识：按条件编号升序用 `+` 连接，如 `X2+X5+X8`；与传入顺序无关。

    Raises:
        ValueError: 没有条件，或条件重复。
    """
    if not conditions:
        raise ValueError("组合至少要有一个条件")
    if len(set(conditions)) != len(conditions):
        raise ValueError(f"组合里的条件不许重复: {list(conditions)}")
    return _SEP.join(sorted(conditions, key=CONDITION_IDS.index))


def combos_of(rules: ComboRules, history_days: int) -> tuple[tuple[ConditionId, ...], ...]:
    """当前参与重估的全部组合（默认 9 个条件取 2 或 3，共 120 个）。

    `delayed_conditions` 里累积天数已够 `history_days` 的条件一并加入。顺序固定：先少后多、按编号。
    """
    ready = [cid for cid, need in rules.delayed_conditions.items() if history_days >= need]
    pool = sorted((*rules.conditions, *ready), key=CONDITION_IDS.index)
    return tuple(combo for size in sorted(set(rules.sizes)) for combo in combinations(pool, size))


def _tally(
    rows: Sequence[Mapping[ConditionId, bool | None]],
    verdicts: Sequence[bool],
    combo: Sequence[ConditionId],
    base_rate: float | None,
) -> _Tally:
    """组合全部成立的行数与命中数；任一条件不可用（None）的行不算成立，自然不进分母。"""
    held = [hit for row, hit in zip(rows, verdicts, strict=True) if all(row[c] for c in combo)]
    n, hits = len(held), sum(held)
    interval = wilson_interval(hits, n)
    return _Tally(
        n=n,
        hits=hits,
        lb=None if interval is None else interval[0],
        p=binom_sf(hits, n, base_rate) if n and base_rate is not None else None,
    )


def _tallies(
    rows: Sequence[PivotRow], combos: Sequence[tuple[ConditionId, ...]], base_rate: float | None
) -> list[tuple[tuple[ConditionId, ...], _Tally]]:
    """一个方向上每个组合的计数与检验。"""
    hits = [{c.id: c.hit for c in row.conditions} for row in rows]
    verdicts = [bool(row.is_pivot) for row in rows]
    return [(combo, _tally(hits, verdicts, combo, base_rate)) for combo in combos]


def _check_previous(
    previous: Sequence[ComboStat], kinds: Collection[PivotKind], week_ms: int
) -> None:
    if bucket_open(week_ms, "1w") != week_ms:
        raise ValueError(f"week_ms 必须是周一 00:00 UTC: {week_ms}")
    if any(stat.week_ms != week_ms - _WEEK_MS for stat in previous):
        raise ValueError(f"previous 必须恰好是上一周的结果: {week_ms - _WEEK_MS}")
    if any(stat.kind not in kinds for stat in previous):
        raise ValueError(f"previous 的方向必须在 {list(kinds)} 之内")


def _debounced(
    before: ComboStat | None, qualified: bool, week_ms: int, weeks: int
) -> tuple[bool, int, int | None]:
    """（是否激活, 连续周数, 激活时刻）：连续 `weeks` 周同一结论才切换。"""
    streak, active, since = (0, False, None) if before is None else (
        before.streak, before.active, before.activated_ms,
    )  # fmt: skip
    if qualified:
        streak = max(streak, 0) + 1
        if not active and streak >= weeks:
            return True, streak, week_ms
        return active, streak, since
    streak = min(streak, 0) - 1
    return (False, streak, None) if streak <= -weeks else (active, streak, since)


def reestimate(
    rows: Sequence[PivotRow],
    previous: Sequence[ComboStat],
    week_ms: int,
    base_rates: Mapping[PivotKind, float | None],
    combos: Sequence[tuple[ConditionId, ...]],
    rules: ComboRules,
) -> tuple[ComboStat, ...]:
    """一周一次的重估，全部方向一起做：只用 `decided_ms ∈ (week_ms − window_d, week_ms]` 的行。

    组合里任一条件取值为 None 的行不进该组合的分母。BH-FDR 按当周**全部**组合计：两个方向合在一起
    校正，分开各做一次等于把门槛放宽一倍。连续 `streak_weeks` 周达标才激活、连续 `streak_weeks`
    周不达标才停用。

    Args:
        previous: 上一周的结果（各方向放在一起）；首次运行为空。
        base_rates: 要估的方向 → 本窗口样本行基准率（0–1）；为 None 的方向全部不达标。

    Returns:
        按（方向，组合）排列，方向的顺序同 `base_rates`。

    Raises:
        ValueError: `week_ms` 不是周一零点，或 `previous` 不是上一周的结果、混进了没有要估的方向。
    """
    _check_previous(previous, base_rates.keys(), week_ms)
    from_ms = week_ms - rules.window_d * DAY_MS
    seen = {k: counted_rows(rows, k, as_of_ms=week_ms, from_ms=from_ms) for k in base_rates}
    tested = [
        (kind, combo, tally)
        for kind, rate in base_rates.items()
        for combo, tally in _tallies(seen[kind], combos, rate)
    ]
    # 没有样本的组合也是「受检的假设」，按 p = 1 参与校正，不许从分母里悄悄拿掉。
    passed = bh_reject([1.0 if t.p is None else t.p for _, _, t in tested], rules.fdr_q)
    before = {(stat.kind, stat.combo_id): stat for stat in previous}
    stats = tuple(
        _stat(combo_id(combo), tally, fdr_ok, before, kind, week_ms, base_rates[kind], rules)
        for (kind, combo, tally), fdr_ok in zip(tested, passed, strict=True)
    )
    _log.info(
        "pivot_combos_reestimated",
        week_ms=week_ms,
        rows={kind: len(counted) for kind, counted in seen.items()},
        base_rates=dict(base_rates),
        combos=len(stats),
        fdr_passed=sum(passed),
        qualified=[f"{s.kind}:{s.combo_id}" for s in stats if s.qualified],
        active=[f"{s.kind}:{s.combo_id}" for s in stats if s.active],
    )
    return stats


def _stat(
    name: str,
    tally: _Tally,
    fdr_ok: bool,
    before: Mapping[tuple[PivotKind, str], ComboStat],
    kind: PivotKind,
    week_ms: int,
    base_rate: float | None,
    rules: ComboRules,
) -> ComboStat:
    qualified = (
        fdr_ok
        and base_rate is not None
        and tally.lb is not None
        and tally.n >= rules.min_n
        and tally.lb > base_rate * rules.lift_floor
    )
    precision = tally.hits / tally.n if tally.n else None
    active, streak, since = _debounced(
        before.get((kind, name)), qualified, week_ms, rules.streak_weeks
    )
    return ComboStat(
        week_ms=week_ms,
        combo_id=name,
        kind=kind,
        n=tally.n,
        hits=tally.hits,
        precision=precision,
        lb=tally.lb,
        lift=precision / base_rate if precision is not None and base_rate else None,
        p=tally.p,
        qualified=qualified,
        active=active,
        streak=streak,
        activated_ms=since,
    )


def active_hits(
    conditions: Sequence[ConditionValue], stats: Sequence[ComboStat], limit: int
) -> tuple[ComboStat, ...]:
    """当前这根 4H 条命中的已激活组合：按 Wilson 下界降序取前 `limit` 个。

    组合只在样本行上统计过，所以门槛 X1 不成立时一个都不算命中。

    Raises:
        ValueError: `limit` 为负。
    """
    if limit < 0:
        raise ValueError(f"limit 不能为负: {limit}")
    held = {c.id for c in conditions if c.hit}
    if _GATE not in held:
        return ()
    found = [s for s in stats if s.active and held.issuperset(s.combo_id.split(_SEP))]
    return tuple(sorted(found, key=lambda s: (-(s.lb or 0.0), s.combo_id))[:limit])
