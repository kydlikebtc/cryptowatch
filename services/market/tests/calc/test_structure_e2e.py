"""箱体 → 破位 → 波段接上真实计算器后的端到端性质：增量 = 重建（任意切分点）、无未来函数。

`structure.advance` 是线上与回放共用的唯一入口，这里只通过它驱动三个计算器。
"""

from __future__ import annotations

import dataclasses

import pytest

from contract import PHASE_CODES, RangeBlock
from contract.samples import build_range_block
from market.calc import state_codec
from market.calc.structure import BoxCtx, BoxOutput, BoxStates, advance, init_states
from market.domain_p2 import BarAgg
from market.rules.p2 import load_structure_rules
from market.rules.structure_model import StructureRules

from .box_helpers import synthetic_series, with_section

RULES = load_structure_rules()
LONG_MEMORY = with_section(RULES, "wave", history_max=10_000)  # 历程不截断，方便核对前缀
BOOSTERS = build_range_block().wave.boosters
SERIES = synthetic_series()
SERIES_1H = synthetic_series(300, tf="1h")


def ctx_at(bars: list[BarAgg]) -> BoxCtx:
    return BoxCtx(bars[-1].close_ms, bars[-1].close, BOOSTERS)


def rebuild(
    bars: list[BarAgg], tf: str = "4h", rules: StructureRules = RULES
) -> tuple[BoxStates, BoxOutput]:
    return advance(init_states(tf, rules), bars, ctx_at(bars), rules)


def heads(bars: list[BarAgg], tf: str = "4h", rules: StructureRules = RULES) -> list[BoxStates]:
    """逐根推进，`out[k]` 是处理完前 k 根之后的状态（`out[0]` 为空状态）。"""
    out = [init_states(tf, rules)]
    for count in range(1, len(bars) + 1):
        seen = bars[:count]
        states, _ = advance(out[-1], seen, ctx_at(seen), rules)
        out.append(states)
    return out


HEADS = heads(SERIES)
FULL_STATES, FULL_OUT = rebuild(SERIES)


def test_series_walks_through_all_six_phases_and_null() -> None:
    assert FULL_STATES.wave is not None
    seen = {seg.phase_code for head in HEADS if head.wave for seg in head.wave.history}
    assert seen == set(PHASE_CODES)
    assert any(head.wave is not None and head.wave.current is None for head in HEADS[40:])
    assert len(FULL_STATES.range.closed) >= 10


def test_bar_by_bar_ends_where_a_rebuild_ends() -> None:
    assert HEADS[-1] == FULL_STATES


@pytest.mark.parametrize("count", [1, 14, 15, 16, 60, 137, 222, 301, 419])
def test_rebuild_of_a_prefix_equals_the_bar_by_bar_state(count: int) -> None:
    states, _ = rebuild(SERIES[:count])
    assert states == HEADS[count]


def test_catching_up_from_every_split_point_equals_a_rebuild() -> None:
    ctx = ctx_at(SERIES)
    for split in range(len(SERIES)):
        states, out = advance(HEADS[split], SERIES, ctx, RULES)
        assert states == FULL_STATES, split
        assert out == FULL_OUT, split


def test_states_serialise_identically_however_they_were_built() -> None:
    """同样的输入必然得到逐字节相同的状态 JSON（落库与回放核对靠它）。"""
    for split in (0, 97, 256):
        states, _ = advance(HEADS[split], SERIES, ctx_at(SERIES), RULES)
        assert states.wave is not None
        assert FULL_STATES.wave is not None
        assert state_codec.dump_state(states.range) == state_codec.dump_state(FULL_STATES.range)
        assert state_codec.dump_state(states.breakout) == state_codec.dump_state(
            FULL_STATES.breakout
        )
        assert state_codec.dump_state(states.wave) == state_codec.dump_state(FULL_STATES.wave)


def test_rerunning_with_no_new_bar_changes_nothing() -> None:
    again, out = advance(FULL_STATES, SERIES, ctx_at(SERIES), RULES)
    assert again == FULL_STATES
    assert out == FULL_OUT


def test_truncated_history_is_a_prefix_of_the_full_history() -> None:
    """无未来函数：截到第 k 根为止得到的历史，就是全量历史里那一刻之前的部分，一个字都不差。"""
    all_heads = heads(SERIES, rules=LONG_MEMORY)
    full = all_heads[-1]
    assert full.wave is not None
    assert len(full.wave.history) > RULES.wave.history_max  # 确实比默认上限长，前缀比较才有意义
    for count in range(1, len(SERIES)):
        head = all_heads[count]
        cutoff = SERIES[count - 1].close_ms
        assert head.wave is not None
        assert head.range.closed == tuple(b for b in full.range.closed if b.end_ms <= cutoff), count
        assert head.breakout.past == tuple(
            t for t in full.breakout.past if t.ended_ms is not None and t.ended_ms <= cutoff
        ), count
        assert head.wave.history == tuple(
            s for s in full.wave.history if s.end_ms is not None and s.end_ms <= cutoff
        ), count


def test_changing_the_future_never_rewrites_the_past() -> None:
    """前 200 根相同、之后完全不同的两段行情：处理完第 200 根时的状态必须一模一样。"""
    changed = [dataclasses.replace(b, high=b.high * 1.5, close=b.close * 1.2) for b in SERIES[200:]]
    other_heads = heads([*SERIES[:200], *changed])
    assert other_heads[200] == HEADS[200]
    assert other_heads[-1] != HEADS[-1]


def test_outputs_form_a_valid_range_block_at_every_bar() -> None:
    states_4h = init_states("4h", RULES)
    states_1h = init_states("1h", RULES)
    phases: set[str | None] = set()
    for count in range(1, len(SERIES) + 1, 3):
        seen = SERIES[:count]
        states_4h, out_4h = advance(states_4h, seen, ctx_at(seen), RULES)
        states_1h, out_1h = advance(states_1h, SERIES_1H[:count], ctx_at(SERIES_1H[:count]), RULES)
        assert out_4h.wave is not None
        assert out_1h.wave is None
        block = RangeBlock(
            range_4h=out_4h.range_info, range_1h=out_1h.range_info, wave=out_4h.wave,
            rule_version=RULES.rule_version,
        )  # fmt: skip
        phases.add(block.wave.wave.phase_code)
        assert block.wave.breakout == block.range_4h.breakout
        assert block.range_4h.in_range is (states_4h.range.active is not None)
        if block.range_4h.in_range:
            assert block.wave.wave.phase_code in ("forming", "mature")
    assert phases == {*PHASE_CODES, None}


def test_one_hour_series_has_the_same_properties() -> None:
    all_heads = heads(SERIES_1H, tf="1h")
    full_states, full_out = rebuild(SERIES_1H, tf="1h")
    assert all_heads[-1] == full_states
    assert full_states.wave is None
    assert len(full_states.range.closed) >= 3
    for split in range(0, len(SERIES_1H), 7):
        states, out = advance(all_heads[split], SERIES_1H, ctx_at(SERIES_1H), RULES)
        assert (states, out) == (full_states, full_out), split
