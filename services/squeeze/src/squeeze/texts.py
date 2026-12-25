"""中文文案：`triggers`（命中了哪些因子）与 `action_hint`（阶段提示 + 命中项补充）。

文案是自拟的；因子名取自规则文件的 `label`，数值来自评分的命中项。纯函数。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from contract import HitCode, SqueezeRules, StageCode
from squeeze.scoring import FactorResult, Hit, ScoreResult
from squeeze.stage import stage_meta

NO_HIT_TEXT: Final = "未命中任何因子"


def _num(value: float | None, spec: str) -> str:
    return "—" if value is None else format(value, spec)


_HIT_TEXT: Final[Mapping[HitCode, Callable[[Hit], str]]] = MappingProxyType(
    {
        "f1.no_spot": lambda h: "本所无现货",
        "f1.interval": lambda h: f"费率 {_num(h.value, '.0f')}h 一结",
        "f2.ratio": lambda h: f"OI/成交额 {_num(h.value, '.2f')}",
        "f3.doi": lambda h: f"24h/48h 最大增幅 {_num(h.value, '+.1f')}%",
        "f4.funding": lambda h: f"单期费率 {_num(h.value, '.4f')}%",
        "f4.basis": lambda h: f"基差 {_num(h.value, '.2f')}%",
        "f5.ls_div": lambda h: f"大户/全体 {_num(h.value, '.2f')}",
        "f5.glb_ls": lambda h: f"全体多空比 {_num(h.value, '.2f')}",
        "f6.max_3d": lambda h: f"30 日内 3 日最大涨幅 {_num(h.value, '+.1f')}%",
        "f6.dd_7d": lambda h: f"7 日回撤 {_num(h.value, '.1f')}%",
    }
)

# 命中这些条件时，在阶段提示后追加一句；按此顺序、每类最多一句。
_HINT_ADDENDA: Final[tuple[tuple[HitCode, str], ...]] = (
    ("f4.funding", "负费率下空头在付费，轧空燃料充足。"),
    ("f1.no_spot", "本所没有现货，波动可能被放大，仓位从轻。"),
    ("f3.doi", "OI 价值快速上升（含涨价），留意放量时的方向选择。"),
)


def _factor_line(label: str, result: FactorResult) -> str:
    parts = "，".join(_HIT_TEXT[h.code](h) for h in result.hits)
    return f"{label} +{result.score}：{parts}"


def build_triggers(result: ScoreResult, rules: SqueezeRules) -> tuple[str, ...]:
    """每个得分的因子一行；一个都没命中时给占位文案（契约要求非空更便于前端渲染）。"""
    f = rules.factors
    labels = (f.f1.label, f.f2.label, f.f3.label, f.f4.label, f.f5.label, f.f6.label)
    lines = tuple(
        _factor_line(label, factor)
        for label, factor in zip(labels, result.factors, strict=True)
        if factor.hits
    )
    return lines or (NO_HIT_TEXT,)


def build_action_hint(stage_code: StageCode, result: ScoreResult, rules: SqueezeRules) -> str:
    """阶段提示（规则文件）+ 按命中项追加的补充说明。"""
    base = stage_meta(stage_code, rules).action_hint
    hit_codes = {h.code for h in result.hits}
    extras = "".join(text for code, text in _HINT_ADDENDA if code in hit_codes)
    return base + extras
