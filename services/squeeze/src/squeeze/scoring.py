"""6 因子评分（规格 4.2）：纯函数，阈值全部来自 `SqueezeRules`。

约定：缺失输入（None）的条件不得分、不产生命中项；分档取第一个命中的档位；总分封顶。
少算了分的因子由 `missing_factors` 列出来，页面据此写明分数偏低。
每个命中项（`Hit`）带代码、得分与触发值，文案由 `squeeze.texts` 生成；`HitCode` 只在契约里定义。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from contract import (
    F1Rule,
    F2Rule,
    F3Rule,
    F4Rule,
    F5Rule,
    F6Rule,
    FactorId,
    FactorScores,
    HitCode,
    ScoreTier,
    SqueezeRules,
)


@dataclass(frozen=True, slots=True)
class ScoreInput:
    """评分所需的全部输入；None 表示缺失。"""

    has_spot: bool
    fr_int_h: int | None = None
    oi_m: float | None = None
    oi_vol_ratio: float | None = None
    doi_24h_pct: float | None = None
    doi_48h_pct: float | None = None
    funding_pct: float | None = None
    basis_pct: float | None = None
    ls_div: float | None = None
    glb_ls: float | None = None
    max_3d_30d_pct: float | None = None
    dd_7d_pct: float | None = None


FACTOR_INPUTS: Final[Mapping[FactorId, tuple[str, ...]]] = MappingProxyType(
    {
        "f1": ("fr_int_h",),
        "f2": ("oi_m", "oi_vol_ratio"),
        "f3": ("doi_24h_pct", "doi_48h_pct"),
        "f4": ("funding_pct", "basis_pct"),
        "f5": ("ls_div", "glb_ls"),
        "f6": ("max_3d_30d_pct", "dd_7d_pct"),
    }
)
"""每个因子用到的可缺输入，值是 `ScoreInput` 的字段名。F1 另外还要看现货清单取没取到。"""


@dataclass(frozen=True, slots=True)
class Hit:
    """一个命中的加分条件。"""

    code: HitCode
    score: int
    value: float | None = None

    @property
    def factor(self) -> FactorId:
        return self.code.split(".")[0]  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class FactorResult:
    """单个因子的得分与命中项。"""

    hits: tuple[Hit, ...] = ()

    @property
    def score(self) -> int:
        return sum(h.score for h in self.hits)


@dataclass(frozen=True, slots=True)
class ScoreResult:
    """6 个因子的结果与封顶后的总分。"""

    factors: tuple[FactorResult, ...]
    score_cap: int

    @property
    def raw_total(self) -> int:
        return sum(f.score for f in self.factors)

    @property
    def total(self) -> int:
        return min(self.score_cap, self.raw_total)

    @property
    def hits(self) -> tuple[Hit, ...]:
        return tuple(h for f in self.factors for h in f.hits)

    @property
    def factor_scores(self) -> FactorScores:
        f1, f2, f3, f4, f5, f6 = (f.score for f in self.factors)
        return FactorScores(f1=f1, f2=f2, f3=f3, f4=f4, f5=f5, f6=f6)


def _first_tier(
    tiers: Sequence[ScoreTier], value: float | None, hit: Callable[[float, float], bool]
) -> int:
    """第一个命中的档位的分值；缺失或都不命中为 0。"""
    if value is None:
        return 0
    return next((t.score for t in tiers if hit(value, t.threshold)), 0)


def _result(*hits: Hit) -> FactorResult:
    return FactorResult(tuple(h for h in hits if h.score > 0))


def score_f1(has_spot: bool, fr_int_h: int | None, rule: F1Rule) -> FactorResult:
    """F1 盘面结构：无现货加分，可与费率结算间隔加分叠加。"""
    no_spot = 0 if has_spot else rule.no_spot_score
    interval = next((s.score for s in rule.interval_scores if s.interval_h == fr_int_h), 0)
    return _result(
        Hit("f1.no_spot", no_spot),
        Hit("f1.interval", interval, None if fr_int_h is None else float(fr_int_h)),
    )


def score_f2(oi_m: float | None, oi_vol_ratio: float | None, rule: F2Rule) -> FactorResult:
    """F2 中小盘换手：仅 OI ≤ 上限时按 OI ÷ 24h 成交额分档。"""
    if oi_m is None or oi_m > rule.max_oi_m:
        return FactorResult()
    score = _first_tier(rule.ratio_lt, oi_vol_ratio, lambda v, t: v < t)
    return _result(Hit("f2.ratio", score, oi_vol_ratio))


def score_f3(doi_24h_pct: float | None, doi_48h_pct: float | None, rule: F3Rule) -> FactorResult:
    """F3 OI 暴增：24h 与 48h 变化取大者分档。"""
    known = [v for v in (doi_24h_pct, doi_48h_pct) if v is not None]
    doi = max(known) if known else None
    return _result(Hit("f3.doi", _first_tier(rule.doi_gte, doi, lambda v, t: v >= t), doi))


def score_f4(funding_pct: float | None, basis_pct: float | None, rule: F4Rule) -> FactorResult:
    """F4 费率与基差：负费率分档；基差足够负时再加分（两者独立判定）。"""
    funding = _first_tier(rule.funding_lte, funding_pct, lambda v, t: v <= t)
    basis = rule.basis_bonus if basis_pct is not None and basis_pct <= rule.basis_lte_pct else 0
    return _result(Hit("f4.funding", funding, funding_pct), Hit("f4.basis", basis, basis_pct))


def score_f5(ls_div: float | None, glb_ls: float | None, rule: F5Rule) -> FactorResult:
    """F5 筹码背离：大户 ÷ 全体多空比分档；全体多空比偏空时再加分（两者独立判定，同 F4 / F6）。"""
    div = _first_tier(rule.ls_div_gte, ls_div, lambda v, t: v >= t)
    bonus = rule.glb_ls_bonus if glb_ls is not None and glb_ls < rule.glb_ls_lt else 0
    return _result(Hit("f5.ls_div", div, ls_div), Hit("f5.glb_ls", bonus, glb_ls))


def score_f6(max_3d_30d_pct: float | None, dd_7d_pct: float | None, rule: F6Rule) -> FactorResult:
    """F6 基因与洗盘：历史爆发力分档；近 7 日回撤落在区间内再加分（两者独立判定）。"""
    gene = _first_tier(rule.max_3d_gte, max_3d_30d_pct, lambda v, t: v >= t)
    in_range = dd_7d_pct is not None and rule.dd_7d_min_pct <= dd_7d_pct <= rule.dd_7d_max_pct
    return _result(
        Hit("f6.max_3d", gene, max_3d_30d_pct),
        Hit("f6.dd_7d", rule.dd_bonus if in_range else 0, dd_7d_pct),
    )


def score_all(inp: ScoreInput, rules: SqueezeRules) -> ScoreResult:
    """算出 6 个因子的得分与封顶后的总分。"""
    f = rules.factors
    return ScoreResult(
        factors=(
            score_f1(inp.has_spot, inp.fr_int_h, f.f1),
            score_f2(inp.oi_m, inp.oi_vol_ratio, f.f2),
            score_f3(inp.doi_24h_pct, inp.doi_48h_pct, f.f3),
            score_f4(inp.funding_pct, inp.basis_pct, f.f4),
            score_f5(inp.ls_div, inp.glb_ls, f.f5),
            score_f6(inp.max_3d_30d_pct, inp.dd_7d_pct, f.f6),
        ),
        score_cap=rules.score_cap,
    )


def missing_factors(inp: ScoreInput, *, spot_known: bool) -> tuple[FactorId, ...]:
    """有输入缺失的因子，升序。

    缺一项就列出，不必全缺：每个因子的几项各自计分，缺的那一项按 0 分算，这个因子就可能偏低。
    与「掉档不采信」（`squeeze.spells.understated`）是同一个判断，页面看到的与信号用的说法一致。
    """
    return tuple(
        factor
        for factor, names in FACTOR_INPUTS.items()
        if any(getattr(inp, name) is None for name in names) or (factor == "f1" and not spot_known)
    )
