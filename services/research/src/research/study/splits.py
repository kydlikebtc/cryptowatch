"""时间切分（P4 规格 4.6）：滚动前推与封存留出集。

只算边界，不读数据。读留出集要经过 `research.study._sealed`，没开封就拒绝。
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from quant.series import HOUR_MS, OFFICIAL_STEP_MS
from research.errors import StudyError

__all__ = ["EMBARGO_H", "HOLDOUT_SHARE", "Fold", "Split", "split_holdout", "walk_forward"]

_log = get_logger(__name__)

HOLDOUT_SHARE: Final = 0.2
"""时间上最后 20% 是封存留出集。"""
EMBARGO_H: Final = 72
"""训练与测试、训练与留出之间的隔离带 = 最长标签窗口。"""


@dataclass(frozen=True, slots=True)
class Split:
    """开发区与留出集；都是正式格时刻，两端都含。`dev_to_ms` 已经扣掉隔离带。"""

    dev_from_ms: int
    dev_to_ms: int
    holdout_from_ms: int
    holdout_to_ms: int


@dataclass(frozen=True, slots=True)
class Fold:
    """滚动前推的一折；都是正式格时刻，两端都含。`train_to_ms + 隔离带 ≤ test_from_ms`。"""

    train_from_ms: int
    train_to_ms: int
    test_from_ms: int
    test_to_ms: int


def _floor(ts_ms: int) -> int:
    return ts_ms // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS


def _ceil(ts_ms: int) -> int:
    return -(-ts_ms // OFFICIAL_STEP_MS) * OFFICIAL_STEP_MS


def _embargo_ms(embargo_h: int) -> int:
    """隔离带长度，向上取整到正式格步长。"""
    if embargo_h < 0:
        raise ValueError(f"embargo_h 不能为负: {embargo_h}")
    return _ceil(embargo_h * HOUR_MS)


def split_holdout(
    from_ms: int, to_ms: int, *, share: float = HOLDOUT_SHARE, embargo_h: int = EMBARGO_H
) -> Split:
    """按时间切出留出集。

    区间两端向内对齐到正式格；留出集的格数向上取整，隔离带从开发区里扣。

    Raises:
        StudyError: 区间太短，切完后开发区为空。
    """
    if not 0 < share < 1:
        raise ValueError(f"share 必须在 (0, 1) 内: {share}")
    embargo_ms = _embargo_ms(embargo_h)
    first, last = _ceil(from_ms), _floor(to_ms)
    if first > last:
        raise StudyError(f"区间 [{from_ms}, {to_ms}] 里一个正式格都没有")
    total = (last - first) // OFFICIAL_STEP_MS + 1
    held = math.ceil(round(share * total, 6))  # 先抹掉 0.2 × 35 = 7.000000000000001 这类误差
    holdout_from = last - (held - 1) * OFFICIAL_STEP_MS
    dev_to = holdout_from - embargo_ms
    if dev_to < first:
        raise StudyError(
            f"样本只有 {total} 个正式格，留出 {share:.0%} 并扣掉 {embargo_h} 小时隔离带后开发区为空"
        )
    split = Split(first, dev_to, holdout_from, last)
    _log.info("holdout_split", cells=total, share=share, embargo_h=embargo_h,
              dev_from_ms=first, dev_to_ms=dev_to, holdout_from_ms=holdout_from,
              holdout_to_ms=last)  # fmt: skip
    return split


def _add_months(ts_ms: int, months: int) -> int:
    """往后推若干个自然月；目标月没有这一天时取月末。一律从起点推，月末不会越推越早。"""
    moment = dt.datetime.fromtimestamp(ts_ms / 1000, dt.UTC)
    year, month0 = divmod(moment.year * 12 + moment.month - 1 + months, 12)
    day = min(moment.day, calendar.monthrange(year, month0 + 1)[1])
    return int(moment.replace(year=year, month=month0 + 1, day=day).timestamp() * 1000)


def walk_forward(
    from_ms: int,
    to_ms: int,
    *,
    train_months: int = 12,
    test_months: int = 3,
    embargo_h: int = EMBARGO_H,
) -> tuple[Fold, ...]:
    """在开发区内逐段前推：训练窗从 `train_months` 个自然月起逐折变长，测试窗每折后移。

    隔离带加在训练窗之后（训练窗始终不短于 `train_months` 个月），相邻两折的测试窗首尾相接、
    互不重叠。最后一折测试窗不足 `test_months` 时丢弃，不凑数。

    Raises:
        StudyError: 一折都切不出来。
    """
    if train_months <= 0 or test_months <= 0:
        raise ValueError(f"训练与测试月数必须是正整数: {train_months}, {test_months}")
    embargo_ms = _embargo_ms(embargo_h)
    first, last = _ceil(from_ms), _floor(to_ms)
    folds: list[Fold] = []
    while True:
        months = train_months + len(folds) * test_months
        train_to = _add_months(first, months)
        test_to = _add_months(first, months + test_months) + embargo_ms - OFFICIAL_STEP_MS
        if test_to > last:
            break
        folds.append(Fold(first, train_to, train_to + embargo_ms, test_to))
    if not folds:
        raise StudyError(
            f"区间不足以切出一折：至少要 {train_months} 个月训练、{embargo_h} 小时隔离、"
            f"{test_months} 个月测试"
        )
    _log.info("walk_forward_split", folds=len(folds), train_months=train_months,
              test_months=test_months, unused_ms=last - folds[-1].test_to_ms)  # fmt: skip
    return tuple(folds)
