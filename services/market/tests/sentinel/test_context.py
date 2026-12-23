"""上下文行：覆盖 4H 的全部状态——箱内五种位置、破位后（量能三档 / 目标 / 失败）、无箱体。"""

from __future__ import annotations

import pytest

from contract import DevState, VolTag
from market.sentinel.context import context_line
from market.sentinel.texts import VOL_TAG_LABELS

from .factories import box, breakout, broken, never_boxed, range_block, snapshot


def _line(range_4h: object) -> str:
    line = context_line(snapshot(range_block=range_block(range_4h)))  # type: ignore[arg-type]
    assert line is not None
    assert "\n" not in line
    assert line.startswith("4H ")
    return line


def test_no_structure_data_means_no_context() -> None:
    assert context_line(snapshot(range_block=None)) is None


@pytest.mark.parametrize(
    ("dev_state", "expected"),
    [
        ("above_vah", "价值区上方"),
        ("inside", "价值区内"),
        ("below_val", "价值区下方"),
        ("outside_high", "上沿"),
        ("outside_low", "下沿"),
    ],
)
def test_inside_box_names_the_position(dev_state: DevState, expected: str) -> None:
    line = _line(box(dev_state=dev_state))
    assert "箱体内" in line
    assert expected in line


def test_five_positions_read_differently() -> None:
    states: tuple[DevState, ...] = (
        "above_vah", "inside", "below_val", "outside_high", "outside_low",
    )  # fmt: skip
    assert len({_line(box(dev_state=state)) for state in states}) == 5


def test_inside_box_without_profile_or_price_still_says_in_box() -> None:
    line = _line(box(dev_state=None, pos_range_pct=None, with_profile=False))
    assert "箱体内" in line
    assert "价值区" not in line


@pytest.mark.parametrize(("direction", "word"), [(1, "向上"), (-1, "向下")])
@pytest.mark.parametrize("vol_tag", ["thin", "warm", "hot"])
def test_after_breakout_gives_direction_hour_and_volume(
    direction: int, word: str, vol_tag: VolTag
) -> None:
    brk = breakout(direction, age_h=5.2, vol_rel=1.0, vol_tag=vol_tag)  # type: ignore[arg-type]
    line = _line(broken(brk))
    assert f"{word}破位" in line
    assert "第 6 小时" in line
    assert VOL_TAG_LABELS[vol_tag] in line


@pytest.mark.parametrize(("age_h", "ordinal"), [(0.0, 1), (0.99, 1), (1.0, 2), (23.5, 24)])
def test_breakout_hour_is_an_ordinal(age_h: float, ordinal: int) -> None:
    assert f"第 {ordinal} 小时" in _line(broken(breakout(age_h=age_h)))


def test_breakout_without_volume_baseline_omits_the_volume_tag() -> None:
    line = _line(broken(breakout(vol_rel=None, vol_tag=None)))
    assert not any(label in line for label in VOL_TAG_LABELS.values())
    assert "向上破位" in line


def test_failed_breakout_says_price_is_back_in_the_box() -> None:
    line = _line(broken(breakout(failed=True, tp1_hit=True)))
    assert "收回箱内" in line
    assert "TP1" not in line  # 失败优先于目标


def test_target_progress_is_reported() -> None:
    assert "TP1" in _line(broken(breakout(tp1_hit=True)))
    both = _line(broken(breakout(tp1_hit=True, tp2_hit=True)))
    assert "TP2" in both
    assert "TP1" not in both
    assert "TP" not in _line(broken(breakout()))


def test_waiting_for_a_new_box_reports_whole_hours() -> None:
    line = _line(broken(None, wait_h=30.6))
    assert "暂无箱体" in line
    assert "30 小时" in line


def test_waiting_less_than_an_hour() -> None:
    line = _line(broken(None, wait_h=0.4))
    assert "暂无箱体" in line
    assert "不足 1 小时" in line


def test_never_had_a_box() -> None:
    line = _line(never_boxed())
    assert "暂无箱体" in line
    assert "小时" not in line


def test_only_the_4h_frame_matters() -> None:
    four = box(dev_state="inside")
    quiet = context_line(snapshot(range_block=range_block(four, box())))
    busy = context_line(snapshot(range_block=range_block(four, broken(breakout(-1)))))
    assert quiet == busy


def test_context_is_deterministic() -> None:
    snap = snapshot(range_block=range_block(broken(breakout(age_h=9.0, vol_tag="hot"))))
    assert context_line(snap) == context_line(snap)
