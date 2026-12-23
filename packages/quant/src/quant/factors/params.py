"""因子参数：规则文件 `params` 对象的只读视图，带类型的取值方法。

因子函数的第三个参数就是它。取一个不存在的键、或类型不对，抛 `RulesError`（规则文件写错了，
不是数据缺口），不给静默默认值——默认值只写在规则文件里。
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from types import MappingProxyType

from pydantic import ConfigDict, RootModel, StrictBool, StrictFloat, StrictInt, StrictStr

from quant.rules import RulesError

__all__ = ["ParamValue", "Params"]

type ParamValue = (
    StrictBool | StrictInt | StrictFloat | StrictStr | tuple[StrictStr, ...] | dict[str, float]
)


class Params(RootModel[dict[str, ParamValue]]):
    """一个因子的参数表。"""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)

    def _get(self, key: str) -> ParamValue:
        try:
            return self.root[key]
        except KeyError:
            raise RulesError(f"因子参数缺少 {key!r}，现有: {sorted(self.root)}") from None

    def _wrong(self, key: str, want: str) -> RulesError:
        return RulesError(f"因子参数 {key!r} 应为{want}，实际是 {type(self.root[key]).__name__}")

    def num(self, key: str) -> float:
        """数值参数（整数也接受），返回 float。"""
        value = self._get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise self._wrong(key, "数值")
        return float(value)

    def integer(self, key: str) -> int:
        """整数参数。"""
        value = self._get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise self._wrong(key, "整数")
        return value

    def text(self, key: str) -> str:
        """字符串参数（场所、市场、周期、序列名）。"""
        value = self._get(key)
        if not isinstance(value, str):
            raise self._wrong(key, "字符串")
        return value

    def texts(self, key: str) -> tuple[str, ...]:
        """字符串列表参数（场所名单、序列名单）。"""
        value = self._get(key)
        if not isinstance(value, tuple):
            raise self._wrong(key, "字符串列表")
        return value

    def table(self, key: str) -> Mapping[str, float]:
        """`{名字: 数值}` 参数（如各场所的折算系数），只读。"""
        value = self._get(key)
        if not isinstance(value, dict):
            raise self._wrong(key, "名字到数值的表")
        return MappingProxyType(value)

    def keys(self) -> frozenset[str]:
        """全部参数名。"""
        return frozenset(self.root)

    def metric_names(self) -> Iterator[str]:
        """以 `metric` / `metrics` 结尾的键里写的全部序列名（加载时核对是否已登记）。"""
        for key, value in self.root.items():
            if key.endswith("metric") and isinstance(value, str):
                yield value
            elif key.endswith("metrics") and isinstance(value, tuple):
                yield from value
