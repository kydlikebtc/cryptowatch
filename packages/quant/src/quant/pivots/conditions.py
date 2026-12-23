"""疑似拐点的 12 个条件（P4 规格 6.2）。

全部只看过去、高低对称（低点一侧取镜像）。阈值在 `pivot_models_v1.json` 的 `conditions` 里，
各条件用到的 `params`（带默认值的键可以不写）：

- X1：无（根数是顶层的 `lookback_bars`）；
- X2：`vol_rel_gte`、`base_days`、`min_base_share`（默认 0.5）；
- X3：`wick_body_gte`、`min_body_atr`、`atr_period`；X4：`net_lt`；X5：无；
- X6 / X9：`abs_z_gte`；X8：`pctile_gte`；X10：`edge_dist_atr_lte`；X11：`z_gte`；
- X7：`change_h`、`base_days`、`pctile_gte`、`min_base_share`（默认 0.5）、`tol_min`（默认 10）；
- X12：`window_h`、`base_days`、`burst_gte`、`side_share_gte`、`min_coverage`（默认 0.9）、
  `min_base_days`（默认 3）。

读数的单位：X1 %，X2 / X3 / X12 倍数，X4 BTC，X5 方向，X6 / X9 / X11 z，X7 / X8 分位 0–100，
X10 ATR 倍数。判定本身在 `_bar_rules`、`_panel_rules`、`_flow_rules`。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from common.logging import get_logger
from quant.asof import AsOf
from quant.factors.panel import PanelRow
from quant.factors.spec import Reason
from quant.pivots import _bar_rules, _flow_rules, _panel_rules
from quant.pivots._verdict import Limits, Verdict, sign_of
from quant.series import OFFICIAL_STEP_MS

if TYPE_CHECKING:
    from quant.pivots.models import PivotRules

__all__ = ["CONDITION_IDS", "ConditionId", "ConditionValue", "evaluate_conditions"]

_log = get_logger(__name__)

ConditionId = Literal["X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10", "X11", "X12"]
CONDITION_IDS: Final[tuple[ConditionId, ...]] = (
    "X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10", "X11", "X12",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ConditionValue:
    """一个条件在一根 4H 条收盘时的取值。

    Attributes:
        id: 条件编号。
        hit: 是否成立；数据缺失为 None（「数据不可用」，**不当作未命中**参与统计）。
        value: 用来比较的读数（倍数 / z / 分位等，单位见规则文件），缺失为 None。
        reason: `hit` 为 None 时的原因，否则为 None。
    """

    id: ConditionId
    hit: bool | None
    value: float | None
    reason: Reason | None


def evaluate_conditions(
    reader: AsOf,
    bar_ms: int,
    kind: Literal["high", "low"],
    row: PanelRow | None,
    rules: PivotRules,
) -> tuple[ConditionValue, ...]:
    """一根刚收盘的 4H 条上 12 个条件的取值，顺序同 `CONDITION_IDS`。

    X1–X4 用 `reader` 的 4H 条（ATR14 与量能基线都不含未来）；X5 / X10 用 `p2.div.active_dir`、
    `p2.range4h.edge_dist_atr`；X6 / X8 / X9 / X11 复用面板同一格的 `F_zspot_4h`、`P_funding_8h`、
    `P_basis_z30`、`O_dvol_chg_24h`（稳健 z = `norm × clip`，分位 = `(norm + 1) ÷ 2 × 100`），
    不另算一份；X7 / X12 自己按 OI 与强平序列算。

    Args:
        reader: 截止时刻等于该条收盘时刻的 `AsOf`。
        bar_ms: 该 4H 条的开盘时刻。
        kind: 哪一侧。
        row: 收盘时刻那一格的面板；缺失时依赖它的条件取 None（`no_data`）。
        rules: 规则文件。

    Raises:
        ValueError: `bar_ms` 不是 4H 开盘时刻，或 `reader` / `row` 与这根条的收盘时刻对不上。
        RulesError: 规则文件缺条件参数。
    """
    t_ms = _close_of(reader, bar_ms, row)
    limits = {rule.id: Limits(rule.id, rule.params) for rule in rules.conditions}
    verdicts = {
        **_from_bars(reader, t_ms, kind, rules, limits),
        **_from_series(reader, t_ms, kind, row, limits),
    }
    values = tuple(
        ConditionValue(cid, verdicts[cid].hit, verdicts[cid].value, verdicts[cid].reason)
        for cid in CONDITION_IDS
    )
    _log.debug(
        "pivot_conditions",
        bar_ms=bar_ms,
        kind=kind,
        hits=[v.id for v in values if v.hit],
        missing={v.id: v.reason for v in values if v.hit is None},
        rule_version=rules.rule_version,
    )
    return values


def _close_of(reader: AsOf, bar_ms: int, row: PanelRow | None) -> int:
    """核对三样输入同属一格，返回该条的收盘时刻。"""
    t_ms = bar_ms + OFFICIAL_STEP_MS
    if bar_ms % OFFICIAL_STEP_MS != 0:
        raise ValueError(f"bar_ms 必须是 4H 条的开盘时刻: {bar_ms}")
    if reader.asof_ms != t_ms:
        raise ValueError(f"reader 的截止时刻必须等于该条收盘: {reader.asof_ms} ≠ {t_ms}")
    if row is not None and row.ts_ms != t_ms:
        raise ValueError(f"面板必须是收盘那一格: {row.ts_ms} ≠ {t_ms}")
    return t_ms


def _from_bars(
    reader: AsOf,
    t_ms: int,
    kind: Literal["high", "low"],
    rules: PivotRules,
    limits: Mapping[ConditionId, Limits],
) -> dict[ConditionId, Verdict]:
    """X1–X4。"""
    sign, lookback = sign_of(kind), rules.lookback_bars
    bars = _bar_rules.read_bars(reader, t_ms, limits["X2"].count("base_days"), lookback)
    if isinstance(bars, str):
        return dict.fromkeys(("X1", "X2", "X3", "X4"), Verdict.missing(bars))
    return {
        "X1": _bar_rules.new_extreme(bars, kind, lookback),
        "X2": _bar_rules.volume_surge(bars, limits["X2"]),
        "X3": _bar_rules.long_wick(bars, sign, limits["X3"]),
        "X4": _bar_rules.taker_against(bars, sign, limits["X4"]),
    }


def _from_series(
    reader: AsOf,
    t_ms: int,
    kind: Literal["high", "low"],
    row: PanelRow | None,
    limits: Mapping[ConditionId, Limits],
) -> dict[ConditionId, Verdict]:
    """X5–X12。"""
    sign = sign_of(kind)
    return {
        "X5": _panel_rules.divergence(reader, t_ms, sign),
        "X6": _panel_rules.spot_against(row, sign, limits["X6"]),
        "X7": _flow_rules.oi_drop(reader, t_ms, limits["X7"]),
        "X8": _panel_rules.funding_extreme(row, sign, limits["X8"]),
        "X9": _panel_rules.basis_extreme(row, sign, limits["X9"]),
        "X10": _panel_rules.near_structure(reader, t_ms, limits["X10"]),
        "X11": _panel_rules.dvol_jump(row, limits["X11"]),
        "X12": _flow_rules.liquidation_burst(reader, t_ms, sign, limits["X12"]),
    }
