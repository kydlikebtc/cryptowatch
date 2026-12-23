"""因子面板：把一格上全部因子的原始读数、标准化与来源信息算成一行（P4 规格 3.5）。

线上面板任务与离线研究共用这一份代码：同样的读取器内容与基线 → 逐值相同的结果。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from common.logging import get_logger
from quant.asof import AsOf, LookaheadError
from quant.factors import registry
from quant.factors.spec import (
    BaselineSample,
    FactorFn,
    FactorSet,
    FactorSpec,
    FactorValue,
    RawResult,
    Reason,
)
from quant.norm import normalize
from quant.series import DAY_MS, is_hour_grid, is_official

__all__ = ["BaselineSource", "NoBaseline", "PanelRow", "build_row", "factor_value"]

_log = get_logger(__name__)
_DISABLED: Final = RawResult.missing("disabled")


class BaselineSource(Protocol):
    """标准化基线的来源：线上读 `p4_factor_values`，离线读研究库的面板表或内存。"""

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> Sequence[BaselineSample]:
        """`ts_ms ∈ (start_ms, end_ms)`（两端都不含）内、正式格、`raw` 非空的样本，按时刻升序。

        只返回同一 `version` 的样本；同一格同时有 live 与 seed 时以 live 为准。
        """
        ...


class NoBaseline:
    """没有任何历史的基线来源（首次上线、单元测试用）。"""

    def samples(
        self, factor_id: str, version: int, start_ms: int, end_ms: int
    ) -> Sequence[BaselineSample]:
        """恒为空。"""
        return ()


@dataclass(frozen=True, slots=True)
class PanelRow:
    """一格的面板。

    Attributes:
        symbol: 标的。
        ts_ms: 网格时刻（整点）。
        official: 是否正式格。
        factor_set_version: 因子集版本。
        values: 因子集全部因子的取值，顺序同规则文件；取不到的也在里面（带 `reason`）。
    """

    symbol: str
    ts_ms: int
    official: bool
    factor_set_version: str
    values: tuple[FactorValue, ...]

    def get(self, factor_id: str) -> FactorValue | None:
        """按 id 取一个因子的取值；因子集里没有它时为 None。"""
        return next((v for v in self.values if v.factor_id == factor_id), None)


def _value(
    spec: FactorSpec,
    t_ms: int,
    result: RawResult,
    *,
    norm: float | None = None,
    baseline_n: int = 0,
    seed_share: float = 0.0,
    reason: Reason | None = None,
) -> FactorValue:
    return FactorValue(
        factor_id=spec.id,
        version=spec.version,
        ts_ms=t_ms,
        official=is_official(t_ms),
        raw=result.raw,
        cat=result.cat,
        norm=norm,
        coverage=result.coverage,
        baseline_n=baseline_n,
        seed_share=seed_share,
        reason=reason,
        as_of_ms=result.as_of_ms,
    )


def _check(spec: FactorSpec, t_ms: int, result: RawResult) -> None:
    """因子函数的返回值必须和规则文件对得上；对不上是实现错误，直接抛。"""
    if result.as_of_ms is not None and result.as_of_ms > t_ms:
        raise LookaheadError(f"{spec.id} 用到了 {result.as_of_ms} 才可得的数据，晚于 {t_ms}")
    if result.cat is not None and result.cat not in spec.categories:
        raise ValueError(f"{spec.id} 返回了规则文件里没有的类别: {result.cat!r}")
    if result.raw is not None and spec.categories:
        raise ValueError(f"{spec.id} 是类别因子，不该返回 raw")


def factor_value(
    spec: FactorSpec, fn: FactorFn | None, reader: AsOf, t_ms: int, baseline: BaselineSource
) -> FactorValue:
    """算一个因子在一格上的取值；`fn` 为 None 或 `enabled=false` 时记 `disabled`。

    因子函数抛出的异常不吞：记下是哪个因子后原样上抛，由任务层整体隔离。
    """
    if fn is None or not spec.enabled:
        return _value(spec, t_ms, _DISABLED, reason="disabled")
    try:
        result = fn(reader, t_ms, spec.params)
        _check(spec, t_ms, result)
    except Exception as exc:
        _log.error("factor_failed", factor_id=spec.id, fn=spec.fn, ts_ms=t_ms,
                   error=type(exc).__name__, detail=str(exc))  # fmt: skip
        raise
    if result.raw is None:
        return _value(spec, t_ms, result, reason=result.reason)
    window_d = spec.norm.window_d
    history: Sequence[BaselineSample] = ()
    if window_d is not None:
        history = baseline.samples(spec.id, spec.version, t_ms - window_d * DAY_MS, t_ms)
    normed = normalize(result.raw, t_ms, spec.norm, history)
    return _value(spec, t_ms, result, norm=normed.norm, baseline_n=normed.baseline_n,
                  seed_share=normed.seed_share, reason=normed.reason)  # fmt: skip


def build_row(
    reader: AsOf,
    t_ms: int,
    factors: FactorSet,
    baseline: BaselineSource,
    *,
    lookup: Callable[[str], FactorFn | None] = registry.lookup,
) -> PanelRow:
    """算一格的整行面板。

    Args:
        reader: 截止时刻必须恰好等于 `t_ms` 的 `AsOf`（线上、回测都用 `strict=True`）。
        t_ms: 网格时刻，必须是整点。
        factors: 因子集。
        baseline: 标准化基线的来源。
        lookup: 按 `fn` 名取函数；只在测试里替换。

    Raises:
        ValueError: `t_ms` 不是整点，或读取器的截止时刻不是 `t_ms`。
        LookaheadError: 某个因子读了 t 之后的数据。
    """
    if not is_hour_grid(t_ms):
        raise ValueError(f"面板只在整点计算: {t_ms}")
    if reader.asof_ms != t_ms:
        raise ValueError(f"读取器的截止时刻 {reader.asof_ms} 必须等于 {t_ms}")
    values = tuple(
        factor_value(spec, lookup(spec.fn), reader, t_ms, baseline) for spec in factors.factors
    )
    reasons = Counter(v.reason for v in values if v.reason is not None)
    _log.debug("panel_row_built", symbol=reader.symbol, ts_ms=t_ms, official=is_official(t_ms),
              factors=len(values), missing=dict(reasons))  # fmt: skip
    return PanelRow(
        symbol=reader.symbol,
        ts_ms=t_ms,
        official=is_official(t_ms),
        factor_set_version=factors.factor_set_version,
        values=values,
    )
