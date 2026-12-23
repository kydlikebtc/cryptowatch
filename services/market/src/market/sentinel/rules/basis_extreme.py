"""规则 `basis_extreme`：永续基差告警档由无到有或升级（P2 规格 4.3）。"""

from __future__ import annotations

from typing import Final

from contract import BasisAlert, BasisInfo
from market.sentinel.rules._shared import fmt_z, raise_severity, sign
from market.sentinel.texts import ACCUMULATING, BASIS_ALERT_LABELS, fmt_pct
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["basis_extreme"]

RULE_ID = "basis_extreme"
_RANK: Final[dict[BasisAlert, int]] = {"none": 0, "regular": 1, "super": 2}
_PCT_DIGITS: Final = 3
"""基差通常只有万分之几，百分数写 3 位小数才看得出变化。"""


def _pct(value: float | None) -> str:
    return ACCUMULATING if value is None else fmt_pct(value, _PCT_DIGITS)


def _day_range(basis: BasisInfo) -> str:
    if basis.min24_pct is None or basis.max24_pct is None:
        return ACCUMULATING
    return f"{_pct(basis.min24_pct)} ~ {_pct(basis.max24_pct)}"


def _candidate(
    basis: BasisInfo, val_pct: float, before: BasisAlert, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    tier, was = BASIS_ALERT_LABELS[basis.alert], BASIS_ALERT_LABELS[before]
    z_text = ACCUMULATING if basis.z30 is None else fmt_z(basis.z30)
    side = "永续相对现货溢价" if val_pct >= 0 else "永续相对现货折价"
    severity = raise_severity(rule_cfg.severity) if basis.alert == "super" else rule_cfg.severity
    return Candidate(
        rule_id=RULE_ID,
        dir=sign(val_pct),
        severity=severity,
        title=f"永续基差进入{tier}",
        lines=(
            f"基差 {_pct(val_pct)}（{side}），30 日 z 值 {z_text}",
            f"告警档由「{was}」升至「{tier}」；近 24 小时基差区间 {_day_range(basis)}",
        ),
        kv=(
            ("基差", _pct(val_pct)),
            ("30 日 z 值", z_text),
            ("30 日均值", _pct(basis.mean30_pct)),
            ("近 24 小时区间", _day_range(basis)),
            ("告警档", tier),
            ("上一轮告警档", was),
            ("口径", "永续标记价 ÷ 现货价 − 1，主场所"),
        ),
        dedup_key=f"{RULE_ID}:{basis.alert}",
        price=snapshot.price,
    )


def basis_extreme(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """基差告警档由无到有或升级：`derivatives.basis.alert` 相对上一轮 none → regular / super，
    或 regular → super（降级与持平不出）。super 严重度升为 alert。

    没有上一轮、或任一轮缺 derivatives 块时不出——存量告警档不算新事件。
    基差为正 dir = 1（永续溢价），为负 dir = -1。dedup_key：`basis_extreme:{regular|super}`。
    """
    if prev_snapshot is None or snapshot.derivatives is None or prev_snapshot.derivatives is None:
        return []
    basis, before = snapshot.derivatives.basis, prev_snapshot.derivatives.basis.alert
    if basis.val_pct is None or _RANK[basis.alert] <= _RANK[before]:
        return []
    return [_candidate(basis, basis.val_pct, before, snapshot, rule_cfg)]
