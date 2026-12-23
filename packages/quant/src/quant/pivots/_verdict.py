"""条件判定的内部类型：一条结论（命中 / 读数 / 原因）、规则参数的取法、镜像用的方向符号。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, Self

from quant.factors.spec import Reason
from quant.rules import RulesError

__all__ = ["MIN_BASE_SHARE", "MIN_COVERAGE", "Limits", "Sign", "Verdict", "sign_of"]

Sign = Literal[1, -1]
"""高点一侧 +1、低点一侧 −1；镜像只靠它，不写两套判定。"""

MIN_COVERAGE: Final = 0.9
"""分钟覆盖度低于它的 4H 条、强平窗口当作缺数据（与因子表的默认一致）。"""
MIN_BASE_SHARE: Final = 0.5
"""基线窗口至少要有应有样本数的一半（与 `NormSpec.required_n` 的缺省一致）。"""


@dataclass(frozen=True, slots=True)
class Verdict:
    """一个条件的结论；`hit` 为 None 时 `reason` 必有值。"""

    hit: bool | None
    value: float | None
    reason: Reason | None

    @classmethod
    def known(cls, hit: bool, value: float) -> Self:
        """数据齐全，判得出来。"""
        return cls(hit, value, None)

    @classmethod
    def missing(cls, reason: Reason) -> Self:
        """数据不可用。"""
        return cls(None, None, reason)


@dataclass(frozen=True, slots=True)
class Limits:
    """一个条件在规则文件里的 `params`。"""

    condition: str
    params: Mapping[str, float]

    def need(self, key: str) -> float:
        """必填参数。

        Raises:
            RulesError: 规则文件里没有它。
        """
        if key not in self.params:
            raise RulesError(f"条件 {self.condition} 缺少参数 {key!r}")
        return self.params[key]

    def count(self, key: str) -> int:
        """必填的正整数参数（根数、天数、小时数）。

        Raises:
            RulesError: 缺失，或不是正整数。
        """
        value = self.need(key)
        if value < 1 or value != int(value):
            raise RulesError(f"条件 {self.condition} 的 {key!r} 必须是正整数，实际是 {value}")
        return int(value)

    def option(self, key: str, default: float) -> float:
        """选填参数：规则文件没写时用代码里的默认值。"""
        return self.params.get(key, default)


def sign_of(kind: Literal["high", "low"]) -> Sign:
    """高点 +1、低点 −1。"""
    return 1 if kind == "high" else -1
