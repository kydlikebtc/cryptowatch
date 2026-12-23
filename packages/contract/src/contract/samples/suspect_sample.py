"""P4 样例：pivots 块的疑似拐点可用态。四个模型各占一种情形，数字虚构、口径自洽。"""

from __future__ import annotations

from typing import Final

from contract.pivots import (
    ComboHit,
    PivotsBlock,
    SuspectCombos,
    Suspected,
    SuspectFeature,
    SuspectModel,
)
from contract.samples.data import GENERATED_MS
from contract.samples.structure_sample import build_pivots_block

PIVOT_MODEL_RULE_VERSION: Final = "pivot-models-v1"
_WEEK_MS: Final = 7 * 86_400_000
_BAR_CLOSE_MS: Final = GENERATED_MS - 2 * 3_600_000
"""最近一根已收盘 4H K 线的收盘时刻：08:00 UTC。"""
_REESTIMATED_MS: Final = 1_797_206_400_000
"""上一个周一 00:00 UTC（2026-12-14）。"""

CONDITION_LABELS: Final[dict[str, str]] = {
    "X2": "放量",
    "X3": "长影线",
    "X4": "主动量反向",
    "X5": "CVD 背离",
    "X6": "现货净量反向",
    "X7": "OI 骤降",
    "X8": "费率极值",
    "X9": "基差极值",
    "X11": "DVOL 急升",
    "X12": "强平放量",
}


def _feature(condition: str, hit: bool | None, value: float | None) -> SuspectFeature:
    return SuspectFeature(id=condition, label=CONDITION_LABELS[condition], hit=hit, value=value)


def _models() -> tuple[SuspectModel, ...]:
    return (
        SuspectModel(
            id="M1", label="量价衰竭", kind="high", score=100, threshold=100, fired=True,
            features=(_feature("X2", True, 2.41), _feature("X3", True, 1.87),
                      _feature("X4", False, 218.4)),
            precision_pct=27.9, n=111, ci_low_pct=20.4, ci_high_pct=36.9, lift=1.72,
            sample_tag="ok", in_sample=False,
        ),
        SuspectModel(
            id="M2", label="CVD 背离", kind="high", score=50, threshold=100, fired=False,
            features=(_feature("X5", True, -1.0), _feature("X6", False, 0.42)),
            precision_pct=24.4, n=45, ci_low_pct=14.2, ci_high_pct=38.7, lift=1.51,
            sample_tag="low_confidence", in_sample=True,
        ),
        SuspectModel(
            id="M3", label="杠杆出清", kind="high", score=40, threshold=100, fired=False,
            features=(_feature("X7", False, 61.0), _feature("X12", None, None),
                      _feature("X2", True, 2.41)),
            precision_pct=None, n=18, ci_low_pct=None, ci_high_pct=None, lift=None,
            sample_tag="insufficient", in_sample=True,
        ),
        SuspectModel(
            id="M4", label="拥挤极值", kind="high", score=0, threshold=100, fired=False,
            features=(_feature("X8", False, 62.0), _feature("X9", False, 0.54),
                      _feature("X11", False, 0.31)),
            precision_pct=None, n=0, ci_low_pct=None, ci_high_pct=None, lift=None,
            sample_tag="insufficient", in_sample=True,
        ),
    )  # fmt: skip


def build_pivots_p4_block() -> PivotsBlock:
    """样例 pivots 块 payload（疑似拐点可用）：1 / 4 个模型触发「疑似见顶」。"""
    suspected = Suspected(
        available=True,
        reason=None,
        as_of_ms=_BAR_CLOSE_MS,
        rule_version=PIVOT_MODEL_RULE_VERSION,
        base_rate_all_pct=4.6,
        base_rate_rows_pct=16.2,
        fired_high=1,
        fired_low=0,
        models=_models(),
        combos=SuspectCombos(
            active=2,
            total=240,
            rows_total=812,
            rows_done=797,
            reestimated_ms=_REESTIMATED_MS,
            next_ms=_REESTIMATED_MS + _WEEK_MS,
            active_hits=(
                ComboHit(combo_id="X2+X3+X5", label="放量 + 长影线 + CVD 背离", kind="high"),
            ),
        ),
    )
    return build_pivots_block().model_copy(update={"suspected": suspected})
