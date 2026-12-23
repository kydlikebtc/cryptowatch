"""因子函数的登记装饰器。族模块从这里导入 `factor`；查函数走 `quant.factors.registry`。

单独成文件是为了避免循环导入：`registry` 要导入六个族模块，族模块又要用装饰器。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from quant.factors.spec import FactorFn

__all__ = ["Declared", "declared", "factor"]


@dataclass(frozen=True, slots=True)
class Declared:
    """一个已登记的因子函数。

    Attributes:
        name: 规则文件 `fn` 里写的名字，全局唯一。
        module: 登记它的模块全名，如 "quant.factors.flow"。
        fn: 函数本身。
        ready: False 表示只有签名、函数体还没写：取值时当作没登记（`reason=disabled`）。
    """

    name: str
    module: str
    fn: FactorFn
    ready: bool


_TABLE: Final[dict[str, Declared]] = {}


def factor[F: FactorFn](name: str, *, ready: bool = True) -> Callable[[F], F]:
    """把函数以 `name` 登记进因子函数表（模块导入时执行一次）。

    地基阶段的签名桩写 `@factor("名字", ready=False)`；实现完函数体后**删掉 `ready=False`**，
    因子就会自动启用，不用改 `registry.py` 与规则文件。

    Raises:
        ValueError: 同名函数已经由另一个函数登记。
    """

    def register(fn: F) -> F:
        module = getattr(fn, "__module__", "")
        known = _TABLE.get(name)
        if known is not None and (known.module, known.fn) != (module, fn):
            raise ValueError(f"因子函数重名: {name!r}（{known.module} 与 {module}）")
        _TABLE[name] = Declared(name=name, module=module, fn=fn, ready=ready)
        return fn

    return register


def declared() -> Mapping[str, Declared]:
    """当前函数表的只读视图：名字 → 登记项。"""
    return MappingProxyType(_TABLE)
