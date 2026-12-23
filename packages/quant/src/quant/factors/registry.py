"""因子函数的查找：导入六个族模块（各自用装饰器登记），按 `fn` 名取函数。

写因子函数的人**不改这个文件**：函数写在各自的族模块里，用 `quant.factors.declare.factor` 登记。
查不到、或只有签名桩（`ready=False`）时返回 None，面板把该因子记为 `reason=disabled`。
"""

from __future__ import annotations

from quant.factors import external, flow, options, positioning, structure, vol
from quant.factors.declare import declared
from quant.factors.spec import FactorFn, FactorSet, Family

__all__ = ["FAMILY_MODULES", "lookup", "unready"]

FAMILY_MODULES: dict[Family, str] = {
    "F": flow.__name__,
    "P": positioning.__name__,
    "O": options.__name__,
    "V": vol.__name__,
    "S": structure.__name__,
    "E": external.__name__,
}
"""族 → 该族因子函数所在的模块全名。"""


def lookup(name: str) -> FactorFn | None:
    """按规则文件的 `fn` 名取函数；没有登记或还没实现时为 None。"""
    entry = declared().get(name)
    return entry.fn if entry is not None and entry.ready else None


def unready(factors: FactorSet) -> tuple[str, ...]:
    """已启用但函数还不可用的因子 id（按规则文件顺序）；启动时记日志、研究报告首页列出。"""
    return tuple(s.id for s in factors.factors if s.enabled and lookup(s.fn) is None)
