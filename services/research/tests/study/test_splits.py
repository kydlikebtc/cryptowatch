"""时间切分：留出集只占最后一段、隔离带盖住最长标签窗口、滚动前推不凑数。"""

from __future__ import annotations

import datetime as dt

import pytest

from quant.series import DAY_MS, HOUR_MS, is_official
from research.errors import StudyError
from research.study.splits import EMBARGO_H, HOLDOUT_SHARE, split_holdout, walk_forward

STEP = 4 * HOUR_MS


def ms(text: str) -> int:
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=dt.UTC).timestamp() * 1000)


T0, T1 = ms("2021-01-01"), ms("2025-01-01")


def test_holdout_is_the_last_fifth_and_embargo_separates_it() -> None:
    split = split_holdout(T0, T1)
    total = (T1 - T0) // STEP + 1
    held = (split.holdout_to_ms - split.holdout_from_ms) // STEP + 1
    assert (split.dev_from_ms, split.holdout_to_ms) == (T0, T1)
    assert 0 <= held - HOLDOUT_SHARE * total < 1, "不足一格时向留出集取整"
    assert split.dev_to_ms + EMBARGO_H * HOUR_MS == split.holdout_from_ms


def test_float_noise_does_not_enlarge_the_holdout() -> None:
    split = split_holdout(T0, T0 + 34 * STEP, embargo_h=0)
    assert (split.holdout_to_ms - split.holdout_from_ms) // STEP + 1 == 7, "35 格的两成正好 7 格"


def test_bounds_are_aligned_inwards_to_official_cells() -> None:
    split = split_holdout(T0 + 1, T1 - 1, embargo_h=70)
    bounds = (split.dev_from_ms, split.dev_to_ms, split.holdout_from_ms, split.holdout_to_ms)
    assert all(is_official(ts) for ts in bounds)
    assert (split.dev_from_ms, split.holdout_to_ms) == (T0 + STEP, T1 - STEP)
    assert split.dev_to_ms + 70 * HOUR_MS <= split.holdout_from_ms, "隔离带只许多不许少"


def test_too_short_a_span_is_refused() -> None:
    with pytest.raises(StudyError, match="开发区"):
        split_holdout(T0, T0 + 3 * DAY_MS)
    with pytest.raises(StudyError, match="正式格"):
        split_holdout(T0 + 1, T0 + HOUR_MS)


@pytest.mark.parametrize(("share", "embargo_h"), [(0.0, 72), (1.0, 72), (0.2, -1)])
def test_nonsense_parameters_are_programming_errors(share: float, embargo_h: int) -> None:
    with pytest.raises(ValueError, match=r"share|embargo"):
        split_holdout(T0, T1, share=share, embargo_h=embargo_h)


def test_walk_forward_expands_training_and_rolls_the_test_window() -> None:
    folds = walk_forward(T0, ms("2023-01-10"))
    first, second = folds[:2]
    assert (first.train_from_ms, first.train_to_ms) == (T0, ms("2022-01-01"))
    assert first.test_from_ms == ms("2022-01-04"), "训练满 12 个月后再空出 72 小时"
    assert first.test_to_ms == ms("2022-04-04") - STEP
    assert (second.train_from_ms, second.train_to_ms) == (T0, ms("2022-04-01"))
    assert second.test_from_ms == first.test_to_ms + STEP, "测试窗首尾相接、互不重叠"
    assert len(folds) == 4


def test_every_fold_keeps_the_embargo_and_the_last_partial_window_is_dropped() -> None:
    end = ms("2024-06-15")
    folds = walk_forward(T0, end)
    assert all(f.train_to_ms + EMBARGO_H * HOUR_MS <= f.test_from_ms for f in folds)
    assert folds[-1].test_to_ms <= end
    exact = walk_forward(T0, folds[-1].test_to_ms)
    assert exact == folds
    assert walk_forward(T0, folds[-1].test_to_ms - 1) == folds[:-1], "差一格都不凑数"


def test_month_ends_do_not_drift() -> None:
    folds = walk_forward(ms("2021-01-31"), ms("2023-01-01"), train_months=1, test_months=1)
    train_ends = [f.train_to_ms for f in folds[:3]]
    assert train_ends == [ms("2021-02-28"), ms("2021-03-31"), ms("2021-04-30")]


def test_walk_forward_needs_at_least_one_full_fold() -> None:
    with pytest.raises(StudyError, match="一折"):
        walk_forward(T0, ms("2022-03-01"))
    with pytest.raises(ValueError, match="正整数"):
        walk_forward(T0, T1, train_months=0)
