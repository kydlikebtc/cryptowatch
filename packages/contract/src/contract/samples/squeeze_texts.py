"""样例候选行的「命中了哪些因子」与阶段提示，写法与妖币服务真正下发的文案逐字一致。

契约包不能依赖服务，这里只能另写一份；是否走样由 `services/squeeze/tests/test_contract_samples.py`
看着。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from itertools import groupby
from typing import Final

from contract.rules import SqueezeRules
from contract.squeeze import HitCode, TriggerHit

__all__ = ["action_hint", "triggers"]

_NO_HIT: Final = "未命中任何因子"
_HIT_TEXT: Final[dict[HitCode, Callable[[float], str]]] = {
    "f1.no_spot": lambda _: "本所无现货",
    "f1.interval": lambda v: f"费率 {v:.0f}h 一结",
    "f2.ratio": lambda v: f"OI/成交额 {v:.2f}",
    "f3.doi": lambda v: f"24h/48h 最大增幅 {v:+.1f}%",
    "f4.funding": lambda v: f"单期费率 {v:.4f}%",
    "f4.basis": lambda v: f"基差 {v:.2f}%",
    "f5.ls_div": lambda v: f"大户/全体 {v:.2f}",
    "f5.glb_ls": lambda v: f"全体多空比 {v:.2f}",
    "f6.max_3d": lambda v: f"30 日内 3 日最大涨幅 {v:+.1f}%",
    "f6.dd_7d": lambda v: f"7 日回撤 {v:.1f}%",
}
_ADDENDA: Final[tuple[tuple[HitCode, str], ...]] = (
    ("f4.funding", "负费率下空头在付费，轧空燃料充足。"),
    ("f1.no_spot", "本所没有现货，波动可能被放大，仓位从轻。"),
    ("f3.doi", "OI 价值快速上升（含涨价），留意放量时的方向选择。"),
)
"""命中这些条件时在阶段提示后追加的话，按此顺序。"""


def triggers(hits: Sequence[TriggerHit], rules: SqueezeRules) -> tuple[str, ...]:
    """每个得分的因子一行：名称、得分、各命中项的读数；一个都没命中时给占位文案。"""
    lines: list[str] = []
    for factor, group in groupby(hits, key=lambda hit: hit.code[:2]):
        rows = list(group)
        parts = "，".join(_HIT_TEXT[h.code](h.value or 0.0) for h in rows)
        label = getattr(rules.factors, factor).label
        lines.append(f"{label} +{sum(h.score for h in rows)}：{parts}")
    return tuple(lines) or (_NO_HIT,)


def action_hint(base: str, hits: Sequence[TriggerHit]) -> str:
    """阶段提示，加上按命中项追加的补充说明。"""
    codes = {hit.code for hit in hits}
    return base + "".join(text for code, text in _ADDENDA if code in codes)
