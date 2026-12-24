"""因子的规格、取值类型与规则文件 `factors_<版本>.json` 的加载（P4 规格 3.1）。

一个因子 = 规则文件里的一项（`FactorSpec`）+ 族模块里登记的一个纯函数（`FactorFn`）。
函数只算原始读数 `RawResult`；标准化、基线、正式格标记由 `quant.factors.panel` 统一处理，
产出 `FactorValue`。序列清单 `METRICS` 定义在 `quant.factors.metrics`，这里原样转出。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from common.logging import get_logger
from quant.asof import AsOf
from quant.factors.metrics import METRICS, MetricSpec, is_registered, metric_spec
from quant.factors.params import Params
from quant.rules import RulesError, ensure, read_rules, validate_model
from quant.series import DAY_MS, OFFICIAL_STEP_MS

__all__ = [
    "DEFAULT_FACTORS_FILE",
    "FACTOR_FAMILIES",
    "METRICS",
    "REASONS",
    "BaselineSample",
    "FactorFn",
    "FactorSet",
    "FactorSpec",
    "FactorValue",
    "Family",
    "HistoryClass",
    "MetricSpec",
    "NormMethod",
    "NormSpec",
    "Origin",
    "Params",
    "Parity",
    "RawResult",
    "RawUnit",
    "Reason",
    "factors_filename",
    "is_registered",
    "load_factor_set",
    "load_factor_set_version",
    "metric_spec",
    "parse_factor_set",
]

_log = get_logger(__name__)

DEFAULT_FACTORS_FILE: Final = "factors_v1.json"
"""线上默认的因子集；换版本要显式指定，不随包里多出一份文件而变。"""
_VERSION_PATTERN: Final = re.compile(r"factors-(v[0-9]+)")

Family = Literal["F", "P", "O", "V", "S", "E"]
"""F 资金流 / P 持仓与杠杆 / O 期权 / V 波动与量能 / S 结构 / E 外部。"""
HistoryClass = Literal["A", "B", "C"]
"""A 可回补 ≥ 2 年；B 只能回补 30–240 天或长历史是代理口径；C 只能从记录之日起积累。"""
Parity = Literal["same", "proxy"]
"""长历史与线上是否同口径；proxy 必须在研究报告与评分披露里标出。"""
Origin = Literal["live", "seed", "replay"]
"""面板行的来源：线上实时 / 长历史回灌 / 用旧版本数据重算。"""
NormMethod = Literal[
    "robust_z", "pctile", "z_given", "pct_given", "log_ratio", "linear_clip", "category"
]
RawUnit = Literal[
    "z", "btc", "share", "pct", "pp", "ratio", "x", "pctile", "atr", "points", "sign", "category"
]
"""原始读数的单位：z 值、BTC、0–1 小数、%、百分点、无量纲比值、倍数、0–100 分位、ATR 倍数、
指数点、带方向的 [-1, 1] 读数、类别。"""
Reason = Literal[
    "no_data",
    "low_coverage",
    "stale_input",
    "short_baseline",
    "zero_dispersion",
    "disabled",
    "not_connected",
]
"""取不到值的原因：
- no_data：窗口里没有任何输入；
- low_coverage：有输入但窗口覆盖度低于 `min_coverage`；
- stale_input：最新输入早于允许的最大年龄（不拿旧值冒充当前值）；
- short_baseline：标准化或函数内部基线的样本数不足（前端显示「积累中」）；
- zero_dispersion：基线离散度为 0，或比值的分母为 0，算不出有意义的数；
- disabled：规则里 `enabled=false`，或函数还没实现 / 没登记；
- not_connected：来源按配置没有接入（由接线方判定，因子函数一般不用它）。
"""

FACTOR_FAMILIES: Final[tuple[Family, ...]] = ("F", "P", "O", "V", "S", "E")
REASONS: Final[tuple[Reason, ...]] = (
    "no_data", "low_coverage", "stale_input", "short_baseline", "zero_dispersion", "disabled",
    "not_connected",
)  # fmt: skip
_BASELINE_METHODS: Final = ("robust_z", "pctile")
_SLOTS_PER_DAY: Final = DAY_MS // OFFICIAL_STEP_MS
_MIN_N_SHARE: Final = 0.5


@dataclass(frozen=True, slots=True)
class RawResult:
    """因子函数的返回值。用 `ok` / `category` / `missing` 三个构造方法，不要手写字段。

    Attributes:
        raw: 原始读数，单位见规则文件的 `raw_unit`；类别因子与缺数据时为 None。
        cat: 类别取值；数值因子为 None。
        coverage: 窗口内实际有数据的格占比，0–1；没有窗口概念的读数给 1.0，无从谈起为 None。
        as_of_ms: 用到的最新一项输入的可得时刻，≤ t；没有输入为 None。
        reason: `raw` 与 `cat` 都为 None 时必填，否则为 None。
    """

    raw: float | None
    cat: str | None
    coverage: float | None
    as_of_ms: int | None
    reason: Reason | None

    def __post_init__(self) -> None:
        if self.raw is not None and self.cat is not None:
            raise ValueError("raw 与 cat 不能同时有值")
        if (self.raw is None and self.cat is None) != (self.reason is not None):
            raise ValueError("raw 与 cat 都为空时必须（且只有这时才能）给 reason")
        if self.raw is not None and not math.isfinite(self.raw):
            raise ValueError(f"raw 必须是有限数: {self.raw}")

    @classmethod
    def ok(cls, raw: float, *, coverage: float, as_of_ms: int) -> Self:
        """取到数值。"""
        return cls(raw=raw, cat=None, coverage=coverage, as_of_ms=as_of_ms, reason=None)

    @classmethod
    def category(cls, cat: str, *, coverage: float, as_of_ms: int) -> Self:
        """取到类别；`cat` 必须在规则文件该因子的 `categories` 里。"""
        return cls(raw=None, cat=cat, coverage=coverage, as_of_ms=as_of_ms, reason=None)

    @classmethod
    def missing(
        cls, reason: Reason, *, coverage: float | None = None, as_of_ms: int | None = None
    ) -> Self:
        """取不到值。"""
        return cls(raw=None, cat=None, coverage=coverage, as_of_ms=as_of_ms, reason=reason)


@dataclass(frozen=True, slots=True)
class FactorValue:
    """一个因子在一格上的完整取值（面板的一个单元，落 `p4_factor_values` / `r_panel`）。

    Attributes:
        factor_id / version: 因子标识与版本；基线只取同版本的历史。
        ts_ms: 网格时刻 t（整点）。
        official: t 是否为正式格。
        raw / cat: 同 `RawResult`。
        norm: 标准化到 [-1, 1]；类别因子、缺数据、基线不足时为 None。
        coverage: 同 `RawResult`。
        baseline_n: 标准化用到的基线样本数；不用基线的方法与缺数据时为 0。
        seed_share: 基线里来自长历史回灌的占比，0–1；`baseline_n = 0` 时为 0。
        reason: 数值因子的 `raw` 或 `norm` 为 None、或类别因子的 `cat` 为 None 时必填，否则为 None。
        as_of_ms: 同 `RawResult`。
    """

    factor_id: str
    version: int
    ts_ms: int
    official: bool
    raw: float | None
    cat: str | None
    norm: float | None
    coverage: float | None
    baseline_n: int
    seed_share: float
    reason: Reason | None
    as_of_ms: int | None

    def __post_init__(self) -> None:
        missing = self.cat is None and (self.raw is None or self.norm is None)
        if missing != (self.reason is not None):
            raise ValueError(f"{self.factor_id}: 缺 raw / norm / cat 时必须（且只有这时）给 reason")
        if self.norm is not None and not -1 <= self.norm <= 1:
            raise ValueError(f"{self.factor_id}: norm 必须在 [-1, 1]: {self.norm}")


@dataclass(frozen=True, slots=True)
class BaselineSample:
    """标准化基线里的一个样本：同因子同版本在某个**正式格**上的非空 `raw`。"""

    ts_ms: int
    raw: float
    origin: Origin


class FactorFn(Protocol):
    """因子函数：纯函数，不碰时钟、网络、数据库；同样的输入永远得到同样的结果。"""

    def __call__(self, reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        """算 t 时刻的原始读数。

        Args:
            reader: 截止到 t 的读取器；只能通过它取数。
            t_ms: 网格时刻（整点）。滚动窗口右端恒为 t：缺最后一根按缺口处理，不往前挪。
            params: 规则文件里该因子的参数。

        Returns:
            数据缺口一律用 `RawResult.missing(原因)` 表达，不抛异常、不返回 0。
        """
        ...


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class NormSpec(_Rules):
    """标准化方法与参数（P4 规格 3.2；算法见 `quant.norm`）。"""

    method: NormMethod
    window_d: Annotated[int, Field(gt=0)] | None = Field(
        None, description="基线窗口天数；只有 robust_z / pctile 用基线，且必填"
    )
    min_n: Annotated[int, Field(gt=0)] | None = Field(
        None, description="基线最少样本数；缺省 ceil(0.5 × window_d × 每天样本数)"
    )
    same_slot: bool = Field(
        False, description="robust_z 专用：基线只取同一正式钟点的样本（每天 1 个而不是 6 个）"
    )
    scale: Annotated[float, Field(gt=0)] | None = Field(
        None, description="linear_clip 专用且必填：raw 等于 ±scale 时 norm 到 ±1"
    )
    clip: Annotated[float, Field(gt=0)] = Field(3.0, description="robust_z / z_given 的 z 裁剪值")
    cap: Annotated[float, Field(gt=1)] = Field(3.0, description="log_ratio 的倍数封顶")

    @model_validator(mode="after")
    def _shape(self) -> Self:
        uses_baseline = self.method in _BASELINE_METHODS
        if uses_baseline != (self.window_d is not None):
            raise ValueError("window_d 只能（且必须）用于 robust_z / pctile")
        if self.min_n is not None and not uses_baseline:
            raise ValueError("min_n 只能用于 robust_z / pctile")
        if self.same_slot and self.method != "robust_z":
            raise ValueError("same_slot 只能用于 robust_z")
        if (self.method == "linear_clip") != (self.scale is not None):
            raise ValueError("scale 只能（且必须）用于 linear_clip")
        return self

    @property
    def required_n(self) -> int:
        """基线最少样本数：`min_n`，缺省按窗口应有样本数的一半；不用基线的方法为 0。"""
        if self.window_d is None:
            return 0
        if self.min_n is not None:
            return self.min_n
        per_day = 1 if self.same_slot else _SLOTS_PER_DAY
        return math.ceil(_MIN_N_SHARE * self.window_d * per_day)


class FactorSpec(_Rules):
    """规则文件里的一个因子。"""

    id: str = Field(pattern=r"^[FPOVSE]_[a-z0-9_]+$")
    family: Family
    version: Annotated[int, Field(ge=1)] = Field(description="定义或参数一变就加 1；基线不跨版本")
    label: str = Field(min_length=1, description="中文短名，页面直接显示")
    fn: str = Field(min_length=1, description="族模块里登记的函数名")
    params: Params
    norm: NormSpec
    history_class: HistoryClass
    prior_sign: Literal[1, -1, 0] = Field(
        description=(
            "经济先验方向：1 值越大越偏多，-1 相反，0 不带方向（不计分）。"
            "类别因子的方向写在评分规则的 cat_map 里，这里 1 表示「按映射计分」"
        )
    )
    seedable: bool = Field(description="基线能否用研究库的长历史回灌")
    enabled: bool
    parity: Parity = "same"
    raw_unit: RawUnit
    categories: tuple[str, ...] = Field(
        (), description="类别因子的全部取值；数值因子为空。评分规则的 cat_map 必须恰好覆盖它"
    )
    license_cleared: bool = Field(
        True, description="数据许可是否允许计分；false 时照常取值与展示，但评分按缺失处理"
    )
    note: str = Field("", description="口径说明（中文），供研究报告与文档使用")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.id.startswith(f"{self.family}_"):
            raise ValueError(f"{self.id} 的前缀与族 {self.family} 不符")
        is_category = self.norm.method == "category"
        if is_category != bool(self.categories) or is_category != (self.raw_unit == "category"):
            raise ValueError(f"{self.id}: category 方法、categories 与 raw_unit 必须一致")
        if len(set(self.categories)) != len(self.categories):
            raise ValueError(f"{self.id}: categories 重复")
        if self.seedable and self.history_class == "C":
            raise ValueError(f"{self.id}: C 级因子没有长历史，不能 seedable")
        return self


class FactorSet(_Rules):
    """一版因子集（整个规则文件）。`factors` 的顺序就是面板与页面的顺序。"""

    factor_set_version: str = Field(min_length=1)
    note: str = ""
    factors: tuple[FactorSpec, ...] = Field(min_length=1)

    @property
    def ids(self) -> tuple[str, ...]:
        """全部因子 id，按规则文件顺序。"""
        return tuple(spec.id for spec in self.factors)

    def by_id(self) -> Mapping[str, FactorSpec]:
        """id → 规格。"""
        return {spec.id: spec for spec in self.factors}


def _problems(factors: FactorSet) -> list[str]:
    problems: list[str] = []
    ids = factors.ids
    if len(set(ids)) != len(ids):
        problems.append(f"因子 id 重复: {sorted({i for i in ids if ids.count(i) > 1})}")
    for spec in factors.factors:
        unknown = [name for name in spec.params.metric_names() if not is_registered(name)]
        if unknown:
            problems.append(f"{spec.id} 用了未登记的序列: {unknown}")
    return problems


def parse_factor_set(data: Mapping[str, Any], *, name: str = DEFAULT_FACTORS_FILE) -> FactorSet:
    """校验因子集字典（模型 + 语义）。

    Raises:
        RulesError: 字段不符合模型、id 重复，或参数里的序列名没有登记。
    """
    factors = validate_model(FactorSet, data, name=name)
    ensure(_problems(factors), name=name)
    return factors


def load_factor_set(path: Path | None = None) -> FactorSet:
    """读取因子集；`path` 为 None 时用包内 `factors_v1.json`。

    Raises:
        RulesError: 读不到或内容有误。
    """
    where = DEFAULT_FACTORS_FILE if path is None else str(path)
    factors = parse_factor_set(read_rules(DEFAULT_FACTORS_FILE, path), name=where)
    _log.info("factor_set_loaded", path=where, factor_set_version=factors.factor_set_version,
              factors=len(factors.factors))  # fmt: skip
    return factors


def factors_filename(version: str) -> str:
    """因子集版本 → 规则文件名：`factors-v2` → `factors_v2.json`。

    Raises:
        RulesError: 不是 `factors-v<数字>` 的写法。
    """
    found = _VERSION_PATTERN.fullmatch(version)
    if found is None:
        raise RulesError(f"因子集版本的写法不对: {version!r}，应形如 factors-v2")
    return f"factors_{found.group(1)}.json"


def load_factor_set_version(version: str, *, rules_dir: Path | None = None) -> FactorSet:
    """按版本名读取因子集；`rules_dir` 为 None 时用包内文件。

    Raises:
        RulesError: 版本名写法不对、读不到、内容有误，或文件里的 `factor_set_version` 与版本名不符。
    """
    filename = factors_filename(version)
    path = None if rules_dir is None else rules_dir / filename
    where = filename if path is None else str(path)
    factors = parse_factor_set(read_rules(filename, path), name=where)
    if factors.factor_set_version != version:
        ensure([f"factor_set_version 是 {factors.factor_set_version}，应为 {version}"],
               name=where)  # fmt: skip
    _log.info("factor_set_loaded", path=where, factor_set_version=version,
              factors=len(factors.factors))  # fmt: skip
    return factors
